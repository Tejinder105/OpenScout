import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, func, select, update

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.memory_models import DeveloperProfile, User, UserSession
from app.schemas.memory import SessionView, SignUp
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
    token = "osess_" + token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(days=30)
    async with AsyncSessionLocal.begin() as db:
        user = User(
            github_username=payload.github_username,
            display_name=redact(payload.display_name) if payload.display_name else None,
        )
        db.add(user)
        await db.flush()
        db.add_all(
            [
                UserSession(
                    token_hash=digest(token), user_id=user.id, expires_at=expires
                ),
                DeveloperProfile(user_id=user.id),
            ]
        )
    response.headers["Cache-Control"] = "no-store"
    return SessionView(user_id=user.id, access_token=token, expires_at=expires)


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
