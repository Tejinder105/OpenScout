import re
from dataclasses import dataclass

from app.config import settings
from app.schemas.agent import DeveloperPreferences, HardRequirements
from app.schemas.memory import PreferenceChange, PreferenceUpdate, ProfilePreferences
from app.services.memory.privacy import contains_secret

HARD_FIELDS = frozenset(HardRequirements.model_fields)
ALLOWED_FIELDS = ("required_languages", "required_repositories")
NEGATED_PAIRS = (
    ("required_languages", "excluded_languages"),
    ("required_languages", "excluded_technologies"),
    ("required_repositories", "excluded_repositories"),
    ("required_labels", "excluded_labels"),
)
PERSIST = re.compile(
    r"\b(?:from now on|going forward|always|never|remember|save|forget|no longer|"
    r"my (?:usual|saved|default)|(?:remove|clear|replace) my|"
    r"i (?:also |already )?(?:know|use|work with|have experience|am familiar|"
    r"want to learn|would like to learn|am learning|prefer|am interested|like|dislike))\b",
    re.IGNORECASE,
)
PERSISTENT_SCOPE = re.compile(
    r"\b(?:from now on|going forward|always|never|remember|save|my (?:usual|saved|default))\b",
    re.IGNORECASE,
)
TEMPORARY = re.compile(
    r"\b(?:just this|this time|this search|for now|temporarily|for this request|today only|only today|one time)\b",
    re.IGNORECASE,
)
FOLLOW_UP = re.compile(
    r"\b(?:them|those|they|same|previous|instead|make it|show more|these)\b",
    re.IGNORECASE,
)
REMOVAL = re.compile(
    r"\b(?:forget|remove|clear|delete|reset|no longer|drop|stop|replace|instead)\b",
    re.IGNORECASE,
)
LEARNING = re.compile(r"\b(?:learn|learning|goal|study|practice)\b", re.IGNORECASE)
SKILL = re.compile(
    r"\b(?:know|use|skill|skills|experience|familiar|work with)\b", re.IGNORECASE
)
EXCLUSION = re.compile(
    r"\b(?:no|not|never|exclude|avoid|without|dislike|except|skip|omit)\b",
    re.IGNORECASE,
)
REQUIREMENT = re.compile(
    r"\b(?:only|must|require|required|need|at least|min(?:imum)?|labeled)\b",
    re.IGNORECASE,
)
CONFIRM_PREVIOUS = re.compile(
    r"^(?:yes[,.! ]+)?(?:please )?(?:save that|remember that|make that permanent|make that my default|from now on)[.! ]*$",
    re.IGNORECASE,
)
NO_RETENTION = re.compile(
    r"\b(?:do not|don't|never)\s+(?:save|store|remember|retain)\b", re.IGNORECASE
)


class PreferenceConflict(ValueError):
    pass


@dataclass
class MergeResult:
    profile: ProfilePreferences
    changes: list[PreferenceChange]
    erased_fields: set[str]


def normalized(value: str) -> str:
    return " ".join(value.split())


def key(value: str) -> str:
    return normalized(value).casefold()


def collection(values: list[str]) -> list[str]:
    unique = {}
    for value in values:
        item = normalized(value)
        unique.setdefault(key(item), item)
    return list(unique.values())


def validate_constraints(values: dict) -> None:
    for required, excluded in NEGATED_PAIRS:
        allowed = {key(item) for item in values[required]}
        denied = {key(item) for item in values[excluded]}
        if allowed & denied:
            raise PreferenceConflict("A preference is both required and excluded.")


def merged_value(old, update: PreferenceUpdate):
    action = update.operation
    value = update.value
    if action == "CLEAR":
        return [] if isinstance(old, list) else None
    if isinstance(old, list):
        if not isinstance(value, list) or not value:
            raise PreferenceConflict(
                "List preferences require a nonempty list of values."
            )
        value = collection(value)
        if action == "REMOVE":
            excluded = {key(item) for item in value}
            return [item for item in old if key(item) not in excluded]
        if action == "ADD":
            return collection(old + value)
        # A case-only update leaves the existing spelling and version intact.
        if [key(item) for item in old] == [key(item) for item in value]:
            return old
        return value
    if action != "REPLACE" or isinstance(value, list):
        raise PreferenceConflict("Scalar preferences support REPLACE and CLEAR.")
    if isinstance(value, str):
        value = normalized(value)
        if isinstance(old, str) and key(old) == key(value):
            return old
    return value


def merge(profile: ProfilePreferences, updates: list[PreferenceUpdate]) -> MergeResult:
    values = profile.model_dump()
    initial = dict(values)
    operations = {}
    for update in updates:
        if update.operation == "NO_CHANGE":
            continue
        if update.clarification_required:
            raise PreferenceConflict("Please clarify the preference change.")
        old = values[update.field]
        new = merged_value(old, update)
        incoming = new if isinstance(new, list) else [new]
        if any(isinstance(item, str) and contains_secret(item) for item in incoming):
            raise PreferenceConflict("Preferences cannot contain credentials.")
        if (
            isinstance(new, list)
            and len(new) > settings.MEMORY_MAX_PREFERENCES_PER_FIELD
        ):
            raise PreferenceConflict("The preference collection is full.")
        if new != old:
            values[update.field] = new
            operations[update.field] = update.operation
            if update.field == "excluded_technologies":
                denied = {key(item) for item in new} - {key(item) for item in old}
                previous_interests = values["interests"]
                values["interests"] = [
                    item for item in previous_interests if key(item) not in denied
                ]
                if previous_interests != values["interests"]:
                    operations["interests"] = "REMOVE"

    validate_constraints(values)
    profile = ProfilePreferences.model_validate(values)
    changes = []
    erased_fields = set()
    for field, operation in operations.items():
        old, new = initial[field], values[field]
        if old == new:
            continue
        erased = (
            bool({key(item) for item in old} - {key(item) for item in new})
            if isinstance(old, list)
            else old is not None
        )
        if erased:
            erased_fields.add(field)
        changes.append(
            PreferenceChange(
                field_name=field,
                operation=operation,
                previous_value=old,
                new_value=new,
            )
        )
    return MergeResult(profile, changes, erased_fields)


def supported(update: PreferenceUpdate, latest: str, prior_user: list[str]) -> bool:
    if update.operation == "NO_CHANGE":
        return True
    evidence = update.evidence
    if not evidence or contains_secret(evidence):
        return False
    in_latest = key(evidence) in key(latest)
    confirmed = bool(
        update.scope == "persistent"
        and not in_latest
        and CONFIRM_PREVIOUS.fullmatch(latest.strip())
        and prior_user
        and key(evidence) in key(prior_user[0])
    )
    if not in_latest and not (
        confirmed
        or update.scope == "temporary"
        and FOLLOW_UP.search(latest)
        and any(key(evidence) in key(message) for message in prior_user)
    ):
        return False
    if update.scope == "persistent":
        if NO_RETENTION.search(latest):
            return False
        sentences = re.split(r"(?<=[.!?;])\s+", prior_user[0] if confirmed else latest)
        contextual_evidence = next(
            (sentence for sentence in sentences if key(evidence) in key(sentence)),
            evidence,
        )
        if not confirmed and (
            TEMPORARY.search(contextual_evidence)
            or not (
                PERSIST.search(evidence) or PERSISTENT_SCOPE.search(contextual_evidence)
            )
        ):
            return False
        if re.search(
            r"\b(?:example|hypothetical|suppose|imagine|quote)\b",
            contextual_evidence,
            re.IGNORECASE,
        ):
            return False
    if update.operation in ("REMOVE", "CLEAR") and not REMOVAL.search(evidence):
        return False
    if update.operation == "CLEAR":
        terms = [
            word
            for word in update.field.split("_")
            if word not in {"preferred", "required", "excluded", "additional"}
        ]
        if not any(
            term.rstrip("s") in key(evidence) for term in terms
        ) and not re.search(
            r"\ball (?:my |saved )?preferences\b",
            evidence,
            re.IGNORECASE,
        ):
            return False
    if update.field in ("skills", "learning_goals") and update.operation in (
        "ADD",
        "REPLACE",
    ):
        if update.field == "skills" and not SKILL.search(evidence):
            return False
        if update.field == "learning_goals" and not LEARNING.search(evidence):
            return False
    if update.operation in ("ADD", "REPLACE"):
        if update.field.startswith("excluded_") and not EXCLUSION.search(evidence):
            return False
        if (
            update.field.startswith("required_") or update.field == "min_stars"
        ) and not REQUIREMENT.search(evidence):
            return False
    values = update.value if isinstance(update.value, list) else [update.value]
    return all(
        item is None
        or re.search(rf"(?<!\w){re.escape(key(str(item)))}(?!\w)", key(evidence))
        for item in values
    )


def effective_profile(
    saved: ProfilePreferences, temporary: list[PreferenceUpdate]
) -> ProfilePreferences:
    values = saved.model_dump()
    soft = [update for update in temporary if update.field not in HARD_FIELDS]
    effective = merge(saved, soft).profile.model_dump()
    temporary_hard = [update for update in temporary if update.field in HARD_FIELDS]
    if any(update.operation in ("REMOVE", "CLEAR") for update in temporary_hard):
        raise PreferenceConflict("Please confirm how to change your saved restriction.")
    hard = merge(ProfilePreferences(), temporary_hard).profile.model_dump()
    for field in HARD_FIELDS:
        old, new = values[field], hard[field]
        if new is None or new == []:
            continue
        if field in ALLOWED_FIELDS and old:
            allowed = {key(item) for item in new}
            effective[field] = [item for item in old if key(item) in allowed]
            if not effective[field]:
                raise PreferenceConflict(
                    "This search conflicts with a saved requirement."
                )
        elif field == "min_stars":
            effective[field] = max(old or 0, new)
        else:
            effective[field] = collection(old + new)
    validate_constraints(effective)
    return ProfilePreferences.model_validate(effective)


def agent_preferences(profile: ProfilePreferences) -> DeveloperPreferences:
    return DeveloperPreferences(
        technical_skills=profile.skills,
        programming_languages=profile.programming_languages,
        frameworks_and_tools=profile.frameworks,
        experience_level=profile.experience_level,
        areas_of_interest=profile.interests,
        desired_contribution_skills=profile.learning_goals,
        preferred_contribution_types=profile.preferred_contribution_types,
        preferred_difficulty=profile.preferred_difficulty,
        preferred_repositories=profile.preferred_repositories,
        additional_preferences=profile.additional_preferences,
        hard_requirements=HardRequirements.model_validate(
            {field: getattr(profile, field) for field in HARD_FIELDS}
        ),
    )
