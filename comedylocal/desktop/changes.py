"""Reading and changing config.toml without losing its comments."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError

from ..config import Config, ConfigError, _media_dirs, from_dict

Changes = dict[str, dict[str, Any]]
BROKEN = "config.toml is not valid: "       # nothing in it can be used until that is corrected


def read(file: Path) -> str:
    try:
        return file.read_bytes().decode("utf-8-sig")
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read {file}: {exc}") from None


def values(text: str, base_dir: Path) -> tuple[Config, list[str]]:
    """What the file says, even if something in it is wrong, and what is wrong."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        return Config(base_dir=base_dir), [f"{BROKEN}{exc}"]
    try:
        return from_dict(data, base_dir), []
    except ConfigError as exc:
        problems = [line.removeprefix("  - ") for line in str(exc).splitlines()[1:]]
    # Take over, one by one, the values that are of the right kind.
    config = Config(base_dir=base_dir)
    for section, content in data.items():
        if not isinstance(content, dict):
            continue
        if section == "library":
            content = _media_dirs(content)
        for key, value in content.items():
            target = getattr(config, section, None) if section != "base_dir" else None
            known = getattr(target, key, None)
            same = isinstance(value, bool) == isinstance(known, bool) and (
                isinstance(value, type(known)) or isinstance(value, (int, float)) and isinstance(known, (int, float)))
            if known is not None and not callable(known) and same:
                setattr(target, key, value)
    return config, problems


def _item(value: Any) -> Any:
    def text(string: str) -> Any:
        # Single quotes keep the backslashes of Windows paths as they are.
        literal = "\\" in string and "'" not in string and string.isprintable()
        return tomlkit.string(string, literal=literal)

    if isinstance(value, str):
        return text(value)
    if isinstance(value, list):
        array = tomlkit.array()
        for entry in value:
            array.append(text(entry) if isinstance(entry, str) else entry)
        return array.multiline(any("\\" in str(entry) or "/" in str(entry) for entry in value))
    if isinstance(value, float) and value == int(value):
        return int(value)
    return value


def edit(text: str, changes: Changes) -> str:
    """The text of config.toml with these values, and everything else as it was."""
    try:
        document = tomlkit.parse(text)
    except TOMLKitError as exc:
        raise ConfigError(f"{BROKEN}{exc}") from None
    for section, content in changes.items():
        if section not in document:
            document[section] = tomlkit.table()
        table = document[section]
        for key, value in content.items():
            if (section, key) == ("library", "media_dirs"):
                table.pop("media_dir", None)               # its older name
            table[key] = _item(value)
    return tomlkit.dumps(document)


def merge(before: list[str], mine: list[str], there: list[str]) -> list[str]:
    """My changes to a list that somebody else changed meanwhile."""
    if there == before:
        return mine
    kept = [entry for entry in there if entry in mine or entry not in before]
    return kept + [entry for entry in mine if entry not in before and entry not in kept]


def check(text: str, base_dir: Path) -> list[str]:
    """Everything that is wrong, in words that begin with "[section] key"."""
    return values(text, base_dir)[1]


def write(file: Path, text: str) -> None:
    """All or nothing, even if the computer is switched off right now. One older copy is kept."""
    new = file.with_name(file.name + ".new")
    with open(new, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    if file.exists():
        file.with_name(file.name + ".bak").write_bytes(file.read_bytes())
    os.replace(new, file)
