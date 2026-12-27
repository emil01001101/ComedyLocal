"""Enigma2 receivers (OpenATV on Zgemma and others): channel list, guide and their installer.

The receiver plays the MPEG-TS stream like a broadcast, so the current and the next programme come
from the stream itself. It does not keep the longer guide of a network stream; a small plugin on
the receiver asks for that here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .guide_channel import GuideChannel
from .schedule import number_text
from .stream import ts
from .stream.live import Live

STATIC = Path(__file__).parent / "static"
HD_TELEVISION = 0x19


def _line(value: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def _key(position: int) -> tuple[int, int, int]:
    """Service, network, stream. The guide is stored by these, so they differ between channels.
    The service is the real one: the receiver looks for it in the stream."""
    return ts.SERVICE, ts.NETWORK, ts.STREAM + position


def service(channel: Live, position: int, base: str) -> str:
    """The receiver's name for a channel ("service reference")."""
    number, network, stream = _key(position)
    address = f"{base}/live/{channel.id}.ts".replace(":", "%3a")
    name = _line(channel.name).replace(":", "%3a")
    return f"1:0:{HD_TELEVISION:X}:{number:X}:{stream:X}:{network:X}:0:0:0:0:{address}:{name}"


def installer(channels: Iterable[Live], base: str) -> str:
    bouquet = ["#NAME ComedyLocal"]
    for position, channel in enumerate(channels):
        bouquet += [f"#SERVICE {service(channel, position, base)}", f"#DESCRIPTION {_line(channel.name)}"]
    text = (STATIC / "enigma2_install.sh").read_text(encoding="utf-8")
    plugin = (STATIC / "enigma2_plugin.py").read_text(encoding="utf-8").rstrip("\n")
    return text.replace("@SERVER@", base).replace("@PLUGIN@", plugin).replace("@BOUQUET@", "\n".join(bouquet))


def _events(channel: Live) -> list[tuple[int, int, str, str, str]]:
    """Start, seconds, title, short text, details."""
    if isinstance(channel, GuideChannel):
        hour = int(channel.clock() // 3600)
        return [(start * 3600, 3600, channel.name, "", "") for start in range(hour, hour + 48)]
    present, delay = channel.present(), channel.delay()
    events = []
    for item in channel.schedule.between(present, float("inf")):
        episode, number = item.episode, number_text(item.episode)
        start, end = round(item.start + delay), round(item.end + delay)
        details = f"{number} - {episode.title}" if number and episode.title else ""
        events.append((start, end - start, episode.series, episode.title or number or "", details))
    return events


def programme(channels: Iterable[Live], base: str) -> dict:
    return {"channels": [
        {"service": service(channel, position, base), "key": _key(position), "events": _events(channel)}
        for position, channel in enumerate(channels)
    ]}
