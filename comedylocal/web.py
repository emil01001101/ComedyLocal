"""The HTTP side: playlist, guide, streams, status and the web page.

File names never come from a URL and never appear in an answer.
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextlib import aclosing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

from . import __version__, guide, languages
from .schedule import Item
from .station import Station
from .stream.channel import Channel, Viewer

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
READ = ["GET", "HEAD"]
NO_CACHE = {"Cache-Control": "no-cache"}
LIVE_HEADERS = {"Cache-Control": "no-store", "Accept-Ranges": "none"}
M3U8 = "application/vnd.apple.mpegurl"
PAGE_HEADERS = {
    **NO_CACHE,
    "Content-Security-Policy": (
        "default-src 'self'; media-src 'self' blob: data:; worker-src 'self' blob:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_HOST = re.compile(r"(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?")
START_TIMEOUT = 25


class LiveResponse(Response):
    """An endless body that ends when the player leaves or is disconnected."""

    def __init__(self, channel: Channel):
        self.channel = channel
        self.background = None
        self.status_code = 200
        self.init_headers({**LIVE_HEADERS, "Content-Type": "video/mp2t"})

    async def __call__(self, scope, receive, send) -> None:
        address = (scope.get("client") or ("unknown",))[0]
        viewer = Viewer(address)

        async def pump() -> None:
            await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            async with aclosing(self.channel.watch(viewer)) as stream:
                async for data in stream:
                    await send({"type": "http.response.body", "body": data, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})

        async def left() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass

        async def dismissed() -> None:
            # A stuck player blocks send(), so its own loop cannot end it.
            await viewer.gone.wait()
            await asyncio.sleep(1)

        tasks = [asyncio.create_task(job()) for job in (pump, left, dismissed)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, Exception) and not isinstance(result, OSError):
                    log.error("Streaming to %s failed", address, exc_info=result)


def base_url(request: Request) -> str:
    """The address the client used to reach us, which is the one that works for it."""
    host = request.headers.get("host", "")
    if not _HOST.fullmatch(host):
        name, port = request.scope.get("server") or ("127.0.0.1", 80)
        host = f"[{name}]:{port}" if ":" in str(name) else f"{name}:{port}"
    return f"{request.url.scheme}://{host}"


def only_from_our_page(request: Request) -> None:
    """Other web sites opened in a browser on this network must not control us."""
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Requests from other sites are not accepted")
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        raise HTTPException(403, "Requests from other sites are not accepted")


def describe(channel: Channel, item: Item | None) -> dict | None:
    if item is None:
        return None
    episode, delay = item.episode, channel.delay()
    audio, subtitles = channel.config.audio, channel.config.subtitles

    def names(tracks: list[dict], untagged: str) -> list[dict]:
        codes = dict.fromkeys(t["language"] or untagged for t in tracks if not t.get("commentary"))
        return [{"code": code, "name": languages.display_name(code)} for code in codes]

    return {
        "show": episode.series, "season": episode.season, "episode": episode.number,
        "number": guide.number_text(episode), "title": episode.title,
        "start": round(item.start + delay, 3), "end": round(item.end + delay, 3),
        "audio": names(episode.media.get("audio", []), audio.untagged_language),
        "subtitles": names(
            episode.media.get("sidecars", []) + episode.media.get("subtitles", []),
            subtitles.untagged_language),
    }


def create_app(station: Station) -> FastAPI:
    app = FastAPI(title="ComedyLocal", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.station = station

    def channel_of(channel_id: str) -> Channel:
        try:
            return station.channels[channel_id]
        except KeyError:
            raise HTTPException(404, "Unknown channel") from None

    def chosen(channel: str | None) -> Channel:
        return channel_of(channel) if channel else next(iter(station.channels.values()))

    # --- for IPTV players ---

    @app.api_route("/playlist.m3u", methods=READ)
    def playlist(request: Request, format: str = "ts") -> Response:
        text = guide.m3u(station.channels.values(), base_url(request), hls=format == "hls")
        return Response(text, media_type="audio/x-mpegurl; charset=utf-8", headers=NO_CACHE)

    @app.api_route("/epg.xml", methods=READ)
    def epg(request: Request) -> Response:
        return Response(
            guide.xmltv(station.channels.values(), base_url(request)),
            media_type="application/xml; charset=utf-8", headers=NO_CACHE,
        )

    @app.api_route("/logo.png", methods=READ)
    def logo() -> Response:
        file = next(iter(station.channels.values())).logo.file()
        if file is None:
            raise HTTPException(404, "There is no logo")
        return FileResponse(file, media_type="image/png", headers=NO_CACHE)

    # --- MPEG-TS ---

    @app.head("/live/{channel_id}.ts")
    def live_headers(channel_id: str) -> Response:
        channel_of(channel_id)
        return Response(media_type="video/mp2t", headers=LIVE_HEADERS)

    @app.get("/live/{channel_id}.ts")
    async def live(channel_id: str) -> Response:
        return LiveResponse(channel_of(channel_id))

    # --- HLS ---

    @app.api_route("/live/{channel_id}.m3u8", methods=READ)
    def hls_master(channel_id: str) -> Response:
        channel = channel_of(channel_id)
        text = channel.hls.master(
            channel.name, channel_id, channel.new_token(), channel.config.subtitles.default, channel.config.video
        )
        return Response(text, media_type=M3U8, headers=LIVE_HEADERS)

    @app.head("/live/{channel_id}/{name}.m3u8")
    def hls_headers(channel_id: str, name: str) -> Response:
        channel_of(channel_id)
        return Response(media_type=M3U8, headers=LIVE_HEADERS)

    @app.get("/live/{channel_id}/{name}.m3u8")
    async def hls_playlist(request: Request, channel_id: str, name: str, s: str = "") -> Response:
        channel = channel_of(channel_id)
        kind, _, language = name.partition("-")
        extension = {"video": "ts", "audio": "aac", "subs": "vtt"}.get(kind)
        known = {"video": ("",), "audio": channel.layout.audio, "subs": channel.layout.subtitles}
        if extension is None or language not in known[kind]:
            raise HTTPException(404, "Unknown track")
        token = s if re.fullmatch(r"[\w-]{1,40}", s) else f"ip-{request.client.host if request.client else ''}"
        if not channel.hls_open(token):
            raise HTTPException(410, "This session has expired; open the channel again")
        if not await channel.hls_ready(token, START_TIMEOUT):
            raise HTTPException(503, "The channel is not ready", headers={"Retry-After": "3"})
        return Response(channel.hls.playlist(name, extension, token), media_type=M3U8, headers=LIVE_HEADERS)

    @app.api_route("/live/{channel_id}/{name}.{extension}", methods=READ)
    async def hls_segment(request: Request, channel_id: str, name: str, extension: str, s: str = "") -> Response:
        channel = channel_of(channel_id)
        match = re.fullmatch(r"(video|audio|subs)(?:-([a-z]{3}))?-(\d{1,12})", name)
        segment = channel.hls.find(int(match[3])) if match else None
        if segment is None:
            raise HTTPException(404, "This segment is no longer available")
        kind, language = match[1], match[2]
        if kind == "video" and extension == "ts" and language is None:
            body, media_type = bytes(segment.video), "video/mp2t"
        elif kind == "audio" and extension == "aac" and language in channel.layout.audio:
            body, media_type = channel.hls.audio_segment(segment, language), "audio/aac"
        elif kind == "subs" and extension == "vtt" and language in channel.layout.subtitles:
            body, media_type = channel.hls.subtitle_segment(segment, language), "text/vtt; charset=utf-8"
        else:
            raise HTTPException(404, "Unknown track")
        if request.method == "GET":
            channel.hls_segment(s)
        return Response(body, media_type=media_type, headers=LIVE_HEADERS)

    # --- status and control ---

    @app.api_route("/api/status", methods=READ)
    def status(request: Request, channel: str | None = None) -> Response:
        selected = chosen(channel)
        present = selected.present()
        now = selected.schedule.at(present)
        following = selected.schedule.upcoming(now.start if now else present, 1)
        midnight = (datetime.now() + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        until = max(midnight.timestamp() - selected.delay(), present + 4 * 3600)
        result, base = station.library.last_result, base_url(request)
        return JSONResponse({
            "channel": {
                "id": selected.id, "name": selected.name, "mode": selected.config.channel.mode,
                "frozen": selected.paused_at is not None, "logo": selected.logo.file() is not None,
                "playlist": f"{base}/playlist.m3u", "guide": f"{base}/epg.xml",
                "stream": f"{base}/live/{selected.id}.ts", "hls": f"{base}/live/{selected.id}.m3u8",
            },
            "time": selected.clock(),
            "now": describe(selected, now),
            "next": describe(selected, following[0] if following else None),
            "programme": [describe(selected, i) for i in selected.schedule.between(present, until)],
            "tracks": {
                "audio": list(selected.layout.audio), "subtitles": list(selected.layout.subtitles),
            },
            "viewers": {
                "total": selected.viewer_count, "ts": len(selected.viewers),
                "hls": selected.viewer_count - len(selected.viewers),
            },
            "ffmpeg": {
                "state": selected.state, "running": selected.process is not None,
                "starts": selected.starts, "encoder": selected.encoder.codec, "version": station.tools.version,
            },
            "library": {
                "scanning": station.library.scanning,
                "episodes": result.total if result else None, "shows": result.series if result else None,
                "broken": result.broken if result else None,
            },
        }, headers=NO_CACHE)

    @app.post("/api/rescan", status_code=202)
    async def rescan(request: Request) -> dict:
        only_from_our_page(request)
        station.rescan()
        return {"message": "The library is being scanned"}

    @app.post("/api/next", status_code=202)
    async def next_episode(request: Request, channel: str | None = None) -> dict:
        only_from_our_page(request)
        if chosen(channel).skip():
            return {"message": "Moving on to the next episode"}
        return {"message": "An episode change is already on its way"}

    # --- web page: a fixed list of files ---

    def page_file(name: str, media_type: str):
        def serve() -> Response:
            return FileResponse(STATIC / name, media_type=media_type, headers=PAGE_HEADERS)
        return serve

    for route, name, media_type in (
        ("/", "index.html", "text/html; charset=utf-8"),
        ("/static/style.css", "style.css", "text/css; charset=utf-8"),
        ("/static/app.js", "app.js", "text/javascript; charset=utf-8"),
        ("/static/hls.min.js", "hls.min.js", "text/javascript; charset=utf-8"),
    ):
        app.add_api_route(route, page_file(name, media_type), methods=READ)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> Response:
        return PlainTextResponse("Internal error; see the server log", 500)

    return app
