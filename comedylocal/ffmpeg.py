"""Finding FFmpeg, starting it safely, and choosing a video encoder."""

from __future__ import annotations

import asyncio
import ctypes
import logging
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import hardware
from .config import Config, VideoConfig

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

INSTALL_HELP = {
    "Windows": (
        "Install it with:  winget install Gyan.FFmpeg\n"
        "then open a NEW terminal, or download it from https://www.gyan.dev/ffmpeg/builds/ and\n"
        "set the full path to ffmpeg.exe and ffprobe.exe in [ffmpeg] of config.toml."
    ),
    "Linux": (
        "Install it with one of:\n"
        "  sudo apt install ffmpeg        (Debian, Ubuntu, Mint, Raspberry Pi OS)\n"
        "  sudo dnf install ffmpeg        (Fedora, with RPM Fusion)\n"
        "  sudo pacman -S ffmpeg          (Arch)\n"
        "or set its path in [ffmpeg] of config.toml."
    ),
    "Darwin": "Install it with:  brew install ffmpeg",
}


class FFmpegError(Exception):
    """FFmpeg is missing or unusable; the message is meant for the user."""


# --- child processes that never outlive us -------------------------------------------------

_job = None  # Windows job object: closing it (even by a crash) kills its processes
_libc = None

if sys.platform == "linux":
    try:
        _libc = ctypes.CDLL(None, use_errno=True)
    except OSError:  # pragma: no cover
        _libc = None


def _die_with_parent() -> None:  # pragma: no cover - runs in the forked child
    if _libc is not None:
        _libc.prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG


def popen_options() -> dict:
    """Arguments for every subprocess: no console window, no orphans."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    if _libc is not None:
        return {"preexec_fn": _die_with_parent}
    return {}


def guard(pid: int) -> None:
    """On Windows, tie a process to our job object. A no-op elsewhere."""
    if not IS_WINDOWS:
        return
    global _job  # pragma: no cover - Windows only
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    if _job is None:
        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            log.warning("Could not create a Windows job object (error %s)", ctypes.get_last_error())
            return
        _job = job
    handle = kernel32.OpenProcess(0x0101, False, pid)  # SET_QUOTA | TERMINATE
    if handle:
        if not kernel32.AssignProcessToJobObject(_job, handle):
            log.warning("Could not guard process %s (error %s)", pid, ctypes.get_last_error())
        kernel32.CloseHandle(handle)


async def spawn(args: list[str], **options) -> asyncio.subprocess.Process:
    process = await asyncio.create_subprocess_exec(*args, **popen_options(), **options)
    guard(process.pid)
    return process


async def terminate(
    process: asyncio.subprocess.Process, grace: float = 2.0,
    unread: tuple[asyncio.StreamReader | None, ...] = (),
) -> None:
    """Stop a process for sure, politely at first.

    ``unread`` are its output pipes nobody reads any more. They must be emptied:
    asyncio reports the end of a process only after its pipes have ended, and a
    pipe with a full buffer is paused for ever.
    """
    async def ended() -> None:
        await asyncio.gather(process.wait(), *(_discard(stream) for stream in unread if stream))

    waiting = asyncio.create_task(ended())
    if process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        done, _ = await asyncio.wait([waiting], timeout=grace)
        if not done:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    await waiting


async def _discard(stream: asyncio.StreamReader) -> None:
    while await stream.read(65536):
        pass


async def run(args: list[str], timeout: float, data: bytes | None = None) -> tuple[int, bytes, str]:
    """Run to completion; returns (exit code, stdout, stderr)."""
    process = await spawn(
        args,
        stdin=asyncio.subprocess.DEVNULL if data is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(data), timeout)
    except BaseException as exc:
        await asyncio.shield(terminate(process, 0.5, (process.stdout, process.stderr)))
        if isinstance(exc, asyncio.TimeoutError):
            return -1, b"", f"timed out after {timeout:.0f} s"
        raise
    return process.returncode or 0, out, err.decode("utf-8", "replace").strip()


# --- discovery -----------------------------------------------------------------------------

@dataclass
class Tools:
    ffmpeg: str
    ffprobe: str
    version: str = "unknown"
    initial_burst: bool = True  # -readrate_initial_burst, FFmpeg 6.1+
    catchup: bool = True        # -readrate_catchup, FFmpeg 8.0+
    hevc_hardware: tuple[str, ...] = ()     # pixel formats of H.265 files the hardware decodes


def _find(name: str, configured: str, config: Config) -> str:
    if configured:
        path = config.resolve(configured)
        if path.is_file():
            return str(path)
        problem = f"{name} was not found at the path set in config.toml: {path}"
    else:
        if found := shutil.which(name):
            return found
        problem = f"{name} was not found in PATH."
    system = platform.system()
    raise FFmpegError(f"{problem}\n{INSTALL_HELP.get(system, 'See https://ffmpeg.org/download.html')}")


async def discover(config: Config) -> Tools:
    tools = Tools(
        _find("ffmpeg", config.ffmpeg.ffmpeg, config),
        _find("ffprobe", config.ffmpeg.ffprobe, config),
    )
    try:
        _, out, _ = await run([tools.ffmpeg, "-hide_banner", "-h", "long"], 20)
        _, version, _ = await run([tools.ffmpeg, "-version"], 20)
        code, _, error = await run([tools.ffprobe, "-version"], 20)
    except OSError as exc:
        raise FFmpegError(f"FFmpeg cannot be started: {exc}") from None
    if code != 0 or not version:
        raise FFmpegError(f"FFmpeg does not work: {error}")
    tools.version = version.decode("utf-8", "replace").split("\n")[0].removeprefix("ffmpeg version ")
    tools.version = tools.version.split(" Copyright")[0]
    tools.initial_burst = b"readrate_initial_burst" in out
    tools.catchup = b"readrate_catchup" in out
    if not tools.initial_burst:
        log.warning(
            "FFmpeg %s is older than 6.1: channel start and episode changes will be slower",
            tools.version,
        )
    return tools


# --- encoders ------------------------------------------------------------------------------

@dataclass
class Encoder:
    kind: str
    codec: str
    filter_suffix: str = ""                      # appended to the video filter chain
    global_args: list[str] = field(default_factory=list)
    options: list[str] = field(default_factory=list)

    def args(self, video: VideoConfig) -> list[str]:
        rate = video.bitrate_kbps
        gop = video.fps * 2
        return [
            "-c:v", self.codec, *self.options,
            "-profile:v", "high",
            "-b:v", f"{rate}k", "-maxrate", f"{rate * 5 // 4}k", "-bufsize", f"{rate * 2}k",
            "-g", str(gop), "-force_key_frames", f"expr:eq(mod(n,{gop}),0)",
        ]


def candidates(kind: str, video: VideoConfig) -> list[Encoder]:
    if kind == "cpu":
        return [Encoder("cpu", "libx264", options=[
            "-preset", hardware.x264_preset() if video.x264_preset == "auto" else video.x264_preset, "-bf", "2", "-sc_threshold", "0",
            "-keyint_min", str(video.fps * 2), "-pix_fmt", "yuv420p",
        ])]
    if kind == "nvenc":
        return [Encoder("nvenc", "h264_nvenc", options=[
            "-preset", "p4", "-rc", "vbr", "-bf", "0", "-no-scenecut", "1", "-forced-idr", "1",
            "-pix_fmt", "yuv420p",
        ])]
    if kind == "qsv":
        return [Encoder("qsv", "h264_qsv", ",format=nv12", options=[
            "-preset", "veryfast", "-bf", "0", "-forced_idr", "1",
        ])]
    if kind == "amf":
        return [Encoder("amf", "h264_amf", ",format=nv12", options=[
            "-quality", "balanced", "-rc", "vbr_peak", "-bf", "0", "-forced_idr", "1",
        ])]
    if kind == "vaapi":
        # With more than one frame in flight, Mesa's AMD driver often returns an empty
        # first key frame, and players show nothing until the next one.
        return [
            Encoder("vaapi", "h264_vaapi", ",format=nv12,hwupload",
                    ["-vaapi_device", str(node)], ["-async_depth", "1", "-bf", "0"])
            for node in sorted(Path("/dev/dri").glob("renderD*"))
        ]
    if kind == "v4l2m2m":                        # Raspberry Pi 4 and similar boards
        if platform.system() != "Linux":
            return []
        return [Encoder("v4l2m2m", "h264_v4l2m2m", options=["-num_capture_buffers", "16"])]
    raise ValueError(kind)


async def _works(tools: Tools, encoder: Encoder, video: VideoConfig) -> str | None:
    """Really encode, and decode the result; returns an error text, or None if it works."""
    frames = max(5, video.fps // 2)
    # Every episode is a fresh start of the encoder, and drivers may fail only now and then.
    for _ in range(1 if encoder.kind == "cpu" else 3):
        code, out, error = await run([
            tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", *encoder.global_args,
            "-f", "lavfi", "-i", f"testsrc2=size={video.width}x{video.height}:rate={video.fps}",
            "-frames:v", str(frames), "-vf", f"format=yuv420p{encoder.filter_suffix}",
            *encoder.args(video), "-f", "h264", "pipe:1",
        ], 30)
        if code != 0 or len(out) < 1000:
            return (error.splitlines() or ["no output"])[-1]
        with tempfile.TemporaryDirectory(prefix="comedylocal-") as folder:
            sample = Path(folder) / "sample.h264"
            sample.write_bytes(out)
            code, out, error = await run([
                tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
                "-f", "h264", "-i", str(sample), "-f", "framemd5", "pipe:1",
            ], 30)
        decoded = sum(not line.startswith(b"#") for line in out.splitlines())
        if code != 0 or decoded != frames:
            return f"only {decoded} of {frames} encoded pictures can be played"
    return None


async def choose_encoder(tools: Tools, video: VideoConfig) -> Encoder:
    kinds = hardware.encoders() if video.encoder == "auto" else [video.encoder]
    for kind in kinds:
        if kind == "cpu":
            break
        for encoder in candidates(kind, video):
            error = await _works(tools, encoder, video)
            if error is None:
                log.info("Video encoder: %s", encoder.codec)
                return encoder
            level = logging.INFO if video.encoder == "auto" else logging.WARNING
            log.log(level, "Encoder %s is not usable: %s", encoder.codec, error)
    encoder = candidates("cpu", video)[0]
    if error := await _works(tools, encoder, video):
        raise FFmpegError(f"No working H.264 encoder. libx264 says: {error}")
    log.info("Video encoder: libx264 (processor)")
    return encoder


# --- decoder -------------------------------------------------------------------------------

async def check_hevc_decoder(tools: Tools, kind: str = "drm") -> tuple[str, ...]:
    """The pixel formats of H.265 that the hardware decodes exactly as the processor does.

    Both Raspberry Pis have such a decoder, but it needs the FFmpeg of Raspberry Pi OS and
    a kernel that agrees with it, so nothing is taken for granted.
    """
    base = [tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel"]
    output = {"drm": "drm_prime"}.get(kind, kind)
    good = []
    with tempfile.TemporaryDirectory(prefix="comedylocal-") as folder:
        for pixels in ("yuv420p", "yuv420p10le"):
            sample = str(Path(folder) / f"{pixels}.mkv")
            code, _, _ = await run([
                *base, "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=25", "-frames:v", "10",
                "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none",
                "-pix_fmt", pixels, sample,
            ], 60)
            if code != 0:
                continue
            # FFmpeg goes on with the processor if the hardware refuses, so ask what it used.
            code, _, details = await run([
                *base, "verbose", "-hwaccel", kind, "-hwaccel_output_format", output, "-i", sample,
                "-f", "null", "-",
            ], 30)
            if code != 0 or not re.search(rf"pix_?fmt:{output}\b", details):
                continue
            pictures = [
                await run([*base, "error", *extra, "-i", sample, "-pix_fmt", pixels, "-f", "framemd5", "pipe:1"], 30)
                for extra in ((), ("-hwaccel", kind))
            ]
            if pictures[0][:2] == pictures[1][:2] and pictures[0][0] == 0:
                good.append(pixels)
    log.info("Hardware decoder for H.265: %s", ", ".join(good) or "not usable, the processor decodes")
    return tuple(good)
