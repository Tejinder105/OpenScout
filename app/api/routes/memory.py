from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import ValidationError
from sqlalchemy import delete, select, update

from app.api.routes.auth import Authenticated
from app.database.connection import AsyncSessionLocal
from app.database.memory import (
    MemoryConflict,
    MissingRecord,
    create_conversation,
    get_profile,
    lock_owner,
    owned_conversation,
    write_profile,
)
from app.database.memory_models import (
    ChatReceipt,
    Conversation,
    ConversationMessage,
    PreferenceHistory,
)
from app.schemas.memory import (
    ChatResponse,
    ConversationCreate,
    ConversationPatch,
    ConversationView,
    HistoryEntry,
    MessageView,
    PreferenceField,
    PreferenceUpdate,
    ProfilePatch,
    ProfilePreferences,
    ProfileView,
)
from app.services.memory.merge import PreferenceConflict, merge
from app.services.memory.privacy import redact

profile_router = APIRouter(
    prefix="/api/profile", tags=["Developer profile"], max_body_size=32 * 1024
)
conversation_router = APIRouter(
    prefix="/api/conversations", tags=["Conversations"], max_body_size=16 * 1024
)
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100000)]


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, MissingRecord):
        return HTTPException(404, str(exc))
    if isinstance(exc, MemoryConflict):
        return HTTPException(409, str(exc))
    if isinstance(exc, PreferenceConflict):
        return HTTPException(422, str(exc))
    return HTTPException(422, "Preference data does not match the field type or size.")


@profile_router.get("", response_model=ProfileView)
async def read_profile(identity: Authenticated):
    async with AsyncSessionLocal() as db:
        return ProfileView.model_validate(await get_profile(db, identity.user_id))


async def edit_profile(
    identity,
    version: int,
    updates: list[PreferenceUpdate],
    erase: set[str] | None = None,
):
    try:
        async with AsyncSessionLocal.begin() as db:
            await lock_owner(db, identity.user_id)
            row = await get_profile(db, identity.user_id)
            if any(update.scope != "persistent" for update in updates):
                raise PreferenceConflict(
                    "Use the chat endpoint for temporary preferences."
                )
            result = merge(ProfilePreferences.model_validate(row), updates)
            await write_profile(db, identity.user_id, version, result, erase=erase)
            await db.refresh(row)
            return ProfileView.model_validate(row)
    except (MissingRecord, MemoryConflict, PreferenceConflict, ValidationError) as exc:
        raise http_error(exc) from None


@profile_router.patch("", response_model=ProfileView)
async def patch_profile(payload: ProfilePatch, identity: Authenticated):
    return await edit_profile(identity, payload.profile_version, payload.updates)


@profile_router.get("/history", response_model=list[HistoryEntry])
async def profile_history(
    identity: Authenticated,
    limit: Limit = 20,
    before_id: Annotated[int | None, Query(ge=1)] = None,
):
    statement = select(PreferenceHistory).where(
        PreferenceHistory.user_id == identity.user_id
    )
    if before_id is not None:
        statement = statement.where(PreferenceHistory.id < before_id)
    async with AsyncSessionLocal() as db:
        return (
            await db.scalars(
                statement.order_by(PreferenceHistory.id.desc()).limit(limit)
            )
        ).all()


@profile_router.delete("/preferences", response_model=ProfileView)
async def clear_preferences(
    identity: Authenticated,
    profile_version: Annotated[int, Query(ge=1)],
    field: PreferenceField | None = None,
):
    fields = [field] if field else list(ProfilePreferences.model_fields)
    updates = [PreferenceUpdate(field=name, operation="CLEAR") for name in fields]
    return await edit_profile(identity, profile_version, updates, set(fields))


@conversation_router.post("", status_code=201, response_model=ConversationView)
async def new_conversation(payload: ConversationCreate, identity: Authenticated):
    async with AsyncSessionLocal.begin() as db:
        await lock_owner(db, identity.user_id)
        return await create_conversation(db, identity.user_id, redact(payload.title))


@conversation_router.get("", response_model=list[ConversationView])
async def list_conversations(
    identity: Authenticated,
    limit: Limit = 20,
    offset: Offset = 0,
    archived: bool = False,
):
    async with AsyncSessionLocal() as db:
        return (
            await db.scalars(
                select(Conversation)
                .where(
                    Conversation.user_id == identity.user_id,
                    Conversation.is_archived.is_(archived),
                )
                .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).all()


@conversation_router.get("/{conversation_id}", response_model=ConversationView)
async def read_conversation(conversation_id: UUID, identity: Authenticated):
    try:
        async with AsyncSessionLocal() as db:
            return await owned_conversation(db, identity.user_id, conversation_id)
    except MissingRecord as exc:
        raise http_error(exc) from None


@conversation_router.get(
    "/{conversation_id}/messages", response_model=list[MessageView]
)
async def list_messages(
    conversation_id: UUID,
    identity: Authenticated,
    limit: Limit = 20,
    after_sequence: Annotated[int, Query(ge=0)] = 0,
):
    try:
        async with AsyncSessionLocal() as db:
            # The ownership join also guards access if a conversation is deleted concurrently.
            await owned_conversation(db, identity.user_id, conversation_id)
            rows = await db.execute(
                select(ConversationMessage, ChatReceipt.response)
                .select_from(ConversationMessage)
                .join(
                    Conversation, Conversation.id == ConversationMessage.conversation_id
                )
                .outerjoin(
                    ChatReceipt,
                    (ChatReceipt.id == ConversationMessage.request_id)
                    & (ChatReceipt.user_id == Conversation.user_id)
                    & (ConversationMessage.role == "assistant"),
                )
                .where(
                    Conversation.user_id == identity.user_id,
                    ConversationMessage.conversation_id == conversation_id,
                    ConversationMessage.sequence_number > after_sequence,
                )
                .order_by(ConversationMessage.sequence_number)
                .limit(limit)
            )
            messages = []
            for message, payload in rows:
                view = MessageView.model_validate(message)
                if payload:
                    try:
                        reply = ChatResponse.model_validate(payload)
                    except ValidationError:
                        # Earlier receipts can have a different response shape.
                        pass
                    else:
                        view = view.model_copy(
                            update={
                                "recommendation": reply.recommendation,
                                "candidates": reply.candidates,
                                "warnings": reply.warnings,
                                "clarification_question": reply.clarification_question,
                            }
                        )
                messages.append(view)
            return messages
    except MissingRecord as exc:
        raise http_error(exc) from None


@conversation_router.patch("/{conversation_id}", response_model=ConversationView)
async def patch_conversation(
    conversation_id: UUID, payload: ConversationPatch, identity: Authenticated
):
    try:
        async with AsyncSessionLocal.begin() as db:
            await lock_owner(db, identity.user_id)
            row = await owned_conversation(db, identity.user_id, conversation_id)
            if payload.title is not None:
                row.title = redact(payload.title)
            if payload.is_archived is not None:
                row.is_archived = payload.is_archived
            return row
    except MissingRecord as exc:
        raise http_error(exc) from None


@conversation_router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: UUID, identity: Authenticated):
    try:
        async with AsyncSessionLocal.begin() as db:
            await lock_owner(db, identity.user_id)
            row = await owned_conversation(db, identity.user_id, conversation_id)
            await db.execute(
                update(ChatReceipt)
                .where(
                    ChatReceipt.user_id == identity.user_id,
                    ChatReceipt.conversation_id == conversation_id,
                )
                .values(finished=True, response=None)
            )
            await db.delete(row)
    except MissingRecord as exc:
        raise http_error(exc) from None
    return Response(status_code=204)


@conversation_router.delete("", status_code=204)
async def clear_conversations(identity: Authenticated):
    async with AsyncSessionLocal.begin() as db:
        await lock_owner(db, identity.user_id)
        await db.execute(
            update(ChatReceipt)
            .where(ChatReceipt.user_id == identity.user_id)
            .values(finished=True, response=None)
        )
        await db.execute(
            delete(Conversation).where(Conversation.user_id == identity.user_id)
        )
    return Response(status_code=204)
