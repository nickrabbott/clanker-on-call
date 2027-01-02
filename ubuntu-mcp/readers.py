"""Broad read-only diagnostics for investigations on the Ubuntu VM.

The model may read what an engineer would read while debugging: the journal,
systemd units, logs and configuration, file metadata, disk usage, packages,
processes, resource pressure, network state and mounts.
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
import threading
import time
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


def _stream(command, limit_lines, timeout=20):
    """Up to limit_lines of a command's output within timeout. Returns (lines, stderr, complete).

    Keeps what arrived when time runs out, so a slow search still answers with its first matches.
    """
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   errors="replace")
    except OSError as error:
        raise ReadError(f"{command[0]} unavailable: {error.strerror}") from None
    lines = []

    def read():
        assert process.stdout is not None
        for raw in process.stdout:
            lines.append(raw.rstrip("\n"))
            if len(lines) >= limit_lines:
                break

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(timeout)
    finished = not reader.is_alive()
    process.kill()
    try:
        _, err = process.communicate(timeout=5)
    except (subprocess.TimeoutExpired, ValueError):
        err = ""
    reader.join(1)
    # Complete when the command ended or the line limit was reached before the deadline.
    return list(lines[:limit_lines]), err or "", finished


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
    # Newest first, so a search that runs out of time still returns the entries closest to now.
    output, error, complete = _stream(command if oldest_first else command + ["-r", "-n", str(lines)], lines)
    entries = [_line(line) for line in output if line.strip()]
    if not oldest_first:
        entries.reverse()
    result = {"entries": entries, "count": len(entries), "oldest_first": bool(oldest_first), "complete": complete}
    if not complete:
        reached = entries[-1 if oldest_first else 0].split(" ", 1)[0] if entries else None
        direction = "later" if oldest_first else "earlier"
        result["note"] = (f"The search stopped after 20 s. Entries {direction} than {reached} were not searched; "
                          "narrow the time range, unit or pattern to see them." if reached else
                          "The search stopped after 20 s before finding a match; narrow the time range, unit or "
                          "pattern.")
    if not entries and error.strip():
        result["error"] = redact(error.strip().splitlines()[-1])[:300]
    return result


def journal_span(unit=""):
    """When a unit's retained journal starts and ends, and how many boots it covers."""
    first = journal(unit=unit, lines=1, oldest_first=True)["entries"]
    last = journal(unit=unit, lines=1)["entries"]
    try:
        boots, _ = _run(["journalctl", "--no-pager", "--list-boots", "-q"], timeout=10)
        count = len([b for b in boots if b.strip()])
    except ReadError:
        count = None  # Listing boots reads every journal file; a large journal can take too long.
    return {"unit": unit or None, "first_entry": first[0] if first else None,
            "last_entry": last[0] if last else None, "boots_retained": count}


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


# Processes and resources come straight from /proc. Replaced in tests with a fake tree.
PROC = "/proc"
TICKS = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
# Long enough to see what is busy now, short enough to stay well inside the tool timeout.
SAMPLE_SECONDS = 1.0
MATCH = re.compile(r"^[A-Za-z0-9@._:/+ -]{1,100}$")
MAX_COMMAND = 500
STATES = {"R": "running", "S": "sleeping", "D": "uninterruptible (usually waiting on disk or network storage)",
          "Z": "zombie", "T": "stopped", "t": "stopped by debugger", "I": "idle kernel thread", "X": "dead"}
# Command-line flags take values after a space as well as after = or :.
FLAG_SECRET = re.compile(r"(?i)(--?[\w.-]*(password|passwd|secret|token|api[_-]?key|credential)[\w.-]*)(\s+)(?!-)(\S+)")


def _proc(*parts) -> str:
    return Path(PROC, *parts).read_text(errors="replace")


def _process_stat(pid):
    """comm, state, ppid, cpu ticks, start ticks, rss pages and threads from /proc/<pid>/stat."""
    raw = _proc(pid, "stat")
    head, _, tail = raw.rpartition(")")
    fields = tail.split()
    return {"comm": head.partition("(")[2], "state": fields[0], "ppid": int(fields[1]),
            "ticks": int(fields[11]) + int(fields[12]), "start": int(fields[19]), "threads": int(fields[17]),
            "rss": int(fields[21])}


def _sample():
    processes = {}
    for entry in os.scandir(PROC):
        if entry.name.isdigit():
            try:
                processes[entry.name] = _process_stat(entry.name)
            except (OSError, ValueError, IndexError):
                continue  # Exited between listing and reading.
    return processes


def _process_user(pid):
    try:
        for line in _proc(pid, "status").splitlines():
            if line.startswith("Uid:"):
                uid = int(line.split()[1])
                try:
                    return pwd.getpwuid(uid).pw_name
                except KeyError:
                    return str(uid)
    except OSError:
        pass
    return None


def _command(pid, comm):
    try:
        raw = Path(PROC, pid, "cmdline").read_bytes()
    except OSError:
        raw = b""
    text = raw.replace(b"\0", b" ").decode(errors="replace").strip()
    if not text:
        return f"[{comm}]"  # Kernel threads have no command line.
    text = redact(FLAG_SECRET.sub(r"\1\3<redacted>", text))
    return text if len(text) <= MAX_COMMAND else text[:MAX_COMMAND] + " …"


def _meminfo():
    values = {}
    for line in _proc("meminfo").splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[name] = int(parts[0]) * 1024
    return values


def _boot_time():
    for line in _proc("stat").splitlines():
        if line.startswith("btime "):
            return int(line.split()[1])
    raise ReadError("Boot time unavailable")


def processes(sort="cpu", match="", limit=25):
    """Processes now, by current CPU (sampled over one second) or resident memory, with state counts."""
    if sort not in ("cpu", "memory"):
        raise ReadError("sort must be cpu or memory")
    if match and not MATCH.fullmatch(match):
        raise ReadError("match may hold letters, digits, spaces and @ . _ : / + - only")
    limit = _count(limit, 1, 200, "limit")
    before = _sample()
    time.sleep(SAMPLE_SECONDS)
    after = _sample()
    boot = _boot_time()
    total_memory = _meminfo().get("MemTotal") or 1
    states = collections.Counter(STATES.get(p["state"], p["state"]) for p in after.values())
    rows = []
    for pid, current in after.items():
        previous = before.get(pid)
        # A process that started during the sample used all its ticks inside it.
        used = current["ticks"] - (previous["ticks"] if previous and previous["start"] == current["start"] else 0)
        rows.append((pid, current, used / TICKS / SAMPLE_SECONDS * 100 if SAMPLE_SECONDS else 0.0))
    if sort == "cpu":
        rows.sort(key=lambda row: (row[2], row[1]["rss"]), reverse=True)
    else:
        rows.sort(key=lambda row: row[1]["rss"], reverse=True)
    selected = []
    needle = match.lower()
    for pid, current, cpu in rows:
        command = _command(pid, current["comm"])
        user = _process_user(pid)
        if needle and needle not in f"{command} {current['comm']} {user}".lower():
            continue
        memory = current["rss"] * PAGE
        selected.append({
            "pid": int(pid), "ppid": current["ppid"], "user": user,
            "state": STATES.get(current["state"], current["state"]),
            "cpu_percent": round(cpu, 1), "memory_mb": round(memory / 1e6, 1),
            "memory_percent": round(memory / total_memory * 100, 1), "threads": current["threads"],
            "started": _iso(boot + current["start"] / TICKS), "command": command,
        })
        if len(selected) >= limit:
            break
    return {
        "sorted_by": sort, "sample_seconds": SAMPLE_SECONDS, "cpu_count": os.cpu_count(),
        "total_processes": len(after), "states": dict(states), "processes": selected,
        "note": "cpu_percent is of one core, so a busy multithreaded process can exceed 100.",
    }


def _pressure(resource):
    try:
        text = _proc("pressure", resource)
    except OSError:
        return None
    result = {}
    for line in text.splitlines():
        kind, *pairs = line.split()
        values = dict(pair.split("=", 1) for pair in pairs)
        result[kind] = {name: float(values[name]) for name in ("avg10", "avg60", "avg300") if name in values}
    return result


def _cpu_times():
    for line in _proc("stat").splitlines():
        if line.startswith("cpu "):
            return [int(value) for value in line.split()[1:9]]
    raise ReadError("CPU times unavailable")


def resources():
    """Load, CPU time split (sampled over one second), memory, swap, pressure, open files and OOM kills."""
    before = _cpu_times()
    time.sleep(SAMPLE_SECONDS)
    after = _cpu_times()
    deltas = [b - a for a, b in zip(before, after)]
    elapsed = sum(deltas) or 1
    names = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
    cpu = {name: round(delta / elapsed * 100, 1) for name, delta in zip(names, deltas)}
    load = _proc("loadavg").split()
    running, _, tasks = load[3].partition("/")
    memory = _meminfo()
    mb = lambda name: round(memory.get(name, 0) / 1e6, 1)  # noqa: E731
    total, available = memory.get("MemTotal", 0), memory.get("MemAvailable", 0)
    try:
        allocated, _, maximum = (int(value) for value in _proc("sys", "fs", "file-nr").split())
        # The kernel reports no limit as the largest signed 64-bit number.
        files = {"open": allocated, "max": "unlimited" if maximum >= 2**63 - 1 else maximum}
    except (OSError, ValueError):
        files = None
    oom_kills = None
    try:
        for line in _proc("vmstat").splitlines():
            if line.startswith("oom_kill "):
                oom_kills = int(line.split()[1])
    except OSError:
        pass
    uptime = float(_proc("uptime").split()[0])
    pressure = {name: _pressure(name) for name in ("cpu", "memory", "io")}
    return {
        "cpu_count": os.cpu_count(),
        "load": {"1m": float(load[0]), "5m": float(load[1]), "15m": float(load[2]),
                 "runnable": int(running), "tasks": int(tasks)},
        "cpu_percent": cpu,
        "memory_mb": {"total": mb("MemTotal"), "available": mb("MemAvailable"), "free": mb("MemFree"),
                      "cached": mb("Cached"), "dirty": mb("Dirty"), "shared": mb("Shmem"),
                      "committed": mb("Committed_AS"), "swap_total": mb("SwapTotal"), "swap_free": mb("SwapFree")},
        "memory_used_percent": round((total - available) / total * 100, 1) if total else None,
        "pressure": pressure if any(pressure.values()) else None,
        "open_files": files,
        "oom_kills_since_boot": oom_kills,
        "booted": _iso(time.time() - uptime),
        "note": "cpu_percent splits all cores' time over the sample; steal is time the hypervisor gave to other "
                "guests. pressure avg10/60/300 is the share of time tasks stalled waiting for the resource. "
                "Read kernel OOM messages with the journal.",
    }


# Network and mounts. ip, ss and resolvectl run unprivileged: listening ports are visible, the
# processes behind other users' sockets are not. Mounts come from PID 1's table, because this
# service's own namespace hides homes and gives it a private /tmp.
HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,62}[A-Za-z0-9_])?(?:\.[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,62}[A-Za-z0-9_])?)*\.?$")
NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "9p", "ceph", "glusterfs"}
PSEUDO_FS = {"proc", "sysfs", "devtmpfs", "devpts", "securityfs", "cgroup", "cgroup2", "pstore", "bpf", "debugfs",
             "tracefs", "configfs", "fusectl", "mqueue", "hugetlbfs", "autofs", "binfmt_misc", "nsfs", "efivarfs",
             "squashfs", "rpc_pipefs", "fuse.portal", "ramfs"}


def _json(command):
    import json

    output, error = _run(command, timeout=10)
    try:
        return json.loads("\n".join(output) or "[]")
    except ValueError:
        raise ReadError(f"{command[0]} returned unreadable output: {error.strip()[:200]}") from None


def _endpoint(text):
    host, _, port = text.rpartition(":")
    return host.strip("[]"), port


def _dns_servers():
    output, _ = _run(["resolvectl", "dns"], timeout=10)
    servers = {}
    for line in output:
        scope, _, addresses = line.partition(":")
        if addresses.strip():
            servers[scope.strip()] = addresses.split()
    return servers


def network():
    """Interfaces with addresses and state, routes, DNS servers per link, and listening sockets."""
    interfaces = [{
        "name": item.get("ifname"), "state": item.get("operstate"), "mtu": item.get("mtu"),
        "mac": item.get("address"),
        "addresses": [f"{a.get('local')}/{a.get('prefixlen')}" for a in item.get("addr_info", [])],
    } for item in _json(["ip", "-j", "address"])]
    routes = [{key: item[key] for key in ("dst", "gateway", "dev", "protocol", "metric", "prefsrc") if key in item}
              for item in _json(["ip", "-j", "route"])]
    output, _ = _run(["ss", "-H", "-tuln"], timeout=10)
    listening = []
    for line in output:
        fields = line.split()
        if len(fields) >= 5:
            address, port = _endpoint(fields[4])
            listening.append({"protocol": fields[0], "address": address, "port": port})
    listening.sort(key=lambda row: (row["protocol"], int(row["port"]) if row["port"].isdigit() else 0))
    return {"interfaces": interfaces, "routes": routes, "dns_servers": _dns_servers(), "listening": listening,
            "note": "Processes behind listening sockets are not shown; match ports with ubuntu_processes "
                    "and unit configuration."}


def connections(limit=50):
    """TCP sockets by state, and the busiest remote peers of established connections."""
    limit = _count(limit, 1, 200, "limit")
    output, _ = _run(["ss", "-H", "-tan"], timeout=10, limit_lines=20000)
    rows = []
    for line in output:
        fields = line.split()
        if fields and fields[0] in ("tcp", "tcp6"):
            fields = fields[1:]
        if len(fields) >= 5:
            rows.append(fields)
    states = collections.Counter(fields[0] for fields in rows)
    listening = {_endpoint(fields[3])[1] for fields in rows if fields[0] == "LISTEN"}
    peers = collections.Counter()
    for fields in rows:
        if fields[0] != "ESTAB":
            continue
        peer, peer_port = _endpoint(fields[4])
        local_port = _endpoint(fields[3])[1]
        # Group by the service port: ours for inbound connections, theirs for outbound ones.
        if local_port in listening:
            peers[("inbound", peer, local_port)] += 1
        else:
            peers[("outbound", peer, peer_port)] += 1
    return {
        "states": dict(states), "total": sum(states.values()),
        "entries": [{"direction": direction, "peer": peer, "service_port": port, "connections": count}
                    for (direction, peer, port), count in peers.most_common(limit)],
    }


def mounts():
    """The host's mounts with source, type and options, and space and inode use for local filesystems."""
    rows = []
    skipped = 0
    try:
        table, seen_from = _proc("1", "mountinfo"), "host"
    except PermissionError:
        table, seen_from = _proc("self", "mountinfo"), "diagnostics service namespace"
    for line in table.splitlines():
        fields = line.split()
        if "-" not in fields:
            continue
        separator = fields.index("-")
        target, options = fields[4].replace("\\040", " "), fields[5]
        fstype, source = fields[separator + 1], fields[separator + 2]
        if fstype in PSEUDO_FS:
            skipped += 1
            continue
        row = {"target": target, "source": source, "type": fstype,
               "read_only": options.split(",")[0] == "ro"}
        if fstype in NETWORK_FS:
            row["usage"] = "network filesystem not measured"
        elif _within(target, HOMES):
            row["usage"] = "hidden from the diagnostics service"
        else:
            try:
                stats = os.statvfs(target)
                total = stats.f_blocks * stats.f_frsize
                used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
                row.update({
                    "size_gb": round(total / 1e9, 2),
                    "used_percent": round(used / (used + stats.f_bavail * stats.f_frsize) * 100, 1)
                    if used + stats.f_bavail else 0.0,
                    "free_gb": round(stats.f_bavail * stats.f_frsize / 1e9, 2),
                    "inodes_used_percent": round((stats.f_files - stats.f_ffree) / stats.f_files * 100, 1)
                    if stats.f_files else None,
                })
            except OSError as error:
                row["usage"] = f"not measured: {error.strerror}"
        rows.append(row)
    return {"seen_from": seen_from, "entries": rows, "count": len(rows), "pseudo_filesystems_skipped": skipped}


def resolve(name):
    """Resolve a host name through the VM's own resolver, as its services would."""
    import socket
    import threading

    if not isinstance(name, str) or not HOSTNAME.fullmatch(name):
        raise ReadError("Expected a host name")
    result = {}

    def lookup():
        try:
            answers = socket.getaddrinfo(name, None, proto=socket.IPPROTO_TCP)
            result["addresses"] = sorted({answer[4][0] for answer in answers})
        except socket.gaierror as error:
            result["error"] = error.strerror

    started = time.monotonic()
    worker = threading.Thread(target=lookup, daemon=True)
    worker.start()
    worker.join(10)
    elapsed = round((time.monotonic() - started) * 1000)
    if worker.is_alive():
        return {"name": name, "resolved": False, "error": "Lookup timed out after 10 s", "ms": elapsed}
    if "error" in result:
        return {"name": name, "resolved": False, "error": result["error"], "ms": elapsed}
    return {"name": name, "resolved": True, "addresses": result["addresses"], "ms": elapsed}
