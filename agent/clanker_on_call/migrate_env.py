"""Convert dotenv settings files into a clanker.toml settings file.

Run from agent/:

    uv run --locked python -m clanker_on_call.migrate_env \\
        ../secrets/dev/infra.env ../secrets/dev/credentials.env ../secrets/dev/clanker.env \\
        --output ../secrets/dev/clanker.toml

Secret *_FILE paths become { file = "..." } references relative to the output
file, or to --relative-to when the file will live elsewhere. For production,
capture the running container's environment (it holds file paths, not secret
values) and point --relative-to at the directory the file will sit in:

    ssh nas 'sudo docker exec <container> env' > ../secrets/prod/container.env
    uv run --locked python -m clanker_on_call.migrate_env ../secrets/prod/container.env \\
        --output ../secrets/prod/clanker.toml --relative-to /run/secrets
 Secret files are never opened. The report names settings but never
prints a value. Anything that cannot move (a literal secret, a value of the
wrong type or a name without a TOML key) stays in the env files, and the
report lists it. The output is checked with the same parser the agent uses
before it is written.
"""

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path

from clanker_on_call.settings_file import CHECK_KEYS, SECTIONS, SettingsFileError, parse

LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
BOOTSTRAP = {"CLANKER_CONFIG"}


def read_env(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines the way the launcher's dotenv files are written."""
    values = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = LINE.match(line)
        if not match:
            continue
        name, value = match.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[name] = value
    return values


def toml_value(kind: str, text: str):
    """Convert env text to a typed TOML value. Raise ValueError if it does not fit."""
    if kind == "bool":
        lowered = text.lower()
        if lowered not in ("true", "false"):
            raise ValueError
        return lowered == "true"
    if kind == "int":
        if not re.fullmatch(r"-?\d+", text):
            raise ValueError
        return int(text)
    if kind == "float":
        number = float(text)
        return int(number) if number.is_integer() else number
    if kind == "list":
        # Wildcards and sentinels such as "*" or "@none" stay as text.
        if text in ("*", "@none"):
            return text
        return [item.strip() for item in text.split(",") if item.strip()]
    return text


def render(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(render(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{key} = {render(item)}" for key, item in value.items()) + " }"
    # JSON string escapes are valid TOML basic-string escapes.
    return json.dumps(value)


def convert(env: dict[str, str], env_base: Path, output_dir: Path):
    """Return (tables, moved, kept). tables maps section name to {key: value}. Lists hold names only."""
    lookup = {name: (section, key, kind)
              for section, keys in SECTIONS.items() for key, (name, kind) in keys.items()}
    tables: dict[str, dict] = {}
    moved, kept = [], []
    for name in sorted(env):
        text = env[name]
        if not text or name in BOOTSTRAP:
            continue
        secret_file = name.endswith("_FILE") and name[:-5] in lookup
        target = name[:-5] if secret_file else name
        check = re.fullmatch(r"CLANKER_(INTERVAL|PRIORITY)_([A-Z0-9_]+)", target)
        if target in lookup:
            section, key, kind = lookup[target]
        elif check and not secret_file:
            field = check[1].lower()
            section, key, kind = f"checks.{check[2].lower().replace('_', '-')}", field, CHECK_KEYS[field][1]
        else:
            kept.append((name, "no settings file key"))
            continue
        if secret_file:
            if kind != "secret":
                kept.append((name, "file reference for a non-secret setting"))
                continue
            path = (env_base / text).resolve()
            value = {"file": os.path.relpath(path, output_dir)}
        elif kind == "secret":
            kept.append((name, "literal secret; use a file reference"))
            continue
        else:
            try:
                value = toml_value(kind, text)
            except ValueError:
                kept.append((name, f"value is not a valid {kind}"))
                continue
        tables.setdefault(section, {})[key] = value
        moved.append(name)
    return tables, moved, kept


def write_toml(tables: dict[str, dict]) -> str:
    order = list(SECTIONS) + sorted(s for s in tables if s not in SECTIONS)
    lines = ["# Generated by clanker_on_call.migrate_env. Secrets are file references only.", ""]
    for section in order:
        if section not in tables:
            continue
        lines.append(f"[{section}]")
        lines += [f"{key} = {render(value)}" for key, value in tables[section].items()]
        lines.append("")
    return "\n".join(lines)


def migrate(env_files: list[Path], output: Path, env_base: Path, force: bool,
            relative_to: Path | None = None) -> int:
    env: dict[str, str] = {}
    duplicates = []
    for path in env_files:
        for name, value in read_env(path).items():
            if name in env:
                duplicates.append(name)
            env[name] = value
    output = output.resolve()
    # Secret references resolve against the file's final directory, which may be on another machine.
    tables, moved, kept = convert(env, env_base.resolve(), relative_to or output.parent)
    text = write_toml(tables)
    try:
        parse(tomllib.loads(text), output.parent)
    except (tomllib.TOMLDecodeError, SettingsFileError) as error:
        print(f"Refusing to write: generated file failed validation ({error})", file=sys.stderr)
        return 1
    if output.exists():
        if not force:
            print(f"{output.name} exists. Rerun with --force to back it up to {output.name}.bak and replace it.",
                  file=sys.stderr)
            return 1
        output.replace(output.with_name(output.name + ".bak"))
    old_umask = os.umask(0o077)
    try:
        output.write_text(text)
    finally:
        os.umask(old_umask)
    print(f"Wrote {output.name}: {len(moved)} settings in {len(tables)} sections.")
    if duplicates:
        print("Set in more than one env file (last one used): " + ", ".join(sorted(set(duplicates))))
    if kept:
        print("Keep these in an env file:")
        for name, reason in kept:
            print(f"  {name}: {reason}")
    print("Values never printed. Env files still take precedence until you remove or rename them.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Convert dotenv settings into a clanker.toml settings file.")
    parser.add_argument("env_files", nargs="+", type=Path, help="dotenv files, later ones win")
    parser.add_argument("--output", type=Path, required=True, help="TOML file to write")
    parser.add_argument("--env-base", type=Path, default=Path.cwd(),
                        help="directory that *_FILE paths are relative to (default: current directory)")
    parser.add_argument("--force", action="store_true", help="back up and replace an existing output file")
    parser.add_argument("--relative-to", type=Path,
                        help="directory the settings file will live in, e.g. /run/secrets in the container")
    arguments = parser.parse_args()
    missing = [str(path) for path in arguments.env_files if not path.is_file()]
    if missing:
        parser.error("cannot read " + ", ".join(missing))
    sys.exit(migrate(arguments.env_files, arguments.output, arguments.env_base, arguments.force,
                     arguments.relative_to))
