import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.memory_models import DeveloperProfile, User, UserSession
from app.schemas.memory import AccountView, GitHubOAuthExchange, SessionView, SignUp
from app.services.memory.privacy import redact

router = APIRouter(prefix="/api/auth", tags=["Account"], max_body_size=16 * 1024)
bearer = HTTPBearer(auto_error=False)
_TOKEN = re.compile(r"osess_[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class Identity:
    user_id: UUID
    token_hash: str


def feature_enabled() -> None:
    if not settings.MEMORY_ENABLED:
        raise HTTPException(404, "Persistent memory is disabled.")


def digest(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def unauthorized() -> HTTPException:
    return HTTPException(
        401,
        "A valid session bearer token is required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def optional_identity(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Identity | None:
    if credentials is None:
        if request.headers.get("authorization"):
            raise unauthorized()
        return None
    feature_enabled()
    if not _TOKEN.fullmatch(credentials.credentials):
        raise unauthorized()
    hashed = digest(credentials.credentials)
    async with AsyncSessionLocal.begin() as db:
        user_id = await db.scalar(
            select(User.id)
            .join(UserSession, UserSession.user_id == User.id)
            .where(
                UserSession.token_hash == hashed,
                UserSession.expires_at > func.now(),
                User.is_active.is_(True),
            )
        )
        if user_id is None:
            raise unauthorized()
        cutoff = datetime.now(UTC) - timedelta(minutes=1)
        await db.execute(
            update(User)
            .where(User.id == user_id, User.last_active_at < cutoff)
            .values(last_active_at=func.now())
        )
    return Identity(user_id, hashed)


async def authenticated(
    identity: Annotated[Identity | None, Depends(optional_identity)],
) -> Identity:
    feature_enabled()
    if identity is None:
        raise unauthorized()
    return identity


Authenticated = Annotated[Identity, Depends(authenticated)]


@router.post("/sessions", status_code=201, response_model=SessionView)
async def create_session(payload: SignUp, response: Response) -> SessionView:
    feature_enabled()
    if not settings.DEV_SESSION_CREATION_ENABLED:
        raise HTTPException(404, "Development sessions are disabled.")
    async with AsyncSessionLocal.begin() as db:
        user = User(
            github_username=payload.github_username,
            display_name=redact(payload.display_name) if payload.display_name else None,
        )
        db.add(user)
        await db.flush()
        db.add(DeveloperProfile(user_id=user.id))
        session = issue_session(db, user.id)
    response.headers["Cache-Control"] = "no-store"
    return session


def issue_session(db: AsyncSession, user_id: UUID) -> SessionView:
    token = "osess_" + token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(days=30)
    db.add(UserSession(token_hash=digest(token), user_id=user_id, expires_at=expires))
    return SessionView(user_id=user_id, access_token=token, expires_at=expires)


@router.post("/github", response_model=SessionView)
async def github_session(
    payload: GitHubOAuthExchange, response: Response
) -> SessionView:
    feature_enabled()
    secret = settings.GITHUB_OAUTH_CLIENT_SECRET.get_secret_value()
    if not (
        settings.GITHUB_OAUTH_CLIENT_ID
        and secret
        and settings.GITHUB_OAUTH_CALLBACK_URL
    ):
        raise HTTPException(503, "GitHub sign-in is unavailable.")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3)) as client:
            exchange = await client.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                data={
                    "client_id": settings.GITHUB_OAUTH_CLIENT_ID,
                    "client_secret": secret,
                    "redirect_uri": settings.GITHUB_OAUTH_CALLBACK_URL,
                    "code": payload.code,
                    "code_verifier": payload.code_verifier,
                },
            )
            exchange.raise_for_status()
            token = exchange.json().get("access_token")
            if not isinstance(token, str) or not token:
                raise unauthorized()
            identity = await client.get(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            identity.raise_for_status()
            profile = identity.json()
    except (httpx.HTTPError, ValueError, AttributeError):
        raise HTTPException(502, "GitHub sign-in could not be completed.") from None
    if not isinstance(profile, dict):
        raise unauthorized()
    github_id, username = profile.get("id"), profile.get("login")
    if (
        type(github_id) is not int
        or github_id <= 0
        or not isinstance(username, str)
        or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", username)
    ):
        raise unauthorized()
    allowed = {
        item.strip()
        for item in settings.GITHUB_OAUTH_ALLOWED_IDS.split(",")
        if item.strip()
    }
    if str(github_id) not in allowed and (
        allowed or not settings.DEV_SESSION_CREATION_ENABLED
    ):
        raise HTTPException(403, "This GitHub account is not on the invitation list.")

    name = profile.get("name")
    async with AsyncSessionLocal.begin() as db:
        stmt = insert(User).values(
            github_oauth_id=github_id,
            github_username=username,
            display_name=redact(name)[:100] if isinstance(name, str) else None,
        )
        user_id = await db.scalar(
            stmt.on_conflict_do_update(
                index_elements=[User.github_oauth_id],
                set_={"github_username": username, "last_active_at": func.now()},
                where=User.is_active.is_(True),
            ).returning(User.id)
        )
        if user_id is None:
            raise unauthorized()
        await db.execute(
            insert(DeveloperProfile)
            .values(user_id=user_id)
            .on_conflict_do_nothing(
                index_elements=[DeveloperProfile.user_id],
            )
        )
        session = issue_session(db, user_id)
    response.headers["Cache-Control"] = "no-store"
    return session


@router.get("/me", response_model=AccountView)
async def read_account(identity: Authenticated):
    async with AsyncSessionLocal() as db:
        user = await db.get(User, identity.user_id)
    if not user or not user.is_active:
        raise unauthorized()
    return AccountView(
        id=user.id,
        github_username=user.github_username,
        display_name=user.display_name,
        github_verified=user.github_oauth_id is not None,
    )


@router.delete("/session", status_code=204)
async def revoke_session(identity: Authenticated) -> Response:
    async with AsyncSessionLocal.begin() as db:
        await db.execute(
            delete(UserSession).where(
                UserSession.token_hash == identity.token_hash,
                UserSession.user_id == identity.user_id,
            )
        )
    return Response(status_code=204)


@router.delete("/account", status_code=204)
async def delete_account(identity: Authenticated) -> Response:
    async with AsyncSessionLocal.begin() as db:
        await db.execute(delete(User).where(User.id == identity.user_id))
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
