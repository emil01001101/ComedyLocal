"""Loading and validation of config.toml."""

from __future__ import annotations

import math
import os
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from . import languages, naming

CORNERS = ("top-right", "top-left", "bottom-right", "bottom-left")
ENCODERS = ("auto", "nvenc", "qsv", "vaapi", "amf", "v4l2m2m", "cpu")
KEEP_AWAKE = ("always", "viewers", "never")
X264_PRESETS = (
    "auto", "ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow",
)


PRIME_TIMES = ("1", "2", "3")
MAX_HOURS_AHEAD = 24
MINUTES_A_DAY = 24 * 60
MAX_PER_DAY = 100


class ConfigError(Exception):
    """One or more invalid settings; the message is meant for the user."""


def parse_hours(text: str) -> tuple[int, int] | None:
    """"19:00-22:00" as minutes of the day; None if it is something else."""
    match = re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*[-–]\s*(\d{1,2})(?::(\d\d))?", text)
    if not match:
        return None
    hour, minute, last_hour, last_minute = (int(part or 0) for part in match.groups())
    begin, end = hour * 60 + minute, last_hour * 60 + last_minute
    if max(minute, last_minute) > 59 or begin >= MINUTES_A_DAY or end > MINUTES_A_DAY:
        return None
    end %= MINUTES_A_DAY                                  # 24:00 is midnight
    return None if begin == end else (begin, end)


def write_hours(hours: tuple[int, int]) -> str:
    return "-".join(f"{minute // 60:02}:{minute % 60:02}" for minute in hours)


@dataclass
class LibraryConfig:
    media_dirs: list[str] = field(default_factory=list)
    rescan_minutes: int = 30
    watch_seconds: float = 60
    exclude: list[str] = field(default_factory=list)
    include_specials: bool = False


@dataclass
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8383
    data_dir: str = "data"
    keep_awake: str = "always"


@dataclass
class ChannelConfig:
    id: str = "comedylocal"
    name: str = "ComedyLocal"
    group: str = "Comedy"
    mode: str = "live"
    idle_timeout: float = 180


@dataclass
class ScheduleConfig:
    block_size: int = 4
    order: str = "alphabetical"
    manual_order: list[str] = field(default_factory=list)
    hours_ahead: float = 24
    rules: list[dict] = field(default_factory=list)      # each {"show": …, "per_day": …, "hours": …}


@dataclass
class Slot:
    """One prime time: from minute ``begin`` of the day up to ``end``, perhaps across midnight."""
    key: str
    begin: int
    end: int
    shows: list[str]

    def covers(self, minute: int) -> bool:
        if self.begin < self.end:
            return self.begin <= minute < self.end
        return minute >= self.begin or minute < self.end


@dataclass
class PrimeTimeConfig:
    hours_1: str = ""
    shows_1: list[str] = field(default_factory=list)
    hours_2: str = ""
    shows_2: list[str] = field(default_factory=list)
    hours_3: str = ""
    shows_3: list[str] = field(default_factory=list)

    def slots(self) -> list[Slot]:
        """The prime times in use: those with hours."""
        return [
            Slot(key, *hours, getattr(self, f"shows_{key}"))
            for key in PRIME_TIMES if (hours := parse_hours(getattr(self, f"hours_{key}")))
        ]


@dataclass
class OffAirConfig:
    hours: str = ""

    def slot(self) -> Slot | None:
        """The hours without programme, if there are any."""
        hours = parse_hours(self.hours)
        return Slot("", *hours, []) if hours else None


@dataclass
class LogoConfig:
    enabled: bool = True
    file: str = "assets/logo.png"
    corner: str = "top-left"
    size_percent: float = 7.7
    opacity: float = 0.84
    margin: int = 60                 # from the top or the bottom
    margin_side: int = 96            # from the left or the right


@dataclass
class BannerConfig:
    enabled: bool = True
    text: str = "Up next"
    seconds: float = 10
    fade_seconds: float = 2
    before_end: float = 900
    every_minutes: float = 0


@dataclass
class IdentConfig:
    enabled: bool = True
    file: str = "assets/ident.mp4"
    between: str = "episodes"


@dataclass
class GuideConfig:
    channel: bool = True
    name: str = ""
    hours: float = 6


@dataclass
class VideoConfig:
    width: int = 1920
    height: int = 1080
    fps: int = 25
    bitrate_kbps: int = 5000
    encoder: str = "auto"
    x264_preset: str = "auto"
    adapt: bool = True


@dataclass
class AudioConfig:
    languages: list[str] = field(default_factory=lambda: ["ron", "eng"])
    bitrate_kbps: int = 160
    untagged_language: str = "eng"
    normalize: bool = True
    loudness_lufs: float = -16.0


@dataclass
class SubtitleConfig:
    languages: list[str] = field(default_factory=lambda: ["ron", "eng"])
    untagged_language: str = "ron"
    default: str = "none"
    burn: str = "none"
    font_size_percent: float = 5.0
    font: str = ""


@dataclass
class FFmpegConfig:
    ffmpeg: str = ""
    ffprobe: str = ""
    buffer_seconds: float = 8


@dataclass
class Config:
    library: LibraryConfig = field(default_factory=LibraryConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    channel: ChannelConfig = field(default_factory=ChannelConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    prime_time: PrimeTimeConfig = field(default_factory=PrimeTimeConfig)
    off_air: OffAirConfig = field(default_factory=OffAirConfig)
    logo: LogoConfig = field(default_factory=LogoConfig)
    banner: BannerConfig = field(default_factory=BannerConfig)
    ident: IdentConfig = field(default_factory=IdentConfig)
    guide: GuideConfig = field(default_factory=GuideConfig)
    video: VideoConfig = field(default_factory=VideoConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    subtitles: SubtitleConfig = field(default_factory=SubtitleConfig)
    ffmpeg: FFmpegConfig = field(default_factory=FFmpegConfig)
    base_dir: Path = field(default_factory=Path.cwd)

    def resolve(self, value: str) -> Path:
        path = Path(value).expanduser()
        return path if path.is_absolute() else self.base_dir / path

    @property
    def media_dirs(self) -> list[Path]:
        return [self.resolve(folder) for folder in self.library.media_dirs]

    @property
    def data_dir(self) -> Path:
        return self.resolve(self.server.data_dir)

    @property
    def database(self) -> Path:
        return self.data_dir / "comedylocal.db"


SECTIONS = [f.name for f in fields(Config) if f.name != "base_dir"]


def _is_text(value: str) -> bool:
    """JSON can contain halves of characters, which cannot be stored or sent."""
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def check_option(where: str, section: Any, key: str, value: Any, errors: list[str]) -> Any:
    if isinstance(section, ScheduleConfig) and key == "rules":
        return check_rules(where, value, errors)
    return check_type(where, getattr(section, key), value, errors)


def check_type(where: str, default: Any, value: Any, errors: list[str]) -> Any:
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        errors.append(f"{where}: expected true or false, got {value!r}")
    elif isinstance(default, (int, float)):
        # TOML "48" and "48.0" are both fine wherever the value makes sense.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{where}: expected a number, got {value!r}")
        elif isinstance(value, float) and not math.isfinite(value):
            errors.append(f"{where}: expected a number, got {value!r}")
        elif isinstance(default, int) and value == int(value):
            return int(value)
        else:
            return value
    elif isinstance(default, str):
        if isinstance(value, str) and _is_text(value):
            return value.strip()
        errors.append(f'{where}: expected text in quotes, got {value!r}')
    elif isinstance(default, list):
        if isinstance(value, list) and all(isinstance(v, str) and _is_text(v) for v in value):
            return [v.strip() for v in value]
        errors.append(f'{where}: expected a list of texts, e.g. ["one", "two"]')
    return default


def check_rules(where: str, value: Any, errors: list[str]) -> list[dict]:
    """The rules of single shows, complete and in one form; those that say nothing are left out."""
    if not isinstance(value, list) or not all(isinstance(rule, dict) for rule in value):
        errors.append(f'{where}: expected a list like [{{ show = "Sample Show", per_day = 1 }}]')
        return []
    rules: list[dict] = []
    seen: set[str] = set()
    for number, given in enumerate(value, 1):
        rule: dict[str, Any] = {"show": "", "per_day": 0, "hours": ""}
        name = given.get("show")
        named = isinstance(name, str) and name and _is_text(name)
        this = f'{where}, "{name}"' if named else f"{where}, number {number}"
        if unknown := set(given) - set(rule):
            errors.append(f"{this}: unknown option {min(map(repr, unknown))} (known: show, per_day, hours)")
        rule = {key: check_type(f"{this}: {key}", default, given.get(key, default), errors)
                for key, default in rule.items()}
        if not rule["show"]:
            errors.append(f"{this}: show must be the name of a folder")
        if rule["per_day"] != int(rule["per_day"]) or not 0 <= rule["per_day"] <= MAX_PER_DAY:
            errors.append(f"{this}: per_day must be a whole number up to {MAX_PER_DAY}; 0 is as usual")
        if hours := parse_hours(rule["hours"]):
            rule["hours"] = write_hours(hours)
        elif rule["hours"]:
            errors.append(f'{this}: write the hours as "19:00-22:00", got "{rule["hours"]}"')
        key = naming.show_key(rule["show"])
        if key in seen:
            errors.append(f"{this}: has two rules")
        seen.add(key)
        if rule["per_day"] or rule["hours"]:
            rules.append(rule)
    return rules


def _media_dirs(library: dict[str, Any]) -> dict[str, Any]:
    """Both ``media_dirs`` and ``media_dir``, its name when there was only one folder, may
    hold one folder or a list."""
    folders: list[Any] = []
    for name in ("media_dir", "media_dirs"):
        value = library.get(name, [])
        folders += value if isinstance(value, list) else [value]
    return {**{k: v for k, v in library.items() if k != "media_dir"},
            "media_dirs": [f for f in folders if f != ""]}


def from_dict(data: dict[str, Any], base_dir: Path) -> Config:
    """Build a validated Config; raises ConfigError listing every problem."""
    errors: list[str] = []
    config = Config(base_dir=base_dir)
    if isinstance(data.get("library"), dict):
        data = {**data, "library": _media_dirs(data["library"])}
    logo = data.get("logo")
    if isinstance(logo, dict) and "margin" in logo:      # the only one there was, for both directions
        data = {**data, "logo": {"margin_side": logo["margin"], **logo}}
    for section_name, content in data.items():
        if section_name not in SECTIONS:
            errors.append(f"[{section_name}]: unknown section (known: {', '.join(SECTIONS)})")
            continue
        if not isinstance(content, dict):
            errors.append(f"[{section_name}]: must be a section")
            continue
        section = getattr(config, section_name)
        known = {f.name for f in fields(section)}
        for key, value in content.items():
            where = f"[{section_name}] {key}"
            if key not in known:
                errors.append(f"{where}: unknown option (known: {', '.join(sorted(known))})")
                continue
            setattr(section, key, check_option(where, section, key, value, errors))
    if not errors:
        validate(config, errors)
    if errors:
        raise ConfigError("Invalid configuration:\n" + "\n".join(f"  - {e}" for e in errors))
    return config


def validate(config: Config, errors: list[str]) -> None:
    def between(where: str, value: float, low: float, high: float) -> None:
        if not low <= value <= high:
            errors.append(f"{where}: must be between {low} and {high}, got {value}")

    def integer(where: str, value: float) -> None:
        if value != int(value):
            errors.append(f"{where}: must be a whole number, got {value}")

    def one_of(where: str, value: str, allowed: tuple[str, ...]) -> None:
        if value not in allowed:
            errors.append(f'{where}: must be one of {", ".join(allowed)}; got "{value}"')

    def language(where: str, value: str) -> str:
        code = languages.normalize(value)
        if code is None:
            errors.append(f'{where}: unknown language "{value}" (use codes such as "ron", "eng")')
        return code or value

    if not config.library.media_dirs:
        errors.append("[library] media_dirs: set the folder or folders that contain your shows")
    # After the first run it is probably a disk that is not connected yet: the server waits for it.
    elif not config.database.exists():
        for folder in config.media_dirs:
            if not folder.is_dir():
                errors.append(f"[library] media_dirs: folder not found: {folder}")
    seen: list[tuple[Path, Path]] = []
    for folder in config.media_dirs:
        this = Path(os.path.normcase(os.path.abspath(folder)))
        for that, other in seen:
            if this == that:
                errors.append(f"[library] media_dirs: listed twice: {folder}")
            elif this in that.parents or that in this.parents:
                inner, outer = (folder, other) if that in this.parents else (other, folder)
                errors.append(f"[library] media_dirs: {inner} is inside {outer}; list only one of them")
        seen.append((this, folder))
    between("[library] rescan_minutes", config.library.rescan_minutes, 0, 100_000)
    if config.library.watch_seconds:
        between("[library] watch_seconds", config.library.watch_seconds, 1, 86400)
    between("[server] port", config.server.port, 1, 65535)
    integer("[server] port", config.server.port)
    one_of("[server] keep_awake", config.server.keep_awake, KEEP_AWAKE)

    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", config.channel.id):
        errors.append("[channel] id: use only letters, digits, '-' and '_'")
    if not config.channel.name:
        errors.append("[channel] name: must not be empty")
    one_of("[channel] mode", config.channel.mode, ("live", "pause"))
    between("[channel] idle_timeout", config.channel.idle_timeout, 0, 86400)

    between("[schedule] block_size", config.schedule.block_size, 1, 1000)
    integer("[schedule] block_size", config.schedule.block_size)
    one_of("[schedule] order", config.schedule.order, ("alphabetical", "manual", "random"))
    between("[schedule] hours_ahead", config.schedule.hours_ahead, 1, 24 * 14)
    # Older settings may ask for more than the guide has nowadays.
    config.schedule.hours_ahead = min(config.schedule.hours_ahead, MAX_HOURS_AHEAD)

    prime = config.prime_time
    for key in PRIME_TIMES:
        text = getattr(prime, f"hours_{key}")
        hours = parse_hours(text)
        if hours:
            setattr(prime, f"hours_{key}", write_hours(hours))
            if not getattr(prime, f"shows_{key}"):
                errors.append(f"[prime_time] shows_{key}: choose at least one show")
        elif text:
            errors.append(f'[prime_time] hours_{key}: write the hours as "19:00-22:00", got "{text}"')
    slots = prime.slots()
    for index, slot in enumerate(slots):
        for other in slots[:index]:
            if slot.covers(other.begin) or other.covers(slot.begin):
                errors.append(f"[prime_time] hours_{slot.key}: overlaps with prime time {other.key}")
    in_prime_time = {naming.show_key(name) for slot in slots for name in slot.shows}
    for rule in config.schedule.rules:
        hours = parse_hours(rule["hours"])
        if hours and naming.show_key(rule["show"]) not in in_prime_time:
            own = Slot("", *hours, [])
            if all(any(slot.covers(minute) for slot in slots) for minute in range(MINUTES_A_DAY) if own.covers(minute)):
                errors.append(f'[schedule] rules, "{rule["show"]}": all its hours are prime time, which has other shows')

    if hours := parse_hours(config.off_air.hours):
        config.off_air.hours = write_hours(hours)
    elif config.off_air.hours:
        errors.append(f'[off_air] hours: write the hours as "00:00-06:00", got "{config.off_air.hours}"')

    one_of("[logo] corner", config.logo.corner, CORNERS)
    between("[logo] size_percent", config.logo.size_percent, 1, 50)
    between("[logo] opacity", config.logo.opacity, 0, 1)
    for name in ("margin", "margin_side"):
        between(f"[logo] {name}", getattr(config.logo, name), 0, 500)
        integer(f"[logo] {name}", getattr(config.logo, name))

    if len(config.banner.text) > 40:
        errors.append("[banner] text: use at most 40 characters")
    between("[banner] seconds", config.banner.seconds, 3, 60)
    between("[banner] fade_seconds", config.banner.fade_seconds, 0, 5)
    if config.banner.every_minutes:                       # 0 = not by the clock
        between("[banner] every_minutes", config.banner.every_minutes, 1, 1440)
    if config.banner.before_end:                          # 0 = not at the end
        between("[banner] before_end", config.banner.before_end, 5, 1800)

    one_of("[ident] between", config.ident.between, ("shows", "episodes"))

    between("[guide] hours", config.guide.hours, 1, 24)

    video = config.video
    between("[video] width", video.width, 160, 1920)       # never more than Full HD
    between("[video] height", video.height, 120, 1080)
    if video.width % 2 or video.height % 2:
        errors.append("[video] width/height: must be even numbers")
    between("[video] fps", video.fps, 10, 60)
    integer("[video] fps", video.fps)
    between("[video] bitrate_kbps", video.bitrate_kbps, 100, 50_000)
    integer("[video] bitrate_kbps", video.bitrate_kbps)
    one_of("[video] encoder", video.encoder, ENCODERS)
    one_of("[video] x264_preset", video.x264_preset, X264_PRESETS)

    for name, section, low in (("audio", config.audio, 1), ("subtitles", config.subtitles, 0)):
        section.languages = [language(f"[{name}] languages", v) for v in section.languages]
        if not low <= len(section.languages) <= 8:
            errors.append(f"[{name}] languages: list between {low} and 8 languages")
        if len(set(section.languages)) != len(section.languages):
            errors.append(f"[{name}] languages: the same language is listed twice")
        section.untagged_language = language(
            f"[{name}] untagged_language", section.untagged_language
        )
    between("[audio] bitrate_kbps", config.audio.bitrate_kbps, 64, 384)
    integer("[audio] bitrate_kbps", config.audio.bitrate_kbps)
    between("[audio] loudness_lufs", config.audio.loudness_lufs, -40, -5)

    subs = config.subtitles
    for option in ("default", "burn"):
        value = getattr(subs, option).lower()
        if value not in ("none", ""):
            value = language(f"[subtitles] {option}", value)
            if option == "default" and value not in subs.languages:
                errors.append(f'[subtitles] default: "{value}" is not in [subtitles] languages')
        setattr(subs, option, value or "none")
    between("[subtitles] font_size_percent", subs.font_size_percent, 2, 15)
    if subs.font and not config.resolve(subs.font).is_file():
        errors.append(f"[subtitles] font: file not found: {config.resolve(subs.font)}")
    between("[ffmpeg] buffer_seconds", config.ffmpeg.buffer_seconds, 2, 30)


def load(path: Path, media_dirs: list[str] | None = None) -> Config:
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8-sig"))      # Notepad may add a BOM
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"{path} is not valid TOML: {exc}\n"
            "  Hint: Windows paths need single quotes, e.g. media_dirs = ['D:\\Series']"
        ) from None
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read {path}: {exc}") from None
    if media_dirs and isinstance(data.setdefault("library", {}), dict):
        data["library"].pop("media_dir", None)
        data["library"]["media_dirs"] = media_dirs
    return from_dict(data, path.resolve().parent)
