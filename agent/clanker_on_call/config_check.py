"""Report every configuration problem at once, without contacting any service.

`serve` stops at the first problem it meets. This check keeps going: it reads
the settings file, opens every referenced secret and path, checks the data
and sign-in directories, and builds each component `serve` builds. Messages
name TOML keys, paths and reasons, never values. Run it where the agent runs,
for example inside the image with production mounts, so permissions and
paths are the real ones.
"""

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from clanker_on_call import config
from clanker_on_call.config import SettingError, get_setting
from clanker_on_call.settings_file import (
    SECTIONS, SettingsFileError, describe, file_reason, file_settings, key_for, secret_reference,
)

PATH_SETTINGS = {name for keys in SECTIONS.values() for name, kind in keys.values() if kind == "path"}


def _directory(setting: str, path: str) -> str | None:
    """A writable directory, or a reason it is not. Nothing is written."""
    target = Path(path)
    if not target.exists():
        parent = target.parent
        if parent.is_dir() and os.access(parent, os.W_OK):
            return None  # The agent creates it on first start.
        return f"{key_for(setting)} at {path}: not found and cannot be created"
    if not target.is_dir():
        return f"{key_for(setting)} at {path}: not a directory"
    if not os.access(target, os.W_OK | os.X_OK):
        return f"{key_for(setting)} at {path}: permission denied for uid {os.getuid()} gid {os.getgid()}"
    return None


def _components() -> list[tuple[str, Callable[[], object]]]:
    """What `serve` builds, in order. Each runs independently so one failure hides no other."""
    from clanker_on_call import approvals
    from clanker_on_call.notifications import slack_approvals

    def maintenance():
        from clanker_on_call.history import History
        # Approvals records decisions in SQLite. Use a throwaway database, never the real history.
        with tempfile.TemporaryDirectory() as scratch:
            actions = approvals.configured(History(scratch))
            slack_approvals.configured(actions, beta=False, muted=False)

    def notifications():
        if get_setting("CLANKER_SLACK_ALERTS", "false").lower() == "true":
            get_setting("SLACK_WEBHOOK_URL")
        if get_setting("CLANKER_NOTIFY_APP_UPDATES", "false").lower() == "true":
            get_setting("APP_UPDATES_SLACK_WEBHOOK_URL")

    return [
        ("checks", config.load_checks),
        ("diagnostics", config.investigation_tools),
        ("limits", config.Limits.from_settings),
        ("model", config.model_provider),
        ("notifications", notifications),
        ("maintenance", maintenance),
    ]


def check() -> list[tuple[str, str, str]]:
    """Return (level, area, message) rows. Levels are FAIL, WARN and OK."""
    rows: list[tuple[str, str, str]] = []
    path = os.environ.get("CLANKER_CONFIG", "").strip()
    if not path:
        return [("FAIL", "settings", "CLANKER_CONFIG is not set, so every setting uses its default")]
    try:
        flat = file_settings()
    except SettingsFileError as error:
        return [("FAIL", "settings", str(error))]
    rows.append(("OK", "settings", f"{len(flat)} settings read from {path}"))

    for name in sorted(n for n in flat if secret_reference(n)):
        try:
            config._read_secret(name[:-5], flat[name])
        except SettingError as error:
            rows.append(("FAIL", "secrets", str(error)))

    include_xmltv = flat.get("CLANKER_INCLUDE_XMLTV", "true") == "true"
    for name in sorted(PATH_SETTINGS & flat.keys()):
        if name == "XMLTV_PATH" and not include_xmltv:
            continue
        target = Path(flat[name])
        if not target.is_absolute():
            rows.append(("WARN", "paths", f"{key_for(name)} is relative ({target}), so it depends on the working "
                                          'directory. Use an absolute path or { file = "..." }'))
        if not target.is_file():
            rows.append(("FAIL", "paths", f"{key_for(name)} at {target}: "
                                          f"{'not a file' if target.exists() else 'not found'}"))
        elif not os.access(target, os.R_OK):
            rows.append(("FAIL", "paths", f"{key_for(name)} at {target}: "
                                          f"permission denied for uid {os.getuid()} gid {os.getgid()}"))

    if "CLANKER_DATA" not in flat:
        rows.append(("WARN", "storage", "clanker.data_dir is not set. History goes to ./data, "
                                        "which a read-only container cannot create"))
    elif problem := _directory("CLANKER_DATA", flat["CLANKER_DATA"]):
        rows.append(("FAIL", "storage", problem))
    if flat.get("MODEL_PROVIDER") == "openai":
        if "CLANKER_AUTH_DIR" not in flat:
            rows.append(("WARN", "storage", "clanker.auth_dir is not set. The ChatGPT sign-in uses the home directory"))
        elif problem := _directory("CLANKER_AUTH_DIR", flat["CLANKER_AUTH_DIR"]):
            rows.append(("FAIL", "storage", problem))
    if flat.get("CLANKER_SLACK_ALERTS") == "true" and "CLANKER_NOTIFY_DEPLOY" not in flat:
        rows.append(("WARN", "notifications", "slack.notify_deploy is not set, so deployments are not announced"))

    for area, build in _components():
        try:
            build()
        except SettingError as error:
            rows.append(("FAIL", area, str(error)))
        except OSError as error:
            where = f" at {error.filename}" if error.filename else ""
            rows.append(("FAIL", area, f"{type(error).__name__}{where}: {file_reason(error)}"))
        except ValueError as error:
            rows.append(("FAIL", area, describe(str(error))))
    return rows


def report(rows: list[tuple[str, str, str]]) -> int:
    for level, area, message in rows:
        print(f"{level:<5} {area:<14} {message}")
    failures = sum(level == "FAIL" for level, _, _ in rows)
    print(f"{failures} problem{'s' if failures != 1 else ''} found" if failures else "Configuration OK")
    return 1 if failures else 0
