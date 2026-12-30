"""What to tell about the channel at a glance, from what the system and the channel itself say."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

ON_AIR, READY, WAITING, OFF, PROBLEM, SETUP = "on air", "ready", "waiting", "off", "problem", "setup"


@dataclass
class Snapshot:
    """One look at everything; made in the background, shown by the window and the tray icon."""
    service: str = "stopped"                         # as in control.py
    answer: dict[str, Any] | None = None             # of /api/status
    problem: str = ""                                # why the service could not start
    folders: int = 1
    asked: float = field(default_factory=time.time)

    @property
    def mood(self) -> str:
        if self.service == "missing":
            return PROBLEM
        if self.service == "stopped":
            if not self.folders:
                return SETUP
            return PROBLEM if self.problem else OFF
        if self.service != "running" or not self.answer:
            return WAITING
        if not self.answer["now"]:
            return WAITING if self.answer["library"]["scanning"] else READY
        return ON_AIR

    @property
    def headline(self) -> str:
        if self.service == "missing":
            return "Not installed"
        if self.service == "stopping":
            return "Stopping"
        if self.service == "running" and not self.answer and self.problem:
            return "No answer"
        return {ON_AIR: "On air", READY: "Running, nothing to show", WAITING: "Starting", OFF: "Off",
                PROBLEM: "Cannot start", SETUP: "Add your folders"}[self.mood]

    @property
    def detail(self) -> str:
        if self.service == "missing":
            return "The ComedyLocal service is missing. Run the installation program again."
        if self.service == "stopping":
            return "The channel is being switched off."
        if self.mood == ON_AIR:
            count = self.viewers
            return "Nobody is watching right now" if not count else f"{count} watching right now"
        return {
            READY: "No episode was found in your folders yet.",
            WAITING: "Looking for episodes in your folders." if self.answer
            else self.problem or "This takes a few seconds.",
            OFF: "The channel is switched off.",
            PROBLEM: self.problem,
            SETUP: "Choose the folders with your shows, and the channel goes on air.",
        }[self.mood]

    @property
    def viewers(self) -> int:
        return self.answer["viewers"]["total"] if self.answer else 0

    @property
    def can_start(self) -> bool:
        return self.service == "stopped" and self.folders > 0

    @property
    def can_stop(self) -> bool:
        return self.service in ("running", "starting")


def episode_line(item: dict[str, Any] | None) -> str:
    """S01E03 – The Lost Key"""
    return " – ".join(filter(None, (item["number"], item["title"]))) if item else ""


def clock(moment: float) -> str:
    return time.strftime("%H:%M", time.localtime(moment))


def progress(item: dict[str, Any], now: float) -> float:
    """From 0 to 1."""
    return min(1.0, max(0.0, (now - item["start"]) / max(1.0, item["end"] - item["start"])))


ENCODERS = {
    "libx264": "Processor", "h264_nvenc": "NVIDIA graphics", "h264_qsv": "Intel graphics",
    "h264_amf": "AMD graphics", "h264_vaapi": "Graphics (VA-API)", "h264_v4l2m2m": "Raspberry Pi",
}


def unexpected_stop(before: Snapshot | None, now: Snapshot, asked_to_stop: bool) -> bool:
    """Worth a notification: it was running, nobody stopped it, and it is off."""
    return bool(before and before.service == "running" and now.service == "stopped" and not asked_to_stop)
