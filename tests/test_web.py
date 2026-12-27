"""Playlist, guide, streams and actions over real HTTP."""

import asyncio
import logging
import re
import socket
import time
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime

import httpx
import pytest
import uvicorn

from comedylocal.__main__ import Server, first_configuration, main
from comedylocal.config import load
from comedylocal.ffmpeg import choose_encoder
from comedylocal.station import Station
from comedylocal.web import create_app
from conftest import make_clip, make_config


@pytest.fixture(scope="session")
def shows(tmp_path_factory):
    folder = tmp_path_factory.mktemp("web shows")
    for number in (1, 2, 3):
        make_clip(folder / "Țara & Râsul" / f"S01E0{number} - Ăla & 'ăsta'.mkv", 20,
                  audio=(("ron", 440), ("eng", 880)),
                  subtitles=(("eng", ((1, 19, "Hello"),)),))
    return folder


@contextmanager
def _no_signals():
    yield


@asynccontextmanager
async def serving(tools, tmp_path, shows, **sections):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    sections.setdefault("channel", {}).setdefault("idle_timeout", 1)
    config = make_config(tmp_path, logo={"enabled": True}, library={"media_dirs": [str(shows)]},
                         server={"host": "127.0.0.1", "port": port}, **sections)
    station = Station(config, tools, await choose_encoder(tools, config.video))
    station.start()
    await station.rescan()
    server = Server(uvicorn.Config(create_app(station), host="127.0.0.1", port=port, log_config=None,
                                   lifespan="off", timeout_graceful_shutdown=2), station)
    server.capture_signals = _no_signals
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
            yield client, station, next(iter(station.channels.values()))
    finally:
        server.should_exit = True
        await asyncio.wait_for(running, 10)


def test_playlist_guide_and_head_do_not_start_ffmpeg(tools, tmp_path, shows):
    async def go():
        async with serving(tools, tmp_path, shows) as (http, station, channel):
            base = str(http.base_url).rstrip("/")
            text = (await http.get("/playlist.m3u")).text
            header, info, link, *guide = text.strip().split("\n")
            assert header.startswith("#EXTM3U") and f'url-tvg="{base}/epg.xml"' in header
            attributes = dict(re.findall(r'([\w-]+)="([^"]*)"', info))
            assert attributes == {"tvg-id": "comedylocal", "tvg-name": "ComedyLocal",
                                  "tvg-logo": f"{base}/logo.png", "group-title": attributes["group-title"]}
            assert info.startswith("#EXTINF:-1 ") and info.endswith(",ComedyLocal")
            assert link == f"{base}/live/comedylocal.ts"
            assert guide[0].endswith(",ComedyLocal Guide") and guide[1] == f"{base}/live/comedylocal-guide.ts"
            # the links follow the address that was used, not a fixed one
            other = (await http.get("/playlist.m3u", headers={"Host": "tv.lan:8383"})).text
            assert "http://tv.lan:8383/live/comedylocal.ts" in other and "127.0.0.1" not in other
            evil = (await http.get("/playlist.m3u", headers={"Host": 'x"\\evil'})).text
            assert "evil" not in evil

            for path in ("/playlist.m3u", "/epg.xml", "/logo.png", "/live/comedylocal.ts",
                         "/live/comedylocal.m3u8", "/live/comedylocal/video.m3u8", "/"):
                assert (await http.head(path)).status_code == 200, path
            assert (await http.head("/live/comedylocal.ts")).headers["content-type"] == "video/mp2t"
            logo = await http.get("/logo.png")
            assert logo.content.startswith(b"\x89PNG") and logo.headers["content-type"] == "image/png"
            assert "</html>" in (await http.get("/")).text
            await http.get("/live/comedylocal.m3u8")
            assert channel.starts == 0 and channel.viewer_count == 0

            guide = await http.get("/epg.xml")
            root = ET.fromstring(guide.content)
            assert root.tag == "tv" and root.find("channel").get("id") == attributes["tvg-id"]
            assert root.find("channel/icon").get("src") == f"{base}/logo.png"
            both = {"comedylocal", "comedylocal-guide"}
            assert {c.get("id") for c in root.findall("channel")} == both
            assert {p.get("channel") for p in root.findall("programme")} == both
            programmes = root.findall("programme[@channel='comedylocal']")
            times = [(datetime.strptime(p.get("start"), "%Y%m%d%H%M%S %z").timestamp(),
                      datetime.strptime(p.get("stop"), "%Y%m%d%H%M%S %z").timestamp()) for p in programmes]
            assert all(a[1] == b[0] for a, b in zip(times, times[1:]))       # no gaps or overlaps
            assert times[-1][1] > time.time() + 47 * 3600
            current = next(p for p, (a, b) in zip(programmes, times) if a <= time.time() < b)
            assert current.find("title").text == "Țara & Râsul"
            assert "Ăla & 'ăsta'" == current.find("sub-title").text
            assert re.fullmatch(r"0\.[012]\.", current.find("episode-num[@system='xmltv_ns']").text)
            offset = datetime.now().astimezone().strftime("%z")
            assert current.get("start").endswith(offset)
    asyncio.run(go())


def test_streaming_status_and_actions(tools, tmp_path, shows, caplog):
    async def go():
        async with serving(tools, tmp_path, shows) as (http, station, channel):
            async with http.stream("GET", "/live/comedylocal.ts") as response:
                assert response.headers["content-type"] == "video/mp2t"
                stream = response.aiter_bytes()
                await anext(stream)
                status = (await http.get("/api/status")).json()
                assert status["viewers"] == {"total": 1, "ts": 1, "hls": 0}
                assert status["ffmpeg"]["running"] and status["ffmpeg"]["starts"] == 1
                assert status["now"]["show"] == "Țara & Râsul"
                assert status["next"]["start"] == pytest.approx(status["now"]["end"], abs=0.01)
                assert [t["code"] for t in status["now"]["audio"]] == ["ron", "eng"]
                assert [t["code"] for t in status["now"]["subtitles"]] == ["eng"]
                assert str(shows) not in str(status) and ".mkv" not in str(status)
                # actions only by POST and only from our own page
                assert (await http.get("/api/next")).status_code == 405
                assert (await http.post("/api/next", headers={"Origin": "http://evil.example"})).status_code == 403
                assert (await http.post("/api/rescan", headers={"Sec-Fetch-Site": "cross-site"})).status_code == 403
                own = {"Origin": str(http.base_url).rstrip("/")}
                assert (await http.post("/api/rescan", headers=own)).status_code == 202
                before = status["now"]["title"], status["now"]["start"]
                assert (await http.post("/api/next", headers=own)).status_code == 202
                await asyncio.sleep(1)
                await stream.aclose()
            async with asyncio.timeout(6):                       # the player has closed the connection
                while channel.state != "stopped":
                    await asyncio.sleep(0.1)
            assert channel.viewer_count == 0 and channel.process is None
            now = (await http.get("/api/status")).json()["now"]
            assert (now["title"], now["start"]) != before
            for path in ("/live/nope.ts", "/live/nope.m3u8", "/static/../config.toml",
                         "/static/%2e%2e/%2e%2e/config.toml", "/static/nope.js",
                         "/live/comedylocal/..%2f..%2fconfig.toml", "/live/comedylocal/subs-xyz.m3u8"):
                assert (await http.get(path)).status_code == 404, path
    asyncio.run(go())
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_hls_over_http(tools, tmp_path, shows):
    async def go():
        async with serving(tools, tmp_path, shows) as (http, station, channel):
            master = (await http.get("/live/comedylocal.m3u8")).text
            media = dict(re.findall(r'LANGUAGE="([\w-]+)".*?URI="([^"]*audio[^"]*)"', master))
            subtitles = dict(re.findall(r'LANGUAGE="([\w-]+)".*?URI="([^"]*subs[^"]*)"', master))
            assert set(media) == set(subtitles) == {"ro", "en"}
            variant = master.strip().split("\n")[-1]
            for link in (variant, media["ro"], media["en"], subtitles["ro"], subtitles["en"]):
                playlist = await http.get(f"/live/{link}")
                assert playlist.status_code == 200, playlist.text
                segments = [x for x in playlist.text.split("\n") if x and not x.startswith("#")]
                assert len(segments) >= 3
                base = httpx.URL(f"{str(http.base_url).rstrip('/')}/live/{link}")
                segment = await http.get(base.join(segments[0]))
                assert segment.status_code == 200 and segment.content
            assert channel.viewer_count == 1 and channel.starts == 1
    asyncio.run(go())


def test_stopping_the_server_ends_a_running_stream(tools, tmp_path, shows):
    async def go():
        async with serving(tools, tmp_path, shows) as (http, station, channel):
            async def watch():
                async with http.stream("GET", "/live/comedylocal.ts") as response:
                    async for data in response.aiter_bytes():
                        pass
            watching = asyncio.create_task(watch())
            while channel.process is None:
                await asyncio.sleep(0.05)
            process = channel.process
            started = time.monotonic()
            await station.close()
            assert time.monotonic() - started < 4 and process.returncode is not None
            await asyncio.wait_for(watching, 3)
            station.db = type("Closed", (), {"close": lambda self: None})()
    asyncio.run(go())


def test_first_start_creates_a_configuration(tmp_path):
    folder = tmp_path / "Seriale mele"
    folder.mkdir()
    path = tmp_path / "config.toml"
    assert first_configuration(path, None) is False
    assert "\nmedia_dirs = []\n" in path.read_text(encoding="utf-8")
    assert first_configuration(path, [str(folder)]) is True
    assert load(path).media_dirs == [folder.resolve()]
    other = tmp_path / "Alte seriale"
    other.mkdir()
    assert first_configuration(path, [str(folder), str(other)]) is True
    assert load(path).media_dirs == [folder.resolve(), other.resolve()]


def _settings(tmp_path, port=8383):
    (tmp_path / "media").mkdir()
    file = tmp_path / "config.toml"
    file.write_text(f"[library]\nmedia_dir = 'media'\n[server]\nhost = '127.0.0.1'\nport = {port}\n"
                    "[video]\nencoder = 'cpu'\n", encoding="utf-8")
    return file


def test_a_damaged_database_does_not_stop_the_channel(tools, tmp_path):
    file = _settings(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data/comedylocal.db").write_bytes(b"nonsense" * 1000)
    assert main(["--config", str(file), "--check"]) == 0
    assert (tmp_path / "data/comedylocal.db.damaged").read_bytes().startswith(b"nonsense")
    assert main(["--config", str(file), "--check"]) == 0


def test_a_database_that_cannot_be_opened_is_explained(tools, tmp_path, capsys):
    file = _settings(tmp_path)
    (tmp_path / "data/comedylocal.db").mkdir(parents=True)
    assert main(["--config", str(file), "--check"]) == 1
    assert "Cannot use the database" in capsys.readouterr().err


def test_a_disk_that_is_not_connected_yet_is_no_reason_to_stop(tools, tmp_path):
    file = _settings(tmp_path)
    assert main(["--config", str(file), "--check"]) == 0
    (tmp_path / "media").rmdir()
    assert main(["--config", str(file), "--check"]) == 0


def test_a_second_copy_does_not_touch_the_first(tools, tmp_path, capsys, monkeypatch):
    started = []
    monkeypatch.setattr(Station, "start", lambda self: started.append(self))
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert main(["--config", str(_settings(tmp_path, busy.getsockname()[1]))]) == 1
    assert not started
    assert "already running" in capsys.readouterr().err
    assert "already running" in (tmp_path / "data/comedylocal.log").read_text(encoding="utf-8")
