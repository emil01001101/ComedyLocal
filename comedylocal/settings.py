"""The settings that can be changed from the web page while the channel is running.

They are kept in the database and applied on top of config.toml, which is never
written. The last change wins: together with each value, the one that config.toml
had at that time is stored, and if the file says something else later, the file counts.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from .config import PRIME_TIMES, Config, ConfigError, check_option, validate
from .db import Database

log = logging.getLogger(__name__)

CHANGEABLE = {
    "library": ("exclude",),
    "schedule": ("block_size", "order", "manual_order", "rules"),
    "prime_time": tuple(f"{name}_{key}" for key in PRIME_TIMES for name in ("hours", "shows")),
    "off_air": ("hours",),
    "logo": ("enabled", "corner"),
    "banner": ("enabled", "text"),
}
_TOGETHER = {"prime_time"}        # sections whose values only make sense together: hours, and the shows for them
_KEY = "page_settings"
_MAX_NAMES = 10_000


class Settings:
    def __init__(self, config: Config, db: Database, channel: str):
        self.config, self.db, self.channel = config, db, channel
        self._file = self.current()
        self._load()

    def current(self) -> dict[str, dict[str, Any]]:
        return {
            section: {key: copy.copy(getattr(getattr(self.config, section), key)) for key in keys}
            for section, keys in CHANGEABLE.items()
        }

    def _load(self) -> None:
        stored = self.db.get_state(self.channel, _KEY, {})
        for section, keys in CHANGEABLE.items():
            for group in ([keys] if section in _TOGETHER else [(key,) for key in keys]):
                try:
                    values = {key: stored[section][key]["value"] for key in group}
                    file = {key: stored[section][key]["file"] for key in group}
                except (KeyError, TypeError):
                    continue
                name = f"[{section}]" if section in _TOGETHER else f"[{section}] {group[0]}"
                if file != {key: self._file[section][key] for key in group}:
                    log.info("%s was changed in config.toml, which replaces the web page's choice", name)
                    continue
                try:
                    self._apply({section: values})
                except ConfigError as exc:           # e.g. written by another version
                    log.warning("Ignoring a stored setting. %s", exc)
                    continue
                log.info("%s: using the value chosen on the web page", name)
        # Choices replaced by the file are forgotten, or they would return with the file's old value.
        if stored != self._chosen():
            self.db.set_state(self.channel, _KEY, self._chosen())

    def change(self, changes: Any) -> None:
        """Check, apply and store; raises ConfigError and changes nothing if anything is wrong."""
        self._apply(changes)
        self.db.set_state(self.channel, _KEY, self._chosen())

    def _chosen(self) -> dict[str, dict]:
        """What differs from config.toml."""
        stored: dict[str, dict] = {}
        for section, values in self.current().items():
            for key, value in values.items():
                if value != self._file[section][key] or (section in _TOGETHER and values != self._file[section]):
                    stored.setdefault(section, {})[key] = {"value": value, "file": self._file[section][key]}
        return stored

    def _apply(self, changes: Any) -> None:
        trial, accepted = self._try(changes)
        for section, key in accepted:
            setattr(getattr(self.config, section), key, getattr(getattr(trial, section), key))

    def preview(self, changes: Any) -> Config:
        """The configuration as it would be; raises ConfigError if anything is wrong."""
        return self._try(changes)[0]

    def _try(self, changes: Any) -> tuple[Config, list[tuple[str, str]]]:
        if not isinstance(changes, dict):
            raise ConfigError("Expected settings grouped by section")
        errors: list[str] = []
        trial = copy.deepcopy(self.config)
        accepted: list[tuple[str, str]] = []
        for section, values in changes.items():
            if section not in CHANGEABLE or not isinstance(values, dict):
                errors.append(f"[{section}]: cannot be changed here")
                continue
            for key, value in values.items():
                where = f"[{section}] {key}"
                if key not in CHANGEABLE[section]:
                    errors.append(f"{where}: cannot be changed here")
                    continue
                target = getattr(trial, section)
                if isinstance(value, list) and len(value) > _MAX_NAMES:
                    errors.append(f"{where}: the list is too long")
                    continue
                value = check_option(where, target, key, value, errors)
                setattr(target, key, value)
                accepted.append((section, key))
        if not errors:
            # Problems that were there before (a disk not connected, say) are not this change's.
            before: list[str] = []
            validate(copy.deepcopy(self.config), before)
            validate(trial, errors)
            errors = [error for error in errors if error not in before]
        if errors:
            raise ConfigError("\n".join(errors))
        return trial, accepted
