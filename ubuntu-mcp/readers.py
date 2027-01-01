"""Broad read-only diagnostics for investigations on the Ubuntu VM.

The model may read what an engineer would read while debugging: the journal,
systemd units, logs and configuration, file metadata, disk usage and packages.
Nothing here writes. Inputs are validated, paths are resolved before they are
checked, outputs are bounded and common secret patterns are redacted. Home
directories stay unreadable here and, independently, through the service's
ProtectHome=yes.
"""

import collections
import gzip
import grp
import os
import pwd
import re
import stat
import subprocess
from datetime import datetime, timezone
from pathlib import Path

READ_ROOTS = ("/var/log", "/etc", "/lib/systemd", "/usr/lib/systemd", "/run/systemd", "/opt", "/srv", "/usr/local")
HOMES = ("/home", "/root")
# Root-owned wrapper that measures directory sizes as root. See deploy/clanker-du.
PRIVILEGED_DU = "/usr/local/sbin/clanker-du"
DENIED = [re.compile(pattern) for pattern in (
    r"^/etc/g?shadow-?$",
    r"^/etc/ssh/ssh_host_[^/]*_key$",
    r"^/etc/ssl/private(/|$)",
    r"\.key$",
    r"^/etc/clanker-[^/]+/(token|install\.env)$",
)]
UNIT = re.compile(r"^[A-Za-z0-9@._:\\-]{1,200}$")
PATTERN = re.compile(r"^[A-Za-z0-9@._:*?\[\]\\-]{1,200}$")
TIME = re.compile(r"^(-?\d{1,5}(s|min|h|d|w|month|y)|today|yesterday|now|"
                  r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?)$")
PRIORITY = re.compile(r"^(emerg|alert|crit|err|warning|notice|info|debug|[0-7])(\.\.(emerg|alert|crit|err|warning|notice|info|debug|[0-7]))?$")
MAX_LINES = 1000
MAX_LINE = 2000
SECRETS = [
    (re.compile(r"(?i)\b(password|passwd|passphrase|secret|token|api[_-]?key|auth|credential)s?(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1\2<redacted>"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 <redacted>"),
    (re.compile(r"(DeviceAuth\W+)[\w%+/=.~-]+", re.I), r"\1<redacted>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "<private key redacted>"),
]


class ReadError(ValueError):
    """Safe to show the model: names the input, never file contents."""


def redact(text: str) -> str:
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text


def _line(text: str) -> str:
    text = redact(text.rstrip("\n"))
    return text if len(text) <= MAX_LINE else text[:MAX_LINE] + " …"


def _within(path: str, roots) -> bool:
    return any(path == root or path.startswith(root.rstrip("/") + "/") for root in roots)


def _resolve(path: str) -> str:
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path or len(path) > 4096:
        raise ReadError("Path must be absolute")
    resolved = os.path.realpath(path)
    # Written and resolved forms on both sides, in case a home directory is itself a symlink.
    homes = {form for home in HOMES for form in (home, os.path.realpath(home))}
    if _within(os.path.normpath(path), homes) or _within(resolved, homes):
        raise ReadError(f"{path}: home directories are not readable")
    return resolved


def _readable_file(path: str) -> str:
    resolved = _resolve(path)
    if not _within(resolved, READ_ROOTS):
        raise ReadError(f"{path}: outside readable roots {', '.join(READ_ROOTS)}")
    if any(pattern.search(resolved) for pattern in DENIED):
        raise ReadError(f"{path}: holds secrets and is never read")
    return resolved


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def _owner(uid: int, gid: int) -> str:
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        user = str(uid)
    try:
        group = grp.getgrgid(gid).gr_name
    except KeyError:
        group = str(gid)
    return f"{user}:{group}"


# Below the agent's per-tool timeout, so a slow command reports itself instead of vanishing.
def _run(command, timeout=20, limit_lines=None):
    """Run a fixed read-only command. Returns (stdout lines, stderr text). Never raises on exit status."""
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   errors="replace")
    except OSError as error:
        raise ReadError(f"{command[0]} unavailable: {error.strerror}") from None
    lines = []
    try:
        if limit_lines is None:
            out, err = process.communicate(timeout=timeout)
            return out.splitlines(), err
        assert process.stdout is not None
        for raw in process.stdout:
            lines.append(raw)
            if len(lines) >= limit_lines:
                break
        process.kill()
        _, err = process.communicate(timeout=5)
        return [line.rstrip("\n") for line in lines], err
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise ReadError(f"{command[0]} timed out after {timeout} s") from None


def _count(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ReadError(f"{name} must be a whole number from {low} to {high}")
    return value


def journal(unit="", since="", until="", priority="", grep="", lines=200, oldest_first=False, boot=""):
    """Journal entries, newest last. oldest_first reads from the start of the retained history."""
    lines = _count(lines, 1, MAX_LINES, "lines")
    command = ["journalctl", "--no-pager", "-o", "short-iso", "-q"]
    if unit:
        if not UNIT.fullmatch(unit):
            raise ReadError("Invalid unit name")
        command += ["-u", unit]
    for flag, value in (("--since", since), ("--until", until)):
        if value:
            if not TIME.fullmatch(value):
                raise ReadError(f"{flag[2:]} must be like -7d, -12h, yesterday or 2024-01-31 08:00")
            command += [flag, value]
    if priority:
        if not PRIORITY.fullmatch(priority):
            raise ReadError("priority must be a level such as err or warning..err")
        command += ["-p", priority]
    if boot:
        if not re.fullmatch(r"-?\d{1,4}|[0-9a-f]{32}", boot):
            raise ReadError("boot must be an offset such as 0 or -1, or a boot ID")
        command += ["-b", boot]
    if grep:
        if len(grep) > 200:
            raise ReadError("grep must be at most 200 characters")
        command += ["--grep", grep]
    if oldest_first:
        output, error = _run(command, limit_lines=lines)
    else:
        output, error = _run(command + ["-n", str(lines)])
    entries = [_line(line) for line in output if line.strip()]
    result = {"entries": entries, "count": len(entries), "oldest_first": bool(oldest_first)}
    if not entries and error.strip():
        result["error"] = redact(error.strip().splitlines()[-1])[:300]
    return result


def journal_span(unit=""):
    """When a unit's retained journal starts and ends, and how many boots it covers."""
    first = journal(unit=unit, lines=1, oldest_first=True)["entries"]
    last = journal(unit=unit, lines=1)["entries"]
    boots, _ = _run(["journalctl", "--no-pager", "--list-boots", "-q"])
    return {"unit": unit or None, "first_entry": first[0] if first else None,
            "last_entry": last[0] if last else None, "boots_retained": len([b for b in boots if b.strip()])}


def units(state="", pattern=""):
    """Loaded systemd units with their states, optionally filtered."""
    command = ["systemctl", "list-units", "--all", "--no-legend", "--plain", "--no-pager"]
    if state:
        if not re.fullmatch(r"[a-z-]{1,30}", state):
            raise ReadError("Invalid state")
        command.append(f"--state={state}")
    if pattern:
        if not PATTERN.fullmatch(pattern):
            raise ReadError("Invalid unit pattern")
        command.append(pattern)
    output, _ = _run(command)
    rows = []
    for line in output[:500]:
        fields = line.split(None, 4)
        if len(fields) >= 4:
            rows.append({"unit": fields[0], "load": fields[1], "active": fields[2], "sub": fields[3],
                         "description": redact(fields[4]) if len(fields) > 4 else ""})
    return {"units": rows, "count": len(rows), "truncated": len(output) > 500}


UNIT_PROPERTIES = (
    "Id", "Description", "LoadState", "ActiveState", "SubState", "Result", "UnitFileState", "UnitFilePreset",
    "FragmentPath", "DropInPaths", "ActiveEnterTimestamp", "ActiveExitTimestamp", "InactiveEnterTimestamp",
    "StateChangeTimestamp", "ExecMainStartTimestamp", "ExecMainExitTimestamp", "ExecMainStatus", "ExecMainCode",
    "NRestarts", "Requires", "Wants", "RequiredBy", "WantedBy", "After", "TriggeredBy", "User", "ExecStart",
    "WorkingDirectory",
)


def unit(name):
    """One unit's state, history timestamps, dependencies, command and unit file details."""
    if not UNIT.fullmatch(name or ""):
        raise ReadError("Invalid unit name")
    output, _ = _run(["systemctl", "show", name, "--no-pager", "--property=" + ",".join(UNIT_PROPERTIES)])
    properties = {}
    for line in output:
        key, _, value = line.partition("=")
        if key in UNIT_PROPERTIES:
            properties[key] = redact(value)[:MAX_LINE]
    fragment = properties.get("FragmentPath")
    if fragment:
        try:
            info = os.stat(fragment)
            properties["FragmentModified"] = _iso(info.st_mtime)
        except OSError:
            properties["FragmentModified"] = None
    return properties


def read_file(path, lines=200, offset=0, grep="", tail=False):
    """Text lines from a file under the readable roots. gzip logs are decompressed."""
    lines = _count(lines, 1, MAX_LINES, "lines")
    offset = _count(offset, 0, 10_000_000, "offset")
    resolved = _readable_file(path)
    pattern = None
    if grep:
        if len(grep) > 200:
            raise ReadError("grep must be at most 200 characters")
        try:
            pattern = re.compile(grep)
        except re.error:
            raise ReadError("grep is not a valid regular expression") from None
    opener = gzip.open if resolved.endswith(".gz") else open
    try:
        with opener(resolved, "rb") as handle:
            head = handle.read(65536)
            if b"\0" in head:
                raise ReadError(f"{path}: binary file")
            if b"PRIVATE KEY-----" in head:
                raise ReadError(f"{path}: holds a private key and is never read")
            handle.seek(0)
            selected = collections.deque(maxlen=lines) if tail else []
            seen = matched = 0
            for raw in handle:
                text = raw.decode("utf-8", "replace")
                if pattern and not pattern.search(text):
                    continue
                matched += 1
                if tail:
                    selected.append(text)
                    continue
                if seen < offset:
                    seen += 1
                    continue
                if len(selected) < lines:
                    selected.append(text)
                elif matched > offset + lines:
                    break
    except ReadError:
        raise
    except PermissionError:
        raise ReadError(f"{path}: permission denied for the diagnostics account") from None
    except FileNotFoundError:
        raise ReadError(f"{path}: not found") from None
    except IsADirectoryError:
        raise ReadError(f"{path}: is a directory; use list_dir") from None
    except (OSError, EOFError) as error:
        raise ReadError(f"{path}: cannot be read ({type(error).__name__})") from None
    result = [_line(text) for text in selected]
    return {"path": path, "lines": result, "count": len(result),
            "more": (not tail) and matched > offset + len(result)}


def file_info(path):
    """Metadata only: type, size, owner, mode and timestamps. Works on any non-home path."""
    resolved = _resolve(path)
    try:
        info = os.lstat(path)
    except PermissionError:
        raise ReadError(f"{path}: permission denied for the diagnostics account") from None
    except FileNotFoundError:
        return {"path": path, "exists": False}
    kind = ("symlink" if stat.S_ISLNK(info.st_mode) else "directory" if stat.S_ISDIR(info.st_mode)
            else "file" if stat.S_ISREG(info.st_mode) else "other")
    result = {"path": path, "exists": True, "type": kind, "size": info.st_size, "mode": stat.filemode(info.st_mode),
              "owner": _owner(info.st_uid, info.st_gid), "modified": _iso(info.st_mtime),
              "changed": _iso(info.st_ctime)}
    if kind == "symlink":
        result["target"] = resolved
        result["target_exists"] = os.path.exists(resolved)
    return result


def list_dir(path, limit=200):
    """Entries of a non-home directory with type, size, owner and modification time."""
    limit = _count(limit, 1, 1000, "limit")
    resolved = _resolve(path)
    try:
        names = sorted(os.listdir(resolved))
    except PermissionError:
        raise ReadError(f"{path}: permission denied for the diagnostics account") from None
    except FileNotFoundError:
        raise ReadError(f"{path}: not found") from None
    except NotADirectoryError:
        raise ReadError(f"{path}: not a directory") from None
    entries = []
    for name in names[:limit]:
        full = os.path.join(resolved, name)
        try:
            info = os.lstat(full)
        except OSError:
            entries.append({"name": name, "type": "unreadable"})
            continue
        kind = ("symlink" if stat.S_ISLNK(info.st_mode) else "directory" if stat.S_ISDIR(info.st_mode)
                else "file" if stat.S_ISREG(info.st_mode) else "other")
        entries.append({"name": name, "type": kind, "size": info.st_size,
                        "owner": _owner(info.st_uid, info.st_gid), "modified": _iso(info.st_mtime)})
    return {"path": path, "entries": entries, "count": len(names), "truncated": len(names) > limit}


def _filesystem(path):
    """statvfs of the path, or of its nearest ancestor the service account may enter.

    Root measures sizes inside private directories that the service account cannot
    enter. du -x stays on one filesystem, so an ancestor reports the same space
    unless the path is itself a mount point the account cannot enter.
    """
    while True:
        try:
            return os.statvfs(path)
        except PermissionError:
            if path == "/":
                raise ReadError("Cannot read filesystem space") from None
            path = os.path.dirname(path)


def disk_usage(path="/", depth=1, top=25):
    """Largest directories on the same filesystem. Lists what the account could not read."""
    depth = _count(depth, 0, 3, "depth")
    top = _count(top, 1, 100, "top")
    resolved = _resolve(path)
    privileged = os.path.exists(PRIVILEGED_DU)
    if privileged:
        output, error = _run(["sudo", "-n", PRIVILEGED_DU, resolved, str(depth)], timeout=27)
        refused = next((line for line in error.splitlines() if line.startswith("clanker-du: ")), None)
        if refused:
            raise ReadError(refused.removeprefix("clanker-du: "))
        if not output and error.lstrip().startswith("sudo:"):
            # The wrapper is present but sudo refused, for example before the sudoers rule is installed.
            privileged = False
    if not privileged:
        output, error = _run(["du", "-x", "-B1", f"--max-depth={depth}", "--", resolved], timeout=25)
    sizes = []
    for line in output:
        size, _, name = line.partition("\t")
        if size.isdigit():
            sizes.append((int(size), name))
    sizes.sort(reverse=True)
    denied = [line.split("'")[1] for line in error.splitlines() if "Permission denied" in line and "'" in line]
    usage = _filesystem(resolved)
    total, free = usage.f_blocks * usage.f_frsize, usage.f_bavail * usage.f_frsize
    # du prints the requested path's own total last, so without it the scan stopped early.
    complete = any(name == resolved for _, name in sizes)
    notes = []
    if not complete:
        notes.append("The scan hit its time limit; sizes are partial. Measure a narrower path or lower depth.")
    if denied:
        notes.append("Sizes exclude directories the diagnostics account cannot read.")
    return {
        "path": path, "measured_as": "root" if privileged else "diagnostics account", "complete": complete,
        "filesystem_total_gb": round(total / 1e9, 1), "filesystem_free_gb": round(free / 1e9, 1),
        "largest": [{"path": name, "gb": round(size / 1e9, 2)} for size, name in sizes[:top]],
        "unreadable_count": len(denied), "unreadable_examples": denied[:10],
        "note": " ".join(notes) or None,
    }


def packages(pattern):
    """Installed Debian packages matching a name pattern, with version, status and install time."""
    if not PATTERN.fullmatch(pattern or ""):
        raise ReadError("Invalid package pattern")
    output, _ = _run(["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${db:Status-Status}\n", pattern])
    rows = []
    for line in output[:200]:
        name, _, rest = line.partition("\t")
        version, _, status = rest.partition("\t")
        listing = Path("/var/lib/dpkg/info") / f"{name}.list"
        if not listing.exists():
            listing = Path("/var/lib/dpkg/info") / f"{name.split(':')[0]}.list"
        installed = _iso(listing.stat().st_mtime) if listing.exists() else None
        rows.append({"package": name, "version": version, "status": status, "installed": installed})
    return {"packages": rows, "count": len(rows)}


def package_owner(path):
    """Which installed package provides a path, if any."""
    resolved = _resolve(path)
    output, _ = _run(["dpkg", "-S", resolved])
    owners = [line.split(":", 1)[0] for line in output if ":" in line]
    return {"path": path, "packages": owners, "owned": bool(owners)}
