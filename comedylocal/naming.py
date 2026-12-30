"""Understanding file names: season/episode numbers, titles, extras, subtitles."""

from __future__ import annotations

import functools
import os
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

from . import languages

VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".webm"}
SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa"}
SUBTITLE_FOLDERS = {"subs", "subtitles", "subtitrari"}

_EXTRA_FOLDERS = {
    "sample", "samples", "trailer", "trailers", "extra", "extras", "featurette", "featurettes",
    "behind the scenes", "deleted scenes", "interviews", "bonus", "scenes", "shorts", "bloopers",
}
_EXTRA_SUFFIX = re.compile(
    r"-(sample|trailer|featurette|behindthescenes|deleted|interview|scene|short|extra)\d*$", re.I
)
_EXTRA_ALONE = re.compile(r"^(sample|trailer)([ ._-]?\d+)?$", re.I)
_EXTRA_FIRST = re.compile(r"^(sample|trailer)[._-]", re.I)
# "Show.S01E01.sample" is an extract, but "S02E05 The Trailer" and "Trailer.Park.Boys.S01E01"
# may be real episodes: these are only ignored when they are also short.
_EXTRA_MAYBE = re.compile(r"[ ._-](sample|trailer)$", re.I)

_SXXEYY = re.compile(r"(?<![a-z0-9])s(\d{1,3})[ ._-]*e(\d{1,4})(?!\d)", re.I)
_NXNN = re.compile(r"(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![0-9a-z])", re.I)
_EPISODE = re.compile(r"(?<![a-z])(?:episode|episod|episodul|ep|e)[ ._-]*(\d{1,4})(?!\d)", re.I)
_SEASON_FOLDER = re.compile(r"^(?:season|sezon|sezonul|series|s)[ ._-]*(\d{1,3})(?!\d)", re.I)
_SEASON_IN_NAME = re.compile(r"(?<![a-z0-9])(?:s|seasons?[ ._-]*|sezon(?:ul|ele)?[ ._-]*)(\d{1,2})(?!\d)", re.I)
_MORE_SEASONS = re.compile(r"[ ._]*-[ ._]*(?:s|season[ ._-]*)?\d{1,2}(?!\d)", re.I)      # "S01-09"
_SPECIALS_FOLDER = re.compile(r"^specials?$", re.I)
# "S01E01E02", "S01E01-02", but not the title in "S03E07 99 Problems".
_MULTI_EPISODE = re.compile(r"^(?:(?:[ ._-]*e|-)\d{2,3}(?!\d))*", re.I)
# The first group are also ordinary words: tags only right before one from the second.
_RELEASE_TAGS = re.compile(
    r"(?:[ ._\-\[(]+(?:proper|multi|dual|internal|nf|web)(?![a-z0-9]))*"
    r"[ ._\-\[(]+(?:\d{3,4}[pi]|4k|uhd|hdtv|web[ .-]?(?:dl|rip)|blu-?ray|bd-?rip|br-?rip|"
    r"dvd(?:-?rip)?|hd-?rip|x26[45]|h[ .]?26[45]|hevc|xvid|divx|aac|ac3|dts|repack|remux|"
    r"dual[ .-]audio|amzn|10bit)(?![a-z0-9]).*$",
    re.I,
)

# Where the name of a show ends in the name of its folder: "Sample Show S01-09 WEB", "Example Show (1994)".
_AFTER_SHOW = re.compile(
    r"[ ._\-\[(]+(?:s\d{1,2}(?!\d)|(?:seasons?|sezon(?:ul|ele)?)[ ._-]*\d|\d{1,2}x\d{2}(?!\d)|"
    r"(?:the[ ._-]+)?complete[ ._-]+(?:series|seasons?|collection|box)(?![a-z])|\((?:19|20)\d\d\b).*$",
    re.I,
)
_SMALL_WORDS = {"a", "an", "and", "at", "by", "de", "din", "for", "from", "in", "of", "on", "or", "the", "to", "with"}
_ACRONYMS = {"CSI", "FBI", "II", "III", "IV", "NCIS", "NY", "SVU", "TV", "UK", "US", "USA"}

SortKey = list  # JSON friendly: [season, 0 numbered / 1 not, episode, natural name, name]


@dataclass
class EpisodeName:
    season: int | None
    episode: int | None
    title: str
    sort_key: SortKey


def natural_key(text: str) -> list[list]:
    """'Part 10' sorts after 'Part 2'. Every item is [0, number] or [1, text]."""
    parts = re.split(r"(\d+)", text.casefold())
    return [[0, int(p)] if p.isdigit() and p.isascii() else [1, p] for p in parts if p]


def show_key(name: str) -> str:
    """For comparing the names of shows: a folder may end in a space, and macOS and
    Windows write letters with diacritics in different ways."""
    return unicodedata.normalize("NFC", name).strip().casefold()


@functools.lru_cache(maxsize=4096)
def show_title(folder: str) -> str:
    """The name of a show for viewers: 'Sample Show' for the folder 'Sample Show S01-09 WEB hevc-grp'."""
    text = re.sub(r"\[[^\]]*\]", " ", folder)
    text = _RELEASE_TAGS.sub("", _AFTER_SHOW.sub("", text)).replace("_", " ")
    if " " not in text.strip():
        text = re.sub(r"(?<=\w\w)\.|\.(?=\w\w)", " ", text)            # but not in "T.E.S.T."
    text = text.strip(" -_[]{}")
    if text.count("(") != text.count(")"):                             # but not in "My Show (US)"
        text = text.strip(" -_[](){}")
    words = text.split()
    text = " ".join(words)
    if text.islower() or text.isupper() and len(words) > 1:           # one word may be "ABC" or "XYZ"
        last = len(words) - 1
        text = " ".join(
            word if word in _ACRONYMS
            else word.lower() if word.lower() in _SMALL_WORDS and 0 < index < last
            else word[0].upper() + word[1:].lower()
            for index, word in enumerate(words))
    return text or folder.strip()


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", show_key(text)))


def join_seasons(folders: Iterable[str]) -> dict[str, str]:
    """Which show every folder belongs to. 'Example.Show.S01.1080p' and 'Example.Show.S02.720p', side by
    side, are one show, also with 'Example Show'. It is known by the first of its folders, so
    another season changes neither its name nor its place."""
    groups: dict[str, list[tuple[bool, list, str]]] = {}
    for folder in set(folders):
        match = _SEASON_IN_NAME.search(folder)
        name = _words(folder[:match.start()]) if match else ""
        groups.setdefault(name or _words(folder) or folder, []).append((bool(name), natural_key(folder), folder))
    result = {}
    for group in groups.values():
        first = min(group)[2]
        seasons = any(of_season for of_season, _, _ in group)
        result.update((folder, first if seasons else folder) for _, _, folder in group)
    return result


def is_show_folder(name: str, subfolders: list[str], files: list[str]) -> bool:
    """Is this the folder of one show, rather than a folder of shows? It is if what it holds is
    mostly seasons: 'Season 1', or 'Example.Show.S01.1080p' inside 'Example Show'; or only episodes."""
    seasons = others = 0
    for folder in subfolders:
        plain = folder.strip()
        if is_extra_folder(plain) or plain.casefold() in SUBTITLE_FOLDERS:
            continue
        match = _SEASON_IN_NAME.search(plain)
        prefix = _words(plain[:match.start()]) if match else ""
        if (_SEASON_FOLDER.match(plain) or _SPECIALS_FOLDER.match(plain)
                or prefix and f"{_words(name)} ".startswith(f"{prefix} ")):
            seasons += 1
        else:
            others += 1
    episodes = any(
        os.path.splitext(f)[1].lower() in VIDEO_EXTENSIONS and (_SXXEYY.search(f) or _NXNN.search(f))
        for f in files if not f.startswith(".")
    )
    return seasons + episodes > others


def is_extra_folder(name: str) -> bool:
    return name.strip().casefold() in _EXTRA_FOLDERS


def extra_kind(stem: str) -> str | None:
    """'extra', 'maybe' (decide by duration) or None."""
    if _EXTRA_SUFFIX.search(stem) or _EXTRA_ALONE.search(stem):
        return "extra"
    if _EXTRA_FIRST.search(stem) and not (_SXXEYY.search(stem) or _NXNN.search(stem)):
        return "extra"
    return "maybe" if _EXTRA_MAYBE.search(stem) or _EXTRA_FIRST.search(stem) else None


def _clean(text: str) -> str:
    text = _RELEASE_TAGS.sub("", text)
    if " " not in text.strip():
        text = text.replace(".", " ")
    return re.sub(r"\s+", " ", text.replace("_", " ")).strip(" -–—.[](){}")


def parse_episode(relative: PurePosixPath) -> EpisodeName:
    """Parse a path relative to the media folder (first part = the show)."""
    stem = relative.stem
    folder_season = None
    for depth, folder in enumerate(relative.parts[:-1]):
        if depth and (match := _SEASON_FOLDER.match(folder.strip())):
            folder_season = int(match[1])
        elif ((match := _SEASON_IN_NAME.search(folder)) and _words(folder[:match.start()])
                and not _MORE_SEASONS.match(folder, match.end())):
            folder_season = int(match[1])                               # "Example.Show.S02.1080p"
        elif depth and _SPECIALS_FOLDER.match(folder.strip()):
            folder_season = 0

    season, episode, rest = folder_season, None, None
    if match := _SXXEYY.search(stem) or _NXNN.search(stem):
        season, episode = int(match[1]), int(match[2])
        rest = _MULTI_EPISODE.sub("", stem[match.end():], count=1)
    elif match := _EPISODE.search(stem):
        episode, rest = int(match[1]), stem[match.end():]

    title = _clean(rest) if rest is not None else _clean(stem)
    if not title:
        title = f"Episode {episode}" if episode is not None else stem
    inner = "/".join(relative.parts[1:])
    if episode is not None:
        season = 1 if season is None else season
        key = [season, 0, episode, natural_key(inner), inner]
    else:
        # Unrecognised names follow the numbered ones, in natural order.
        key = [10_000 if season is None else season, 1, 0, natural_key(inner), inner]
    return EpisodeName(season, episode, title, key)


@dataclass
class SubtitleName:
    language: str | None
    forced: bool
    hearing_impaired: bool


def match_subtitle(video_stem: str, subtitle_stem: str) -> SubtitleName | None:
    """Does 'Episode.ro.forced' belong to 'Episode'? Returns its flags, or None."""
    video, sub = video_stem.casefold(), subtitle_stem.casefold()
    if not sub.startswith(video):
        return None
    rest = sub[len(video):]
    if rest and rest[0] not in "._- [(":
        return None
    result = SubtitleName(None, False, False)
    for token in filter(None, re.split(r"[._\s\[\]()]+|(?<![a-z])-|-(?![a-z])", rest)):
        if token == "forced":
            result.forced = True
        elif token in ("sdh", "cc", "hi") and (token != "hi" or result.language):
            result.hearing_impaired = True
        elif code := languages.normalize(token):
            result.language = code
        elif token not in ("default", "full", "utf8", "utf-8") and not token.isdigit():
            return None  # e.g. "Episode 1" vs "Episode 1 Part Two.srt"
    return result
