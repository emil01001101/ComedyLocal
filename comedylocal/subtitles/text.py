"""Reading SRT/ASS subtitles in any of the usual (Romanian) encodings."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str


def decode(data: bytes) -> str:
    """UTF-8 or UTF-16, otherwise cp1250 or iso-8859-2."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    try:
        text = data.decode("utf-8-sig")
        # UTF-16 without a BOM: every other byte of the digits and simple letters is zero.
        for zeros, encoding in ((data[1::2], "utf-16-le"), (data[::2], "utf-16-be")):
            if zeros.count(0) > len(data) // 4:
                return data.decode(encoding, "replace")
        return text
    except UnicodeDecodeError:
        # Letters of the other encodings hardly ever form valid UTF-8, so this is a damaged file.
        text = data.decode("utf-8-sig", "replace")
        damaged = text.count("\ufffd")
        if sum(char > "\x7f" for char in text) > 2 * damaged:
            return text.replace("\ufffd", "")
    # Romanian letters have the same codes in both. What differs: 0x80-0x9F holds
    # typographic quotes in cp1250 and only invisible control codes in iso-8859-2.
    if any(0x80 <= byte <= 0x9F for byte in data):
        return data.decode("cp1250", "replace")
    return data.decode("iso-8859-2", "replace")


_CEDILLA = str.maketrans("şţŞŢ", "șțȘȚ")
_CP1252_MISTAKES = str.maketrans("ºþãªÞÃ", "șțăȘȚĂ")


def fix_romanian(text: str) -> str:
    """Repair text decoded as Western European by mistake; use comma-below letters."""
    if re.search("[ºþªÞ]", text) and not re.search("[șțşţ]", text):
        text = text.translate(_CP1252_MISTAKES)
    return text.translate(_CEDILLA)


_SRT_TIME = re.compile(
    r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
)


def _seconds(hours: str, minutes: str, seconds: str, fraction: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction) / 10 ** len(fraction)


def _plain(text: str) -> str:
    text = re.sub(r"\{\\[^}]*\}", "", text)
    text = re.sub(r"</?(?:i|b|u|s|c|font|ruby|rt|v)\b[^>]*>", "", text, flags=re.I)
    text = html.unescape(text).replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _parse_srt(text: str) -> list[Cue]:
    lines = text.split("\n")
    marks = [(i, m) for i, line in enumerate(lines) if (m := _SRT_TIME.search(line))]
    cues = []
    for position, (index, match) in enumerate(marks):
        last = position + 1 == len(marks)
        stop = len(lines) if last else marks[position + 1][0]
        body = lines[index + 1:stop]
        if not last and body and body[-1].strip().isdigit():
            body = body[:-1]  # the counter of the following cue
        cues.append(Cue(
            _seconds(*match.group(1, 2, 3, 4)), _seconds(*match.group(5, 6, 7, 8)),
            _plain("\n".join(body)),
        ))
    return cues


def _parse_ass(text: str) -> list[Cue]:
    cues, columns, in_events = [], [], False
    for line in text.split("\n"):
        line = line.strip()
        if line.startswith("["):
            in_events = line.casefold() == "[events]"
        elif in_events and line.casefold().startswith("format:"):
            columns = [c.strip().casefold() for c in line.split(":", 1)[1].split(",")]
        elif in_events and line.casefold().startswith("dialogue:") and "text" in columns:
            values = line.split(":", 1)[1].split(",", len(columns) - 1)
            if len(values) < len(columns):
                continue
            row = dict(zip(columns, values))
            if re.search(r"\\p[1-9]", row["text"]):
                continue  # vector drawing, not text
            times = [re.fullmatch(r"\s*(\d+):(\d+):(\d+)[.:](\d+)\s*", row.get(k, "")) for k in ("start", "end")]
            if not all(times):
                continue
            body = row["text"].replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
            cues.append(Cue(_seconds(*times[0].groups()), _seconds(*times[1].groups()), _plain(body)))
    return cues


def parse(data: bytes, language: str | None = None) -> list[Cue]:
    """Sorted, non-overlapping cues. Simultaneous lines are stacked into one cue."""
    text = decode(data).replace("\r\n", "\n").replace("\r", "\n")
    if language == "ron":
        text = fix_romanian(text)
    cues = _parse_ass(text) if re.search(r"^\[(script info|events)\]", text, re.I | re.M) else _parse_srt(text)
    return flatten(cues)


def flatten(cues: list[Cue]) -> list[Cue]:
    """DVB and PGS show one picture at a time, so overlapping cues must be merged."""
    cues = sorted((c for c in cues if c.text and c.end - c.start >= 0.05), key=lambda c: (c.start, c.end))
    edges = sorted({t for c in cues for t in (c.start, c.end)})
    result: list[Cue] = []
    active: list[Cue] = []
    pending = iter(cues)
    upcoming = next(pending, None)
    for start, end in zip(edges, edges[1:]):
        active = [c for c in active if c.end > start]
        while upcoming is not None and upcoming.start <= start:
            active.append(upcoming)
            upcoming = next(pending, None)
        if not active:
            continue
        text = "\n".join(dict.fromkeys(c.text for c in active))
        if result and result[-1].text == text and abs(result[-1].end - start) < 1e-6:
            result[-1] = Cue(result[-1].start, end, text)
        elif end - start < 0.08 and result and abs(result[-1].end - start) < 1e-6:
            result[-1] = Cue(result[-1].start, end, result[-1].text)  # a blink: not worth an image
        else:
            result.append(Cue(start, end, text))
    return result
