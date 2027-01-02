"""Limit exposure of known credentials and common log secrets."""

import json
import re

_SECRET = re.compile(
    r'(?i)\b(authorization|cookie|password|deviceauth|api[_-]?key|token|secret)\b["\x27\s]*[:=].*'
)


# JSON fields whose names contain a secret word, such as nginx's "http_cookie" or
# "http_authorization". \b misses these because the underscore is a word character. Only the
# value is replaced, so the other fields of a JSON log line stay readable.
_SECRET_JSON = re.compile(
    r'(?i)("[\w.-]*(?:authorization|cookie|password|passwd|secret|token|api[_-]?key|credential)[\w.-]*"\s*:\s*)'
    r'"(?:[^"\\]|\\.)*"'
)


def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    text = _SECRET_JSON.sub(r'\1"[redacted]"', text)
    return _SECRET.sub(r"\1=[redacted]", text)


def clean(value, secrets):
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        # A secret-named field, such as a Loki label "http_cookie", is hidden whatever its value looks like.
        return {redact(k, secrets): "[redacted]" if SECRET_FIELD.search(k) and isinstance(v, (str, list, dict)) and v
                else clean(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, secrets) for v in value]
    return value


def fit(result: dict, budget: int, keep_end: bool) -> dict:
    """Drop list items until the result fits, keeping the newest end of logs. Records how many were left out."""
    def size(value):
        return len(json.dumps(value, ensure_ascii=False).encode())

    if size(result) <= budget:
        return result
    streams = result.get("streams")
    if isinstance(streams, list) and isinstance(result.get("entries"), list):
        # Log results refer to stream labels by index. Parsers such as | json turn each line's fields into
        # labels, so the streams can outweigh the lines. Keep only the streams the kept lines use.
        def shortened(count):
            entries = result["entries"]
            kept = (entries[-count:] if count else []) if keep_end else entries[:count]
            used = sorted({e["stream"] for e in kept if isinstance(e, dict) and isinstance(e.get("stream"), int)
                           and 0 <= e["stream"] < len(streams)})
            index = {old: new for new, old in enumerate(used)}
            kept = [{**e, "stream": index[e["stream"]]} if isinstance(e, dict) and e.get("stream") in index else e
                    for e in kept]
            out = {**result, "streams": [streams[i] for i in used], "entries": kept}
            if count < len(entries):
                out.update(omitted=len(entries) - count,
                           hint="Output was shortened to fit. Narrow the time range or filter, or use line_format "
                                "to keep only the fields you need.")
            return out

        low, high = 0, len(result["entries"])
        while low < high:
            middle = (low + high + 1) // 2
            if size(shortened(middle)) <= budget:
                low = middle
            else:
                high = middle - 1
        fitted = shortened(low)
        return fitted if low and size(fitted) <= budget else {"error": "Result too large; narrow the request"}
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
SECRET_FIELD = re.compile(r"(?i)pass(word|wd|phrase)?$|pass(word|wd|phrase)_|pwd|secret|token|api_?key|cookie|authorization|"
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


def shape(path: str, data, limit: int, offset: int, fields: list[str], budget: int) -> dict:
    """Page a list, or a {"Items": [...]} wrapper, keep chosen fields and fit the result to the budget."""
    items, total = None, None
    if isinstance(data, list):
        items, total = data, len(data)
    elif isinstance(data, dict) and isinstance(data.get("Items"), list):
        items, total = data["Items"], data.get("TotalRecordCount", len(data["Items"]))
    if items is None:
        if fields and isinstance(data, dict):
            data = {k: data[k] for k in fields if k in data}
        return fit({"path": path, "result": data}, budget, keep_end=False)
    page = items[offset:offset + limit]
    if fields:
        page = [{k: item[k] for k in fields if k in item} if isinstance(item, dict) else item for item in page]
    output = {"path": path, "total": total, "offset": offset, "items": page, "more": offset + len(page) < len(items)}
    fitted = fit(output, budget, keep_end=False)
    if isinstance(fitted.get("items"), list) and not fitted["items"] and page:
        fitted["hint"] = "Each item is larger than the result limit. Ask for fewer fields with fields."
    return fitted
