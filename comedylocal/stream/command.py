"""The FFmpeg command line for one episode (or what is left of it)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..config import Config
from ..ffmpeg import Encoder, Tools

LOUDNORM_DELAY = 3.0       # loudnorm looks this far ahead before it lets sound out


@dataclass(frozen=True)
class Overlay:
    """A ready-made picture (logo, banner) and its place on the final frame."""
    file: Path
    x: int
    y: int
    # From, to: seconds of this stretch; before 0 = it was already there. Empty = always.
    visible: tuple[tuple[float, float], ...] = ()
    fade: float = 0                                  # seconds, at both ends of every such time


@dataclass(frozen=True)
class Burn:
    """Subtitles drawn into the picture: a prepared file, or an image track."""
    file: Path | None = None
    track: int | None = None
    size: tuple[int, int] | None = None              # of the frame the file was made for, if different


def choose_audio(media: dict, wanted: list[str], untagged: str) -> list[int | None]:
    """The source track for every audio slot of the channel (None: the file is silent).

    A slot whose language is missing gets the main track of the file, never silence.
    """
    tracks = media.get("audio", [])
    tracks = [t for t in tracks if not t["commentary"]] or tracks
    if not tracks:
        return [None] * len(wanted)
    main = next((t for t in tracks if t["default"]), tracks[0])
    result = []
    for language in wanted:
        matching = [t for t in tracks if (t["language"] or untagged) == language]
        matching.sort(key=lambda t: (t["language"] is None, not t["default"], t["position"]))
        result.append((matching or [main])[0]["position"])
    return result


def _missing_colours(source: dict) -> list[str]:
    """What players assume about a file that does not say how its colours are stored.

    FFmpeg would take every such file for standard definition: wrong colours in HD, and a
    costly conversion of a picture that could be used as it is.
    """
    if source.get("matrix") not in (None, "unknown", "reserved"):
        return []
    if not (source.get("pixels") or "").startswith("yuv"):
        return []
    hd = source["width"] >= 1280 or source["height"] > 576
    return [f"setparams=colorspace={'bt709' if hd else 'smpte170m'}"]


def video_chain(config: Config, source: dict) -> str:
    video = config.video
    w, h = video.width, video.height
    return ",".join([
        "bwdif=mode=send_frame:deint=interlaced",
        # Before scaling: pictures of a 50 or 60 fps file that are not sent cost nothing more.
        f"fps={video.fps}:start_time=0",
        *_missing_colours(source),
        # "dar" honours non-square pixels (DVDs); the result has square ones.
        f"scale=w='max(2,trunc(min({w},{h}*dar)/2+0.01)*2)':h='max(2,trunc(min({h},{w}/dar)/2+0.01)*2)'"
        ":out_color_matrix=bt709:out_range=tv",
        "setsar=1",
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
        # The same colour description on every episode keeps the video header identical.
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
        "format=yuv420p",
        "tpad=stop_mode=clone:stop_duration=5",      # the picture may end before the sound
    ])


def _faded(overlay: Overlay, fps: int) -> str:
    """The picture as a video in which it appears and disappears gradually."""
    # Converted once, then repeated: overlaying it costs next to nothing.
    steps = ["format=yuva420p", "loop=loop=-1:size=1", f"setpts=N/{fps}/TB"]
    for begin, end in overlay.visible:
        during = f"enable='between(t,{max(0, begin):.3f},{end:.3f})'"
        if begin >= 0:
            steps.append(f"fade=t=in:st={begin:.3f}:d={overlay.fade:.3f}:alpha=1:{during}")
        gone = max(0, end - overlay.fade)
        steps.append(f"fade=t=out:st={gone:.3f}:d={end - gone:.3f}:alpha=1:{during}")
    return ",".join(steps)


def hardware_decoded(tools: Tools, media: dict) -> bool:
    video = media["video"]
    return video.get("codec") == "hevc" and video.get("pixels") in tools.hevc_hardware


def build(
    config: Config, tools: Tools, encoder: Encoder, source: Path, media: dict,
    position: float, duration: float, burst: float,
    logo: Overlay | None = None, burn: Burn | None = None, banner: Overlay | None = None,
) -> list[str]:
    """``burst``: seconds to deliver at full speed before settling at normal speed."""
    video, audio = config.video, config.audio
    args = [tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning", *encoder.global_args]
    # FFmpeg can only finish what it has read, and loudnorm holds back a few seconds.
    if audio.normalize:
        burst += LOUDNORM_DELAY
    args += ["-re"]
    if tools.initial_burst:
        args += ["-readrate_initial_burst", f"{max(0.5, burst):.3f}"]
    if tools.catchup:
        # Without it FFmpeg 8 takes the burst for a delay and throttles it to 1.05x.
        args += ["-readrate_catchup", "50"]
    if hardware_decoded(tools, media):
        args += ["-hwaccel", "drm"]
    args += ["-ss", f"{position:.3f}", "-i", str(source)]
    inputs = 1

    graph = [f"[0:{media['video']['index']}]{video_chain(config, media['video'])}[picture]"]
    picture = "picture"
    if burn is not None:
        if burn.file is not None:
            size = (video.width, video.height)
            canvas = burn.size or size
            args += ["-canvas_size", f"{canvas[0]}x{canvas[1]}", "-i", str(burn.file)]
            fit = "null" if canvas == size else f"scale={video.width}:{video.height}"
            graph.append(f"[{inputs}:s:0]{fit}[words]")
            inputs += 1
        else:
            graph.append(f"[0:s:{burn.track}]scale={video.width}:{video.height}[words]")
        graph.append(f"[{picture}][words]overlay=eof_action=pass[subtitled]")
        picture = "subtitled"
    for name, overlay in (("branded", logo), ("announced", banner)):
        if overlay is None:
            continue
        shown, until, when = f"{inputs}:v", "eof_action=repeat", ""
        if overlay.visible and overlay.fade:
            args += ["-framerate", str(video.fps)]
            graph.append(f"[{shown}]{_faded(overlay, video.fps)}[{name}_picture]")
            shown, until = f"{name}_picture", "shortest=1"       # it would go on for ever
        args += ["-i", str(overlay.file)]
        if overlay.visible:
            times = "+".join(f"between(t,{max(0, begin):.3f},{end:.3f})" for begin, end in overlay.visible)
            when = f":enable='{times}'"
        graph.append(
            f"[{picture}][{shown}]overlay={overlay.x}:{overlay.y}:{until}{when}[{name}]")
        picture = name
        inputs += 1
    graph.append(f"[{picture}]format=yuv420p{encoder.filter_suffix}[v]")

    slots = choose_audio(media, audio.languages, audio.untagged_language)
    for track in dict.fromkeys(slots):
        users = [i for i, t in enumerate(slots) if t == track]
        if track is None:
            chain = "anullsrc=r=48000:cl=stereo"
        else:
            chain = f"[0:a:{track}]aresample=48000:async=1:first_pts=0"
            chain += ",aformat=sample_fmts=fltp:channel_layouts=stereo"
            if audio.normalize:
                chain += f",loudnorm=I={audio.loudness_lufs}:TP=-1.5:LRA=11,aresample=48000"
                chain += ",asetpts=N/SR/TB"      # its last piece comes with a wrong time
            chain += ",apad"
        outputs = "".join(f"[a{i}]" for i in users)
        graph.append(f"{chain},asplit={len(users)}{outputs}")

    args += ["-filter_complex", ";".join(graph), "-map", "[v]"]
    for index in range(len(slots)):
        args += ["-map", f"[a{index}]"]
    args += [
        "-map_metadata", "-1", "-map_chapters", "-1",
        *encoder.args(video),
        "-c:a", "aac", "-b:a", f"{audio.bitrate_kbps}k", "-ar", "48000", "-ac", "2",
        "-t", f"{duration:.3f}", "-shortest", "-max_muxing_queue_size", "4096",
        # One audio frame per packet: they can be dropped or kept one by one at a joint.
        "-pes_payload_size", "0", "-flush_packets", "1", "-f", "mpegts", "pipe:1",
    ]
    return args
