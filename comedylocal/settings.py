"""The settings that can be changed from the web page while the channel is running.

They are kept in the database and applied on top of config.toml, which is never
written. The last change wins: together with each value, the one that config.toml
had at that time is stored, and if the file says something else later, the file counts.
"""

from __future__ import annotations

import copy
import logging
from typing import Any

from .config import Config, ConfigError, check_type, validate
from .db import Database

log = logging.getLogger(__name__)

CHANGEABLE = {
    "library": ("exclude",),
    "schedule": ("block_size", "order", "manual_order"),
    "logo": ("enabled", "corner"),
    "banner": ("enabled", "text"),
}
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
            for key in keys:
                try:
                    saved = stored[section][key]
                    value, file = saved["value"], saved["file"]
                except (KeyError, TypeError):
                    continue
                if file != self._file[section][key]:
                    log.info("[%s] %s was changed in config.toml, which replaces the web page's choice", section, key)
                    continue
                try:
                    self._apply({section: {key: value}})
                except ConfigError as exc:           # e.g. written by another version
                    log.warning("Ignoring a stored setting. %s", exc)
                    continue
                log.info("[%s] %s: using the value chosen on the web page", section, key)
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
                if value != self._file[section][key]:
                    stored.setdefault(section, {})[key] = {"value": value, "file": self._file[section][key]}
        return stored

    def _apply(self, changes: Any) -> None:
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
                value = check_type(where, getattr(target, key), value, errors)
                if isinstance(value, list) and len(value) > _MAX_NAMES:
                    errors.append(f"{where}: the list is too long")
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
        for section, key in accepted:
            setattr(getattr(self.config, section), key, getattr(getattr(trial, section), key))
