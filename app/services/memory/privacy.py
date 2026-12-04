import re

# Recognizable bearer tokens, connection URLs, secret assignments and private-key blocks.
_SECRET = re.compile(
    r"(?is)-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?(?:-----END [^-\r\n]*PRIVATE KEY-----|\Z)"
    r"|\b(?:gh[pousr]_[a-z0-9_]{12,}|github_pat_[a-z0-9_]{12,}|sk-(?:or-v1-|proj-)?[a-z0-9_-]{16,}|AKIA[A-Z0-9]{16}|osess_[a-z0-9_-]{32,})\b"
    r"|(?<![a-z0-9_-])AIza[a-z0-9_-]{35}(?![a-z0-9_-])"
    r"|\b(?:postgres(?:ql)?(?:\+[a-z0-9]+)?|mysql|mongodb(?:\+srv)?|redis)://[^\s\x22\x27]+"
    r"|\bbearer\s+[a-z0-9._~-]{12,}"
    r"|\b(?:[a-z0-9_]*(?:api[_ -]?key|token|secret|password|database_url))\s*[:=]\s*[\x22\x27]?[^\s,;\x22\x27]{4,}"
)


def redact(value: str) -> str:
    return _SECRET.sub("[redacted credential]", value)


def contains_secret(value: str) -> bool:
    return redact(value) != value


def safe_value(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [safe_value(item) for item in value]
    if isinstance(value, dict):
        return {key: safe_value(item) for key, item in value.items()}
    return value
