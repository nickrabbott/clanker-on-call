"""Limit exposure of known credentials and common log secrets."""

import json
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


def fit(result: dict, budget: int, keep_end: bool) -> dict:
    """Drop list items until the result fits, keeping the newest end of logs. Records how many were left out."""
    def size(value):
        return len(json.dumps(value, ensure_ascii=False).encode())

    if size(result) <= budget:
        return result
    key = next((k for k in ("entries", "lines", "units", "packages", "largest", "series", "processes", "listening", "items") if isinstance(result.get(k), list)),
               None)
    if key is None:
        return {"error": "Result too large; narrow the request"}
    items = list(result[key])

    def shortened(count):
        kept = (items[-count:] if count else []) if keep_end else items[:count]
        return {**result, key: kept, "omitted": len(items) - count,
                "hint": "Output was shortened to fit. Narrow with since, grep, lines or offset."}

    # Binary search for the most items that fit, measuring the exact result returned.
    low, high = 0, len(items)
    while low < high:
        middle = (low + high + 1) // 2
        if size(shortened(middle)) <= budget:
            low = middle
        else:
            high = middle - 1
    return shortened(low) if size(shortened(low)) <= budget else {"error": "Result too large; narrow the request"}


# Fields whose names mark a secret, in any case convention: password, bindpw, AccessToken, privatekey, api_key.
SECRET_FIELD = re.compile(r"(?i)pass(word|wd|phrase)?$|pass(word|wd|phrase)_|pwd|secret|token|api_?key|"
                          r"private_?key|privatekey|bindpw|credential|keytab|hash$|^key$|^otp|psk|community|"
                          r"^attributes$")


def hide_secrets(value):
    """Replace secret-named fields' values. Flags and numbers stay, so 'password_disabled: true' still reads."""
    if isinstance(value, dict):
        return {key: "[redacted]" if SECRET_FIELD.search(key) and isinstance(value[key], (str, list, dict))
                and value[key] else hide_secrets(value[key]) for key in value}
    if isinstance(value, list):
        return [hide_secrets(item) for item in value]
    return value
