"""Write configuration without destroying the comments already in the files.

Round-tripping YAML through PyYAML silently deletes every comment, and those
comments are how the next person understands the file. So new entries are
appended as text and the result is parsed to prove it is still valid.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import re

import yaml


class ConfigWriteError(RuntimeError):
    pass


def _indent(text: str, spaces: int = 2) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in text.splitlines())


def append_under_key(path: Path, top_key: str, entry_name: str, body: dict[str, Any]) -> None:
    """Add ``entry_name: body`` under ``top_key``, keeping the rest of the file.

    Parses the result and restores the original if anything went wrong, so a bad
    write can never leave the workspace unusable.
    """
    original = path.read_text(encoding="utf-8") if path.is_file() else ""
    parsed = yaml.safe_load(original) or {} if original.strip() else {}

    if isinstance(parsed, dict) and entry_name in (parsed.get(top_key) or {}):
        raise ConfigWriteError(
            f"{path} already has an entry called {entry_name!r}. "
            f"Remove it first, or choose a different name."
        )

    block = yaml.safe_dump({entry_name: body}, sort_keys=False, allow_unicode=True, width=100)
    addition = "\n" + _indent(block).rstrip() + "\n"

    updated = original if original.endswith("\n") or not original else original + "\n"
    if top_key not in parsed:
        updated += f"\n{top_key}:\n"
    else:
        # A key written as an explicit empty mapping - "environments: {}" - cannot
        # have indented entries appended under it; the result is not valid YAML.
        # A fresh install ships exactly that, so without this every first
        # environment anyone tried to add was refused.
        updated = re.sub(
            rf"^{re.escape(top_key)}:[ \t]*(\{{[ \t]*\}}|\[[ \t]*\])[ \t]*$",
            f"{top_key}:",
            updated,
            count=1,
            flags=re.MULTILINE,
        )
    updated += addition

    try:
        check = yaml.safe_load(updated) or {}
        if entry_name not in (check.get(top_key) or {}):
            raise ConfigWriteError("the new entry did not land under the right key")
    except Exception as exc:
        raise ConfigWriteError(
            f"writing to {path} would have produced invalid YAML ({exc}); nothing was changed"
        ) from exc

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(updated, encoding="utf-8")


# Anything that is not a dotenv file is refused outright. A caller that mixes up
# two path variables must not be able to write a password into a config file
# that gets committed — this is checked structurally rather than trusted.
_SECRET_SAFE_SUFFIXES = {"", ".env", ".secrets"}


def append_secrets(path: Path, values: dict[str, str]) -> list[str]:
    """Append secret values to a .env file. Returns the variable names written —
    never the values, so a caller cannot log them by accident."""
    name = path.name
    if not (name.startswith(".env") or path.suffix in _SECRET_SAFE_SUFFIXES):
        raise ConfigWriteError(
            f"refusing to write secrets to {path} — secrets may only go to a "
            f".env file. This is a bug in the caller."
        )
    if path.suffix in {".yaml", ".yml", ".json", ".toml", ".ini", ".md"}:
        raise ConfigWriteError(
            f"refusing to write secrets to {path} — that is a configuration file, "
            f"and configuration files get committed."
        )
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = []
    for key, value in values.items():
        if f"{key}=" in existing:
            raise ConfigWriteError(
                f"{path} already defines {key}. Remove that line first if you want "
                f"to change it."
            )
        lines.append(f"{key}={value}")

    body = existing if existing.endswith("\n") or not existing else existing + "\n"
    body += "\n" + "\n".join(lines) + "\n"
    path.write_text(body, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return list(values)


def allow_environment(settings_path: Path, name: str) -> bool:
    """Add an environment to the policy allow-list. Returns True if changed."""
    if not settings_path.is_file():
        return False
    text = settings_path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    allowed = ((data.get("policy") or {}).get("allowed_environments")) or []
    if not allowed or name in allowed:
        return False

    import re

    updated, count = re.subn(
        r"(?m)^(\s*allowed_environments\s*:\s*)\[([^\]]*)\]",
        lambda m: f"{m.group(1)}[{m.group(2).strip().rstrip(',')}, {name}]",
        text,
        count=1,
    )
    if not count:
        return False
    settings_path.write_text(updated, encoding="utf-8")
    return True


def free_account_name(config_dir: Path, account: str, environment: str) -> str:
    """Pick an account name whose alias is not already taken.

    A fresh workspace ships the demo accounts, which already own ADMIN_USER — so
    the most natural answer anyone can give ('admin') is exactly the one that
    collides. Rather than refusing, fall back to an environment-qualified name:
    'admin' on the 'local' environment becomes LOCAL_ADMIN_USER.
    """
    import yaml

    path = config_dir / "identities.yaml"
    existing: dict[str, Any] = {}
    if path.is_file():
        existing = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("identities") or {}

    def alias_for(name: str) -> str:
        upper = name.upper().replace("-", "_")
        return upper if upper.endswith("USER") else upper + "_USER"

    if alias_for(account) not in existing:
        return account
    qualified = f"{environment}_{account}"
    if alias_for(qualified) not in existing:
        return qualified
    n = 2
    while alias_for(f"{qualified}_{n}") in existing:
        n += 1
    return f"{qualified}_{n}"


# --- changing an entry that is already there ----------------------------------
# append_under_key only ever adds. Linking a second application to accounts
# that exist means changing those accounts: one more name in their
# environments list. Done on the text, line by line, for the same reason as
# above - a round trip through PyYAML would delete every comment - and checked
# by parsing afterwards, with the original restored on any doubt.


def _entry_block(lines: list[str], top_key: str, entry: str) -> tuple[int, int, int]:
    """(line of 'entry:', end of its block, indent of its children)."""
    top = next(
        (i for i, line in enumerate(lines) if re.match(rf"^{re.escape(top_key)}\s*:", line)), None
    )
    if top is None:
        raise ConfigWriteError(f"there is no {top_key!r} section")
    start = None
    for i in range(top + 1, len(lines)):
        if re.match(rf"^\s+{re.escape(entry)}\s*:\s*(#.*)?$", lines[i]):
            start = i
            break
        if lines[i].strip() and not lines[i].startswith((" ", "\t", "#")):
            break  # left the section
    if start is None:
        raise ConfigWriteError(f"there is no entry called {entry!r} under {top_key!r}")
    own = len(lines[start]) - len(lines[start].lstrip())
    end, child = start + 1, None
    while end < len(lines):
        line = lines[end]
        if line.strip() and not line.lstrip().startswith("#"):
            indent = len(line) - len(line.lstrip())
            if indent <= own:
                break
            child = indent if child is None else min(child, indent)
        end += 1
    # Do not swallow blank lines that separate this entry from the next.
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end, child if child is not None else own + 2


def _rewrite(path: Path, edit, check) -> None:
    original = path.read_text(encoding="utf-8")
    lines = original.splitlines()
    edit(lines)
    updated = "\n".join(lines) + "\n"
    try:
        parsed = yaml.safe_load(updated) or {}
        ok = check(parsed)
    except Exception as exc:
        raise ConfigWriteError(
            f"changing {path} would have produced invalid YAML ({exc}); nothing was changed"
        ) from exc
    if not ok:
        raise ConfigWriteError(f"could not change {path} safely; nothing was changed")
    path.write_text(updated, encoding="utf-8")


def add_to_entry_list(path: Path, top_key: str, entry: str, key: str, value: str) -> bool:
    """Add ``value`` to the list ``key`` of one entry. False if already there."""
    data = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(top_key) or {}
    current = (data.get(entry) or {}).get(key)
    if isinstance(current, list) and value in current:
        return False

    def edit(lines: list[str]) -> None:
        start, end, child = _entry_block(lines, top_key, entry)
        for i in range(start + 1, end):
            flow = re.match(rf"^(\s+{re.escape(key)}\s*:\s*)\[(.*)\](\s*(#.*)?)$", lines[i])
            if flow:
                items = flow.group(2).strip().rstrip(",")
                joined = f"{items}, {value}" if items else value
                lines[i] = f"{flow.group(1)}[{joined}]{flow.group(3)}"
                return
            block = re.match(rf"^(\s+){re.escape(key)}\s*:\s*(#.*)?$", lines[i])
            if block:
                j, dash = i + 1, None
                while j < end and (not lines[j].strip() or lines[j].lstrip().startswith("- ")):
                    if lines[j].strip():
                        dash = lines[j][: len(lines[j]) - len(lines[j].lstrip())]
                    j += 1
                lines.insert(j, f"{dash or ' ' * (child + 2)}- {value}")
                return
        lines.insert(end, f"{' ' * child}{key}: [{value}]")

    _rewrite(
        path, edit,
        lambda parsed: value in ((parsed.get(top_key) or {}).get(entry) or {}).get(key, []),
    )
    return True


def set_entry_value(path: Path, top_key: str, entry: str, key: str, value: str) -> None:
    """Set a plain value - a group name - on one entry, adding the line if needed."""
    rendered = yaml.safe_dump(value, default_style=None).strip().removesuffix("...").strip()

    def edit(lines: list[str]) -> None:
        start, end, child = _entry_block(lines, top_key, entry)
        for i in range(start + 1, end):
            line = lines[i]
            if len(line) - len(line.lstrip()) == child and re.match(
                rf"^\s+{re.escape(key)}\s*:", line
            ):
                lines[i] = f"{' ' * child}{key}: {rendered}"
                return
        lines.insert(start + 1, f"{' ' * child}{key}: {rendered}")

    _rewrite(
        path, edit,
        lambda parsed: ((parsed.get(top_key) or {}).get(entry) or {}).get(key) == value,
    )
