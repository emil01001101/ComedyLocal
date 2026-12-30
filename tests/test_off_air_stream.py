"""What viewers get in the hours without programme: the logo, in a stream that goes on."""

import asyncio
import json
import re
import subprocess
from datetime import datetime

import pytest
from PIL import Image

from comedylocal import off_air
from comedylocal.config import VideoConfig
from comedylocal.ffmpeg import Encoder
from comedylocal.logo import BACKGROUND, Logo
from comedylocal.stream import still
from conftest import make_config
from test_channel import Player, clips, pids, running, scenario, until  # noqa: F401
from test_web import serving, shows  # noqa: F401

HOURS = {"off_air": {"hours": "00:00-06:00"}}


@pytest.fixture
def hours(monkeypatch):
    """The setting has only whole minutes; here it means these seconds instead."""
    chosen = []

    def window(slot, moment):
        begin, end = chosen
        while moment >= end:
            begin, end = begin + 86400, end + 86400
        return off_air.Window(begin, end)
    monkeypatch.setattr(off_air, "window", window)

    def choose(begin, end):
        chosen[:] = begin, end
    return choose


def probe(path, *what) -> dict:
    return json.loads(subprocess.run(["ffprobe", "-v", "error", "-of", "json", *what, str(path)],
                                     capture_output=True, check=True, text=True).stdout)


def test_the_logo_and_then_the_cut_episode_again(tools, tmp_path, clips, hours):  # noqa: F811
    seen = {}

    async def body(station, channel):
        player = Player(channel)
        await until(lambda: len(player.received) > 50_000)
        cut, process = channel.on_air, channel.process
        begin = channel.clock()
        hours(begin, begin + 16)
        station.change_settings(HOURS)
        await until(lambda: channel.on_air.off_air, 6)
        assert not running(process) and channel.process is None
        assert channel.state == "running" and channel.skip() is False
        pause = channel.on_air
        assert pause.end == pytest.approx(begin + 16, abs=0.05)
        seen["at"] = pause.start - cut.start
        ahead = []
        while channel.on_air.off_air:
            ahead.append(channel.head - channel.clock())
            await asyncio.sleep(0.1)
        assert channel.clock() < begin + 16.1 and ahead[-1] > 1      # it does not come late
        assert channel.on_air.episode.id == cut.episode.id and channel.on_air.lead == 0
        size = len(player.received)
        await until(lambda: len(player.received) > size + 200_000)
        assert not player.task.done()
        await player.leave()
        seen["data"] = bytes(player.received)
        await until(lambda: channel.state == "stopped", 5)
        assert not channel.off_air
    scenario(tools, tmp_path, clips, body, schedule={"block_size": 3})

    data = seen["data"]
    pids(data)
    file = tmp_path / "seen.ts"
    file.write_bytes(data)
    for kind, longest in (("v", 0.041), ("a:0", 0.0214), ("a:1", 0.0214)):
        packets = probe(file, "-select_streams", kind, "-show_entries", "packet=pts_time,dts_time")["packets"]
        times = sorted(float(p["pts_time"]) for p in packets)
        steps = [b - a for a, b in zip(times[:-6], times[1:-6])]            # it was left in the middle of a group
        assert min(steps) > 0.0 and max(steps) < 0.25, kind
        # Only where FFmpeg was stopped in the middle of an episode something may be missing.
        assert sum(step > longest * 1.5 for step in steps) <= 1, kind
    done = subprocess.run(
        ["ffmpeg", "-v", "error", "-xerror", "-i", str(file), "-map", "0:v", "-vf", "fps=2,scale=320:180",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    assert not done.stderr
    size = 320 * 180 * 3
    frames = [Image.frombytes("RGB", (320, 180), done.stdout[at:at + size]) for at in range(0, len(done.stdout), size)]
    logo = Logo(make_config(tmp_path)).screen(VideoConfig(width=320, height=180), "ComedyLocal")
    still_ones = [near(frame, logo) for frame in frames]
    assert 20 <= sum(still_ones) <= 36 and not still_ones[0] and not still_ones[-1]
    first = still_ones.index(True)
    assert all(still_ones[first:first + sum(still_ones)])                 # all of them in a row


def near(frame, picture) -> bool:
    pairs = zip(frame.resize((32, 18)).tobytes(), picture.resize((32, 18)).tobytes())
    return sum(abs(a - b) for a, b in pairs) / (32 * 18 * 3) < 6


def test_joining_during_them_by_hls_and_leaving(tools, tmp_path, clips, hours):  # noqa: F811
    async def body(station, channel):
        now = channel.clock()
        hours(now - 100, now + 3600)
        station.change_settings(HOURS)
        assert channel.schedule.at(channel.present()).off_air and channel.state == "stopped"
        token = channel.new_token()
        assert channel.hls_open(token) and await channel.hls_ready(token, 15)
        assert channel.off_air and channel.process is None and channel.starts == 0
        station.change_settings({"off_air": {"hours": ""}})               # and now there is a programme after all
        await until(lambda: channel.process is not None and not channel.on_air.off_air)
        await until(lambda: channel.state == "stopped", 45)
    scenario(tools, tmp_path, clips, body)


def test_what_ffmpeg_makes_ends_where_they_begin(tools, tmp_path, clips, hours):  # noqa: F811
    async def body(station, channel):
        player = Player(channel)
        await until(lambda: channel.process is not None)
        item = channel.on_air
        hours(item.start + 9, item.start + 3600)
        station.change_settings(HOURS)
        await until(lambda: channel.on_air.off_air, 12)
        assert channel.on_air.start == pytest.approx(item.start + 9, abs=0.05)
        assert channel.clock() == pytest.approx(item.start + 9, abs=channel.config.ffmpeg.buffer_seconds + 2)
        await player.leave()
    scenario(tools, tmp_path, clips, body)


def test_a_graphics_card_that_cannot_do_it(tools, tmp_path, clips, hours):  # noqa: F811
    async def body(station, channel):
        broken = Encoder("nvenc", "h264_of_no_card")
        clip, used = await channel._still(channel.config, broken, 25)
        assert clip and used.kind == "cpu"
        assert (await channel._still(channel.config, broken, 25))[0] is clip
        good, used = await channel._still(channel.config, used, 25)
        assert good and len(channel._stills) == 2
    scenario(tools, tmp_path, clips, body)


def test_the_picture(tmp_path):
    video = VideoConfig(width=1920, height=1080)
    picture = Logo(make_config(tmp_path)).screen(video, "ComedyLocal")
    assert picture.size == (1920, 1080)
    assert picture.getpixel((5, 5)) == picture.getpixel((1910, 1070)) == BACKGROUND
    left, top, right, bottom = Image.eval(picture.convert("L"), lambda v: 255 if v > 60 else 0).getbbox()
    assert abs(left + right - 1920) < 60 and abs(top + bottom - 1080) < 60 and right - left > 400

    (tmp_path / "bad.png").write_text("not a picture")
    config = make_config(tmp_path, logo={"file": str(tmp_path / "bad.png")})
    named = Logo(config).screen(video, "Our Channel")
    assert named != picture and len(named.getcolors(100_000)) > 1


def test_every_audio_track_has_silence(tools, tmp_path):
    async def go():
        config = make_config(tmp_path)
        picture = Image.new("RGB", (config.video.width, config.video.height), BACKGROUND)
        from comedylocal.ffmpeg import candidates
        clip = await still.encode(tools, config.video, candidates("cpu", config.video)[0], picture, 50, 2, 128)
        file = tmp_path / "clip.ts"
        file.write_bytes(clip)
        streams = probe(file, "-count_packets", "-show_entries", "stream=codec_name,nb_read_packets")["streams"]
        assert [s["codec_name"] for s in streams] == ["h264", "aac", "aac"]
        assert int(streams[0]["nb_read_packets"]) == 50
    asyncio.run(go())


def test_page_and_guide(tools, tmp_path, shows, hours):  # noqa: F811
    async def go():
        async with serving(tools, tmp_path, shows) as (http, station, channel):
            own = {"Origin": str(http.base_url).rstrip("/")}
            assert (await http.get("/api/settings")).json()["settings"]["off_air"] == {"hours": ""}
            wrong = await http.post("/api/settings", headers=own, json={"off_air": {"hours": "06:00-06:00"}})
            assert wrong.status_code == 422 and "[off_air] hours" in wrong.json()["detail"]
            now = channel.clock()
            hours(now - 60, now + 3600)
            assert (await http.post("/api/settings", headers=own, json=HOURS)).status_code == 200
            assert (await http.get("/api/settings")).json()["settings"]["off_air"] == {"hours": "00:00-06:00"}
            status = (await http.get("/api/status")).json()
            assert status["now"]["off_air"] and status["now"]["show"] == "No programme"
            assert not status["next"]["off_air"] and not status["ffmpeg"]["running"]
            until = f"{datetime.fromtimestamp(now + 3600):%H:%M}"
            assert (await http.post("/api/next", headers=own)).json()["message"] == f"There is no programme until {until}"
            async with http.stream("GET", "/live/comedylocal.ts") as response:
                await anext(response.aiter_bytes())
                assert (await http.get("/api/status")).json()["ffmpeg"]["running"]
            guide = (await http.get("/epg.xml")).text
            entry = re.search(r"<programme [^>]*>\s*<title[^>]*>No programme</title>.*?</programme>", guide, re.S)[0]
            assert "category" not in entry and "episode-num" not in entry and 'category lang="en">Comedy' in guide
    asyncio.run(go())
