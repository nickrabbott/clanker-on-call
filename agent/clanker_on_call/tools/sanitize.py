"""Limit exposure of known credentials and common log secrets."""

import re

_SECRET = re.compile(
    r'(?i)\b(authorization|cookie|password|deviceauth|api[_-]?key|token|secret)\b["\x27\s]*[:=].*'
)


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return _SECRET.sub(r"\1=[redacted]", text)


def clean(value, secrets):
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {redact(k, secrets): clean(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, secrets) for v in value]
    return value
