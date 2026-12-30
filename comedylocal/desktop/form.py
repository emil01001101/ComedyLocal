"""The settings that the app offers, in words. What can be changed on the web page of the channel,
while it runs, is not here: show order, timing of single shows,
prime time, corner of the logo, text of the note."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .. import languages
from ..config import Config

SWITCH, CHOICE, NUMBER, TEXT, LANGUAGES, FILE = "switch", "choice", "number", "text", "languages", "file"
WINDOWS = "windows"                      # a section that is not in config.toml


@dataclass(frozen=True)
class Field:
    section: str
    key: str
    label: str
    hint: str = ""
    kind: str = SWITCH
    choices: tuple[tuple[Any, str], ...] = ()
    low: float = 0
    high: float = 0
    step: float = 1
    unit: str = ""
    times: float = 1                     # the file has seconds where people think in minutes
    decimals: int = 0
    zero: str = ""                       # what 0 means
    files: str = ""
    needs: tuple[str, str] | None = None  # only matters while this switch is on
    only_windows: bool = False

    @property
    def name(self) -> tuple[str, str]:
        return self.section, self.key


@dataclass(frozen=True)
class Group:
    title: str
    fields: tuple[Field, ...]
    hint: str = ""


@dataclass(frozen=True)
class Page:
    name: str
    title: str
    groups: tuple[Group, ...]
    hint: str = ""


_KNOWN_LANGUAGES = tuple(sorted(languages.known().items(), key=lambda entry: entry[1]))
_NO_LANGUAGE = (("none", "None"),)
_PICTURES = "Pictures (*.png *.jpg *.jpeg *.webp)"
_VIDEOS = "Videos (*.mp4 *.mkv *.mov *.ts *.avi *.webm)"

LIBRARY = Group("New episodes", (
    Field("library", "watch_seconds", "Look for changes every", "New files are added as soon as they are "
          "completely copied.", NUMBER, high=3600, step=10, unit=" s", zero="Never"),
    Field("library", "rescan_minutes", "Check all files every", "", NUMBER, high=1440, step=10, unit=" min",
          zero="Never"),
    Field("library", "include_specials", "Show specials too", "Episodes in “Season 00” or “Specials”."),
))

PAGES = (
    Page("channel", "Channel", (
        Group("Name", (
            Field("channel", "name", "Name of the channel", "As it appears on your TV.", TEXT),
            Field("channel", "group", "Group", "Where players put the channel in their list.", TEXT),
        )),
        Group("When nobody is watching", (
            Field("channel", "mode", "The programme", "", CHOICE, (
                ("live", "Goes on, as on television"), ("pause", "Waits for the next viewer"))),
            Field("channel", "idle_timeout", "Stop preparing the picture after", "The computer rests until "
                  "somebody watches again.", NUMBER, high=60, unit=" min", times=60, zero="At once"),
        )),
        Group("Logo", (
            Field("logo", "file", "Picture", "", FILE, files=_PICTURES),
            Field("logo", "size_percent", "Width", "Of the whole picture.", NUMBER, low=1, high=50, step=0.5,
                  decimals=1, unit=" %"),
            Field("logo", "opacity", "Opacity", "", NUMBER, low=0, high=100, step=5, unit=" %", times=0.01),
        )),
        Group("Clip between programmes", (
            Field("ident", "enabled", "Play the clip of the channel"),
            Field("ident", "file", "Video", "Best at 1920x1080 and 25 pictures per second.", FILE,
                  files=_VIDEOS, needs=("ident", "enabled")),
            Field("ident", "between", "When", "", CHOICE, (
                ("episodes", "After every episode"), ("shows", "Only between two shows")),
                needs=("ident", "enabled")),
        )),
        Group("“Up next” note", (
            Field("banner", "before_end", "Before the end of the episode", "", NUMBER, high=30, unit=" min",
                  times=60, zero="Not then"),
            Field("banner", "every_minutes", "Also every", "Counted from the beginning of the episode.", NUMBER,
                  high=240, unit=" min", zero="Not then"),
            Field("banner", "seconds", "Stays on the screen for", "", NUMBER, low=3, high=60, unit=" s"),
        )),
        Group("Guide channel", (
            Field("guide", "channel", "Add a second channel with the guide",
                  "A page with what is on now and next, for televisions without a programme guide."),
        )),
    ), "Show order, the timing of single shows, prime time, the hours without programme, the corner of the logo "
       "and the text of the note are on the web page of the channel, where they change without a restart."),
    Page("picture", "Picture & sound", (
        Group("Picture", (
            Field("video", "size", "Size", "Larger files are made smaller, never the other way round.", CHOICE, (
                ("1920x1080", "Full HD, 1920 x 1080"), ("1280x720", "HD, 1280 x 720"),
                ("1024x576", "SD, 1024 x 576"))),
            Field("video", "bitrate_kbps", "Quality", "More needs a better network; 5000 is fine for Full HD.",
                  NUMBER, low=500, high=20000, step=500, unit=" kb/s"),
            Field("video", "fps", "Pictures per second", "", CHOICE, (
                (24, "24"), (25, "25"), (30, "30"), (50, "50"), (60, "60"))),
        )),
        Group("Work", (
            Field("video", "encoder", "Prepared by", "Automatic tries the graphics card first, and really tests it.",
                  CHOICE, (("auto", "Automatic"), ("nvenc", "NVIDIA graphics"), ("qsv", "Intel graphics"),
                           ("amf", "AMD graphics"), ("cpu", "Processor"))),
            Field("video", "adapt", "Lower the quality if the computer is too slow",
                  "It returns to full quality by itself."),
        )),
        Group("Sound", (
            Field("audio", "languages", "Languages", "One audio track each; the first one plays by itself.",
                  LANGUAGES, _KNOWN_LANGUAGES, low=1, high=8),
            Field("audio", "untagged_language", "Files that do not say their language are in", "", CHOICE,
                  _KNOWN_LANGUAGES),
            Field("audio", "normalize", "Same loudness in every episode"),
            Field("audio", "loudness_lufs", "Loudness", "Television uses about -23, online services -14.", NUMBER,
                  low=-40, high=-5, unit=" LUFS", needs=("audio", "normalize")),
            Field("audio", "bitrate_kbps", "Quality", "", NUMBER, low=64, high=384, step=32, unit=" kb/s"),
        )),
    )),
    Page("subtitles", "Subtitles", (
        Group("Tracks", (
            Field("subtitles", "languages", "Languages", "One subtitle track each.", LANGUAGES, _KNOWN_LANGUAGES,
                  high=8),
            Field("subtitles", "untagged_language", "Files that do not say their language are in",
                  "For example “Episode.srt”.", CHOICE, _KNOWN_LANGUAGES),
            Field("subtitles", "default", "Shown without being asked for", "Not every player listens to this.",
                  CHOICE, _NO_LANGUAGE + _KNOWN_LANGUAGES),
        )),
        Group("Look", (
            Field("subtitles", "font_size_percent", "Size", "Of the height of the picture.", NUMBER, low=2,
                  high=15, step=0.5, decimals=1, unit=" %"),
            Field("subtitles", "burn", "Draw into the picture",
                  "For players that cannot show subtitles. Everybody sees them, and nobody can hide them.",
                  CHOICE, _NO_LANGUAGE + _KNOWN_LANGUAGES),
        )),
    )),
    Page("server", "Server", (
        Group("Network", (
            Field("server", "port", "Port", "If you change it, add the channel again on every TV.", NUMBER,
                  low=1, high=65535),
            Field(WINDOWS, "firewall", "Televisions and players can connect", "Only from your own network, never "
                  "from the internet.", CHOICE, (
                      ("private", "On private networks"), ("all", "Also if Windows calls the network public"),
                      ("off", "Not at all")), only_windows=True),
        )),
        Group("This computer", (
            Field(WINDOWS, "automatic", "Start with the computer", "The channel is on air before anybody signs in."),
            Field("server", "keep_awake", "Keep the computer awake", "A sleeping computer sends nothing. The "
                  "screen may still turn off.", CHOICE, (
                      ("always", "Always"), ("viewers", "While somebody is watching"), ("never", "No")), only_windows=True),
        )),
    )),
)

FIELDS = {field.name: field for group in (LIBRARY, *(group for page in PAGES for group in page.groups))
          for field in group.fields}


def pages(windows: bool) -> tuple[Page, ...]:
    """What makes sense on this system."""
    if windows:
        return PAGES
    return tuple(replace(page, groups=tuple(
        replace(group, fields=tuple(field for field in group.fields if not field.only_windows))
        for group in page.groups)) for page in PAGES)


def read(config: Config, windows: dict[str, Any]) -> dict[tuple[str, str], Any]:
    """The value of every field, as people see it."""
    result: dict[tuple[str, str], Any] = {}
    for name, field in FIELDS.items():
        section, key = name
        if section == WINDOWS:
            value = windows[key]
        elif key == "size":
            value = f"{config.video.width}x{config.video.height}"
        else:
            value = getattr(getattr(config, section), key)
        if field.kind == NUMBER:
            value = round(value / field.times, 3)
        elif field.kind == LANGUAGES:
            value = [languages.normalize(code) or code for code in value]
        result[name] = value
    return result


def changes(values: dict[tuple[str, str], Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """For config.toml, and for the system."""
    config: dict[str, dict[str, Any]] = {}
    windows: dict[str, Any] = {}
    for (section, key), value in values.items():
        field = FIELDS.get((section, key))
        if section == WINDOWS:
            windows[key] = value
            continue
        content = config.setdefault(section, {})
        if key == "size":
            content["width"], content["height"] = map(int, value.split("x"))
            continue
        if field and field.kind == NUMBER:
            value = round(value * field.times, 4)
            if value == int(value):
                value = int(value)
        content[key] = value
    return config, windows


def field_of(problem: str) -> tuple[str, str] | None:
    """'[server] port: must be…' belongs to the field ("server", "port")."""
    section, _, rest = problem.partition("] ")
    key = rest.split(":")[0].split("/")[0]
    name = section.removeprefix("["), "size" if key in ("width", "height") else key
    return name if name in FIELDS or name == ("library", "media_dirs") else None


def in_words(problem: str) -> str:
    """The problem without the names of the file, for people who never open it."""
    name = field_of(problem)
    words = problem.partition(": ")[2]
    if name is None or not words:
        return problem
    label = FIELDS[name].label if name in FIELDS else "Folders"
    return f"{label}: {words}"
