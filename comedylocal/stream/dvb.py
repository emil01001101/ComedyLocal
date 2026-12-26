"""DVB subtitle payloads (ETSI EN 300 743): clearing the screen, version numbers."""

from __future__ import annotations

_VERSIONED = {0x10: 1, 0x11: 1, 0x12: 1, 0x13: 2, 0x14: 0}   # segment type -> byte with the version


def clear(version: int) -> bytes:
    """An empty page: removes whatever subtitle is on the screen."""
    page = bytes((0x0F, 0x10, 0, 1, 0, 2, 30, (version & 15) << 4 | 2 << 2 | 3))
    return b"\x20\x00" + page + b"\x0f\x80\x00\x01\x00\x00\xff"


def with_version(payload: bytes, version: int) -> bytes:
    """Decoders ignore a page whose version they have already seen. Subtitles of
    different episodes come from different FFmpeg runs, so they are renumbered."""
    data, at = bytearray(payload), 2
    while at + 6 <= len(data) and data[at] == 0x0F:
        where = _VERSIONED.get(data[at + 1])
        if where is not None:
            spot = at + 6 + where
            data[spot] = data[spot] & 0x0F | (version & 15) << 4
        at += 6 + int.from_bytes(data[at + 4:at + 6], "big")
    return bytes(data)
