"""Asking Windows not to go to sleep by itself. Servers on other systems do not do that."""

from __future__ import annotations

import ctypes
import logging

from .ffmpeg import IS_WINDOWS

log = logging.getLogger(__name__)

AVAILABLE = IS_WINDOWS
_CONTINUOUS, _SYSTEM_REQUIRED = 0x80000000, 0x00000001


def stay_awake(wanted: bool) -> None:  # pragma: no cover - Windows only
    """Holds until the next call. Always call it from the same thread, to which it belongs."""
    state = _CONTINUOUS | (_SYSTEM_REQUIRED if wanted else 0)
    if not ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(state)):
        log.warning("Windows may put the computer to sleep")
