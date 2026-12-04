from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.feedback import record_exposure
from app.database.memory_models import (
    ChatReceipt,
    Conversation,
    ConversationMessage,
    DeveloperProfile,
    PreferenceHistory,
    User,
)
from app.schemas.memory import ChatResponse, PreferenceChange, ProfilePreferences
from app.services.memory.merge import MergeResult


class MissingRecord(LookupError):
    pass


class MemoryConflict(RuntimeError):
    pass


async def lock_owner(db: AsyncSession, user_id: UUID) -> None:
    owner = await db.scalar(
        select(User.id)
        .where(User.id == user_id, User.is_active.is_(True))
        .with_for_update()
    )
    if owner is None:
        raise MissingRecord("Account unavailable.")


async def get_profile(db: AsyncSession, user_id: UUID) -> DeveloperProfile:
    profile = await db.scalar(
        select(DeveloperProfile).where(DeveloperProfile.user_id == user_id)
    )
    if profile is None:
        raise MissingRecord("Profile unavailable.")
    return profile


async def owned_conversation(
    db: AsyncSession, user_id: UUID, conversation_id: UUID
) -> Conversation:
    row = await db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id, Conversation.user_id == user_id
        )
    )
    if row is None:
        raise MissingRecord("Conversation not found.")
    return row


async def create_conversation(
    db: AsyncSession, user_id: UUID, title: str
) -> Conversation:
    row = Conversation(user_id=user_id, title=title)
    db.add(row)
    await db.flush()
    return row


async def append_message(
    db: AsyncSession, row: Conversation, request_id: UUID, role: str, content: str
) -> ConversationMessage:
    message = ConversationMessage(
        conversation_id=row.id,
        role=role,
        content=content,
        sequence_number=row.next_sequence,
        request_id=request_id,
    )
    row.next_sequence += 1
    row.updated_at = datetime.now(UTC)
    db.add(message)
    await db.flush()
    return message


async def write_profile(
    db: AsyncSession,
    user_id: UUID,
    expected: int,
    result: MergeResult,
    *,
    source_message_id: int | None = None,
    erase: set[str] | None = None,
) -> tuple[int, list[PreferenceChange]]:
    # The caller serializes short user writes; the version also guards work done outside the transaction.
    profile = await get_profile(db, user_id)
    if profile.profile_version != expected:
        raise MemoryConflict(
            "The developer profile changed. Start a new request with its current version."
        )
    erased = result.erased_fields | (erase or set())
    if not result.changes and not erased:
        return expected, []

    values = {change.field_name: change.new_value for change in result.changes}
    version = expected + 1
    values.update(profile_version=version, updated_at=func.now())
    if erased:
        values["context_after"] = func.now()
    updated = await db.execute(
        update(DeveloperProfile)
        .where(
            DeveloperProfile.user_id == user_id,
            DeveloperProfile.profile_version == expected,
        )
        .values(**values)
        .returning(DeveloperProfile.profile_version)
    )
    if updated.scalar_one_or_none() is None:
        raise MemoryConflict(
            "The developer profile changed. Start a new request with its current version."
        )

    if erased:
        await db.execute(
            update(PreferenceHistory)
            .where(
                PreferenceHistory.user_id == user_id,
                PreferenceHistory.field_name.in_(erased),
            )
            .values(previous_value=None, new_value=None)
        )
        await db.execute(
            update(Conversation)
            .where(Conversation.user_id == user_id)
            .values(
                summary=None,
                summary_through_message_id=None,
            )
        )
        await db.execute(
            update(ChatReceipt)
            .where(
                ChatReceipt.user_id == user_id,
                ChatReceipt.finished.is_(True),
            )
            .values(response=None)
        )

    changes = []
    for change in result.changes:
        data = change.model_dump()
        if change.field_name in erased:
            data["previous_value"] = None
        db.add(
            PreferenceHistory(
                user_id=user_id,
                source_message_id=source_message_id,
                profile_version=version,
                **data,
            )
        )
        changes.append(PreferenceChange.model_validate(data))
    return version, changes


@dataclass
class ChatStart:
    conversation_id: UUID
    request_id: UUID
    message_id: int
    profile_version: int
    profile: ProfilePreferences
    github_username: str | None
    summary: str | None
    recent: list[ConversationMessage]
    older: list[ConversationMessage]
    candidate_references: dict[UUID, list[int]]


def active_after() -> datetime:
    return datetime.now(UTC) - timedelta(seconds=settings.AGENT_TIMEOUT_SECONDS + 60)


async def start_chat(
    db: AsyncSession,
    user_id: UUID,
    conversation_id: UUID | None,
    *,
    idempotency_key: str,
    fingerprint: str,
    text: str,
) -> ChatStart | ChatResponse:
    await lock_owner(db, user_id)
    receipt = await db.scalar(
        select(ChatReceipt).where(
            ChatReceipt.user_id == user_id,
            ChatReceipt.idempotency_key == idempotency_key,
        )
    )
    if receipt is not None:
        if receipt.fingerprint != fingerprint:
            raise MemoryConflict("That idempotency key belongs to a different request.")
        if receipt.conversation_id is None or (
            receipt.finished and receipt.response is None
        ):
            raise MemoryConflict("That request was cleared. Use a new idempotency key.")
        if receipt.finished:
            return ChatResponse.model_validate(receipt.response)
        if receipt.created_at < active_after():
            raise MemoryConflict("That request expired. Use a new idempotency key.")
        raise MemoryConflict("That request is still in progress.")

    if conversation_id is None:
        conversation = await create_conversation(db, user_id, "New conversation")
    else:
        conversation = await owned_conversation(db, user_id, conversation_id)
    if conversation.is_archived:
        raise MemoryConflict("Restore the archived conversation before continuing it.")
    pending = await db.scalar(
        select(ChatReceipt.id)
        .where(
            ChatReceipt.conversation_id == conversation.id,
            ChatReceipt.finished.is_(False),
            ChatReceipt.created_at >= active_after(),
        )
        .limit(1)
    )
    if pending is not None:
        raise MemoryConflict("The conversation already has a request in progress.")
    row = await get_profile(db, user_id)
    username = await db.scalar(select(User.github_username).where(User.id == user_id))
    recent, older = await context_messages(db, conversation, row.context_after)
    references = {}
    assistant_turns = [
        message.request_id for message in recent if message.role == "assistant"
    ]
    if assistant_turns:
        previous = await db.execute(
            select(ChatReceipt.id, ChatReceipt.response["candidate_ids"]).where(
                ChatReceipt.id.in_(assistant_turns),
                ChatReceipt.user_id == user_id,
                ChatReceipt.conversation_id == conversation.id,
                ChatReceipt.finished.is_(True),
            )
        )
        references = {request_id: ids for request_id, ids in previous if ids}
    receipt = ChatReceipt(
        user_id=user_id,
        conversation_id=conversation.id,
        idempotency_key=idempotency_key,
        fingerprint=fingerprint,
    )
    db.add(receipt)
    await db.flush()
    message = await append_message(db, conversation, receipt.id, "user", text)
    return ChatStart(
        conversation.id,
        receipt.id,
        message.id,
        row.profile_version,
        ProfilePreferences.model_validate(row),
        username,
        conversation.summary if settings.MEMORY_SUMMARY_ENABLED else None,
        recent,
        older,
        references,
    )


async def context_messages(
    db: AsyncSession, conversation: Conversation, context_after: datetime | None
):
    query = select(ConversationMessage).where(
        ConversationMessage.conversation_id == conversation.id
    )
    if context_after is not None:
        query = query.where(ConversationMessage.created_at >= context_after)
    if (
        settings.MEMORY_SUMMARY_ENABLED
        and conversation.summary_through_message_id is not None
    ):
        query = query.where(
            ConversationMessage.id > conversation.summary_through_message_id
        )

    recent = list(
        reversed(
            (
                await db.scalars(
                    query.order_by(
                        ConversationMessage.sequence_number.desc(),
                    ).limit(settings.MEMORY_RECENT_MESSAGES_LIMIT)
                )
            ).all()
        )
    )
    if not settings.MEMORY_SUMMARY_ENABLED or not recent:
        return recent, []
    threshold = min(
        settings.MEMORY_RECENT_MESSAGES_LIMIT, settings.MEMORY_SUMMARY_TRIGGER_MESSAGES
    )
    threshold = max(threshold + 1, settings.MEMORY_SUMMARY_TRIGGER_MESSAGES)
    batch = (
        await db.scalars(
            query.order_by(
                ConversationMessage.sequence_number,
            ).limit(threshold)
        )
    ).all()
    older = (
        [message for message in batch if message.id < recent[0].id]
        if len(batch) == threshold
        else []
    )
    return recent, older


async def finish_chat(
    db: AsyncSession,
    user_id: UUID,
    started: ChatStart,
    response: ChatResponse,
    result: MergeResult | None,
    summary: tuple[str, int] | None,
) -> ChatResponse:
    await lock_owner(db, user_id)
    conversation = await owned_conversation(db, user_id, started.conversation_id)
    receipt = await db.scalar(
        select(ChatReceipt).where(
            ChatReceipt.id == started.request_id,
            ChatReceipt.user_id == user_id,
            ChatReceipt.conversation_id == conversation.id,
        )
    )
    user_message = await db.get(ConversationMessage, started.message_id)
    if (
        receipt is None
        or receipt.finished
        or receipt.created_at < active_after()
        or user_message is None
        or conversation.next_sequence != user_message.sequence_number + 1
        or conversation.is_archived
    ):
        raise MemoryConflict("The conversation changed before this request finished.")

    if result is not None and response.status not in ("error", "clarification"):
        version, changes = await write_profile(
            db,
            user_id,
            started.profile_version,
            result,
            source_message_id=started.message_id,
        )
        response.profile_version = version
        response.preference_updates = changes
        if summary is not None and not result.erased_fields:
            conversation.summary, conversation.summary_through_message_id = summary
    else:
        current = await get_profile(db, user_id)
        if current.profile_version != started.profile_version:
            raise MemoryConflict(
                "The developer profile changed. Start a new request with its current version."
            )
        response.profile_version = current.profile_version

    if response.status != "error":
        content = response.message
        if response.candidates:
            positions = [
                f"{index}. GitHub issue ID {issue.issue_id} in {issue.repository}: {issue.title[:150]}"
                for index, issue in enumerate(response.candidates, 1)
            ]
            content += "\nPrevious result references:\n" + "\n".join(positions)
        await append_message(
            db,
            conversation,
            receipt.id,
            "assistant",
            content[: settings.MEMORY_MESSAGE_MAX_LENGTH],
        )
    if response.recommendation is not None:
        response.recommendation = await record_exposure(
            db,
            user_id,
            response.recommendation,
            response.profile_version,
            conversation.id,
        )
    receipt.response = response.model_dump(mode="json")
    receipt.finished = True
    return response


async def abandon_chat(db: AsyncSession, user_id: UUID, request_id: UUID) -> None:
    await db.execute(
        update(ChatReceipt)
        .where(
            ChatReceipt.id == request_id,
            ChatReceipt.user_id == user_id,
            ChatReceipt.finished.is_(False),
        )
        .values(finished=True)
    )
