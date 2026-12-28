"""Which small computer this is. A Raspberry Pi gets settings that suit it."""

from __future__ import annotations

import re
from pathlib import Path

MODEL = Path("/proc/device-tree/model")

# libx264 presets that leave a Raspberry Pi time to decode and draw as well.
_PRESETS = {4: "ultrafast", 5: "superfast"}


def model() -> str:
    """Such as "Raspberry Pi 5 Model B Rev 1.0"; empty on ordinary computers."""
    try:
        return MODEL.read_bytes().rstrip(b"\0\n").decode("utf-8", "replace")
    except OSError:
        return ""


def raspberry_pi() -> int | None:
    """4 or 5 (also for the 400, the 500 and the Compute Modules), None on anything else."""
    found = re.match(r"Raspberry Pi (?:Compute Module )?([45])", model())
    return int(found[1]) if found else None


def x264_preset() -> str:
    return _PRESETS.get(raspberry_pi(), "veryfast")


def encoders() -> list[str]:
    """Hardware encoders worth trying, best first."""
    pi = raspberry_pi()
    if pi:
        return ["v4l2m2m"] if pi == 4 else []            # the Raspberry Pi 5 has none for H.264
    return ["nvenc", "qsv", "vaapi", "amf", "v4l2m2m"]
