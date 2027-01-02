"""Broad read-only diagnostics on the Ubuntu VM, served by ubuntu-mcp/readers.py.

The server validates every input again and decides what is readable. These
models give the model an accurate schema and reject malformed requests before
they leave the agent. Results are fitted to the observation size limit here,
because an oversized result would otherwise reach the model only as an error.
"""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, JsonValue

from clanker_on_call.services.vm import McpReadError, UbuntuMcpClient
from clanker_on_call.tools.registry import Arguments, ToolSpec
from clanker_on_call.tools.sanitize import clean, fit

Text = Annotated[str, Field(max_length=200)]
Path = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"^/")]


class JournalArguments(Arguments):
    unit: Text = ""
    since: Text = Field("", description="Start time, such as -7d, -12h, yesterday or 2024-01-31 08:00.")
    until: Text = ""
    priority: Text = Field("", description="A level such as err, or a range such as warning..err.")
    grep: Text = Field("", description="Regular expression the message must match.")
    lines: int = Field(200, ge=1, le=1000)
    oldest_first: bool = Field(False, description="Read from the start of the retained history instead of the end.")
    boot: Text = Field("", description="0 for the current boot, -1 for the previous one, or a boot ID.")


class UnitArguments(Arguments):
    unit: Text = ""


class UnitListArguments(Arguments):
    state: Text = Field("", description="Such as failed, active or inactive.")
    pattern: Text = Field("", description="Glob such as docker* or *.timer.")


class UnitNameArguments(Arguments):
    name: Text = Field(min_length=1)


class ReadFileArguments(Arguments):
    path: Path
    lines: int = Field(200, ge=1, le=1000)
    offset: int = Field(0, ge=0, description="Matching lines to skip, for paging.")
    grep: Text = Field("", description="Regular expression a line must match.")
    tail: bool = Field(False, description="Return the last matching lines.")


class PathArguments(Arguments):
    path: Path


class ListDirArguments(Arguments):
    path: Path
    limit: int = Field(200, ge=1, le=1000)


class DiskUsageArguments(Arguments):
    path: Path = "/"
    depth: int = Field(1, ge=0, le=3)
    top: int = Field(25, ge=1, le=100)


class ProcessesArguments(Arguments):
    sort: Literal["cpu", "memory"] = "cpu"
    match: str = Field("", max_length=100, pattern=r"^[A-Za-z0-9@._:/+ -]*$",
                       description="Case-insensitive text the command line, process name or user must contain.")
    limit: int = Field(25, ge=1, le=200)


class NoArguments(Arguments):
    pass


class ConnectionsArguments(Arguments):
    limit: int = Field(50, ge=1, le=200)


class ResolveArguments(Arguments):
    name: str = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$",
                      description="Host name, such as nas.home.arpa or github.com.")


class PackagesArguments(Arguments):
    pattern: Text = Field(min_length=1, description="Glob such as openssh* or *python3*.")


# Reader name on the server, agent tool spec, and how each argument maps to the server's parameter.
READERS = {
    "journal": ToolSpec(
        "ubuntu_journal",
        "Read the Ubuntu VM's systemd journal, for the whole VM or one unit. Filter by time, priority, boot or "
        "regular expression. Use long ranges such as -3y to see how long something has been happening. A search "
        "that runs out of time returns the newest matches found with complete false and a note of how far back "
        "it searched.",
        JournalArguments),
    "journal_span": ToolSpec(
        "ubuntu_journal_span",
        "Report the first and last retained journal entries on the Ubuntu VM, for the whole VM or one unit, "
        "and how many boots are retained.", UnitArguments),
    "list_units": ToolSpec(
        "ubuntu_list_units", "List systemd units on the Ubuntu VM with load, active and sub states.",
        UnitListArguments),
    "unit_details": ToolSpec(
        "ubuntu_unit_details",
        "Show one systemd unit on the Ubuntu VM: state, result, restart count, timestamps, command, user, "
        "dependencies, and its unit file path and age.", UnitNameArguments),
    "read_file": ToolSpec(
        "ubuntu_read_file",
        "Read text lines from a file on the Ubuntu VM under /var/log, /etc, the systemd unit directories, /opt, "
        "/srv or /usr/local. Rotated .gz logs are decompressed. Page with offset, filter with grep, or tail. "
        "Home directories and secret-bearing files are refused, and secret values are redacted.",
        ReadFileArguments),
    "file_info": ToolSpec(
        "ubuntu_file_info",
        "Report whether a path exists on the Ubuntu VM and its type, size, owner, mode and timestamps. Symlinks "
        "report whether their target exists. Reads no contents.", PathArguments),
    "list_dir": ToolSpec(
        "ubuntu_list_dir",
        "List a directory on the Ubuntu VM with each entry's type, size, owner and modification time.",
        ListDirArguments),
    "disk_usage": ToolSpec(
        "ubuntu_disk_usage",
        "Find the largest directories under a path on the Ubuntu VM, on the same filesystem, with total and free "
        "space. Measured as root where installed, so every directory outside homes counts; measured_as and "
        "complete say how far to trust the totals. Names and sizes only, never contents.", DiskUsageArguments),
    "packages": ToolSpec(
        "ubuntu_packages",
        "List installed Debian packages on the Ubuntu VM matching a glob, with version, status and install or "
        "upgrade time.", PackagesArguments),
    "package_owner": ToolSpec(
        "ubuntu_package_owner",
        "Report which installed package provides a path on the Ubuntu VM. A path no package owns was installed "
        "by hand.", PathArguments),
    "processes": ToolSpec(
        "ubuntu_processes",
        "List processes on the Ubuntu VM now, by CPU measured over a one-second sample or by resident memory: pid, "
        "parent, user, state, CPU, memory, threads, start time and command line with secrets redacted. Counts "
        "processes in every state, including zombies and uninterruptible waits. A snapshot; history needs metrics.",
        ProcessesArguments),
    "resources": ToolSpec(
        "ubuntu_resources",
        "Report the Ubuntu VM's load, CPU time split over a one-second sample (including iowait and hypervisor "
        "steal), memory and swap, pressure stall averages, open files and OOM kills since boot.", NoArguments),
    "network": ToolSpec(
        "ubuntu_network",
        "Report the Ubuntu VM's interfaces with addresses and link state, routes, DNS servers per link, and "
        "listening TCP and UDP sockets.", NoArguments),
    "connections": ToolSpec(
        "ubuntu_connections",
        "Count the Ubuntu VM's TCP sockets by state and group established connections by peer and service port, "
        "inbound to the VM's listeners or outbound to other hosts.", ConnectionsArguments),
    "mounts": ToolSpec(
        "ubuntu_mounts",
        "List the Ubuntu VM's mounts with source, type and read-only flag, with space and inode use for local "
        "filesystems. Network shares are listed but never measured.", NoArguments),
    "resolve": ToolSpec(
        "ubuntu_resolve",
        "Resolve a host name through the Ubuntu VM's own resolver, as its services would, with the time taken.",
        ResolveArguments),
}


@dataclass
class UbuntuReader:
    client: UbuntuMcpClient
    reader: str
    budget: int

    @property
    def spec(self) -> ToolSpec:
        return READERS[self.reader]

    async def execute(self, arguments: Arguments) -> JsonValue:
        values = arguments.model_dump()
        try:
            result = await self.client.investigate(self.reader, values)
        except McpReadError as error:
            return {"error": str(error), "code": "mcp_read"}
        # The server redacts secret patterns. Also redact per value here, including the agent's own token.
        result = clean(result, (self.client.token,))
        # Logs keep their newest end unless read oldest first. Ranked lists such as processes keep their top.
        newest = (self.reader == "journal" and not values.get("oldest_first")) or (
            self.reader == "read_file" and values.get("tail"))
        return fit(result, self.budget, keep_end=bool(newest))
