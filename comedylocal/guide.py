"""The channel list (M3U) and the programme guide (XMLTV)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Iterable

from . import __version__
from .guide_channel import GuideChannel
from .schedule import number_text
from .stream.channel import Channel
from .stream.live import Live

PAST_HOURS = 3


def _attribute(value: str) -> str:
    """M3U has no escaping, so quotes and line breaks simply cannot appear."""
    return " ".join(value.replace('"', "'").split())


def m3u(channels: Iterable[Live], base: str, hls: bool = False) -> str:
    lines = [f'#EXTM3U url-tvg="{base}/epg.xml" x-tvg-url="{base}/epg.xml"']
    for channel in channels:
        name = _attribute(channel.name)
        source = channel.channel if isinstance(channel, GuideChannel) else channel
        logo = f' tvg-logo="{base}/logo.png"' if source.logo.file() else ""
        group = _attribute(channel.config.channel.group)
        lines.append(f'#EXTINF:-1 tvg-id="{channel.id}" tvg-name="{name}"{logo} group-title="{group}",{name}')
        lines.append(f"{base}/live/{channel.id}.{'m3u8' if hls else 'ts'}")
    return "\n".join(lines) + "\n"


def _xml_text(value: str) -> str:
    """Drop control characters, which are illegal in XML."""
    return "".join(c for c in value if c in "\t\n" or c >= " " and c not in "\ufffe\uffff")


def xmltv(channels: Iterable[Channel], base: str, guides: Iterable[GuideChannel] = ()) -> bytes:
    root = ET.Element("tv", {"generator-info-name": f"ComedyLocal {__version__}"})
    channels, guides = list(channels), list(guides)

    def add(parent: ET.Element, tag: str, text: str | None = None, **attributes: str) -> ET.Element:
        element = ET.SubElement(parent, tag, attributes)
        if text is not None:
            element.text = _xml_text(text)
        return element

    def stamp(moment: float) -> str:
        return datetime.fromtimestamp(round(moment)).astimezone().strftime("%Y%m%d%H%M%S %z")

    for channel in [*channels, *guides]:
        entry = add(root, "channel", id=channel.id)
        add(entry, "display-name", channel.name)
        if (channel.channel if isinstance(channel, GuideChannel) else channel).logo.file():
            add(entry, "icon", src=f"{base}/logo.png")
    for channel in channels:
        present, delay = channel.present(), channel.delay()
        horizon = present + channel.config.schedule.hours_ahead * 3600 + 86400
        for item in channel.schedule.between(present - PAST_HOURS * 3600, horizon):
            episode = item.episode
            # While the channel is frozen ("pause" mode), times count from now.
            entry = add(root, "programme", start=stamp(item.start + delay), stop=stamp(item.end + delay),
                        channel=channel.id)
            add(entry, "title", episode.series)
            number = number_text(episode)
            add(entry, "sub-title", episode.title or number)
            if number:
                add(entry, "desc", f"{number} - {episode.title}" if episode.title else number)
            add(entry, "category", "Comedy", lang="en")
            if channel.logo.file():
                add(entry, "icon", src=f"{base}/logo.png")
            if episode.number is not None:
                season = episode.season - 1 if episode.season else ""
                add(entry, "episode-num", f"{season}.{episode.number - 1 if episode.number else 0}.",
                    system="xmltv_ns")
                add(entry, "episode-num", number, system="onscreen")
    for channel in guides:
        # Always the same thing, but without entries some apps hide a channel.
        hour = channel.clock() // 3600 - PAST_HOURS
        for start in range(int(hour), int(hour) + PAST_HOURS + 48):
            entry = add(root, "programme", start=stamp(start * 3600), stop=stamp(start * 3600 + 3600),
                        channel=channel.id)
            add(entry, "title", channel.name)
    ET.indent(root)
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE tv SYSTEM "xmltv.dtd">\n'
        + ET.tostring(root, encoding="utf-8")
    )
