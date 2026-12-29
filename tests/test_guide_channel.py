"""The channel that shows the programme of the next hours on the screen."""

import asyncio
import json
import subprocess
import time
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

import pytest
from PIL import Image, ImageChops

from comedylocal import guide_channel
from comedylocal.config import ConfigError
from comedylocal.library import Episode
from comedylocal.schedule import Item
from conftest import make_config
from test_channel import Player, clips, open_station, scenario, until  # noqa: F401
from test_eit import tables
from test_web import serving, shows  # noqa: F401


def item(number: int, start: float, duration: float = 1500) -> Item:
    return Item(number, start, duration, Episode(number, "x", "Show", 1, number, "Țuică", [], duration, {}, "ok"))


def decoded(path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "warning", "-count_frames", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, check=True)
    assert result.stderr == ""
    return {s["codec_type"]: s for s in json.loads(result.stdout)["streams"]}


def test_it_plays_only_while_watched_and_leaves_the_channel_alone(tools, tmp_path, clips):  # noqa: F811
    async def body(station, channel):
        guide = station.guides["comedylocal-guide"]
        assert guide.state == "stopped" and not guide._clips
        player = Player(guide)
        await until(lambda: len(guide.ring.chunks) >= 4 and guide.state == "running")
        await asyncio.sleep(3)
        walls = [c.wall for c in guide.ring.chunks]
        assert abs(guide.ring.chunks[-1].wall - time.time() - guide_channel.AHEAD) < 4
        assert max(b - a for a, b in zip(walls, walls[1:])) < 2.1
        assert channel.starts == 0 and channel.state == "stopped"        # the episodes are not needed
        await player.leave()
        (tmp_path / "guide.ts").write_bytes(player.received)
        streams = decoded(tmp_path / "guide.ts")
        video, audio = streams["video"], streams["audio"]
        assert (video["width"], video["height"]) == (channel.config.video.width, channel.config.video.height)
        assert int(video["nb_read_frames"]) % 50 == 0 and int(video["nb_read_frames"]) >= 200
        assert (audio["sample_rate"], audio["channels"], audio["tags"]["language"]) == ("48000", 2, "ron")
        assert 0x4E not in tables(bytes(player.received), counted=True)
        await until(lambda: guide.state == "stopped", 5)
        assert not guide._clips and not guide.ring.chunks
    scenario(tools, tmp_path, clips, body)


def test_pages_follow_each_other_and_are_encoded_once(tools, tmp_path, clips, monkeypatch):  # noqa: F811
    async def go():
        station = await open_station(tools, tmp_path, clips, guide={"hours": 6})
        guide, encoded = station.guides["comedylocal-guide"], []
        moment = time.time() // 60 * 60 + 1
        items = [item(n, moment - 600 + n * 1500) for n in range(20)]
        monkeypatch.setattr(guide.channel.schedule, "between",
                            lambda a, b: [i for i in items if i.end > a and i.start < b])

        async def encode(picture):
            encoded.append(picture)
            return bytes((len(encoded),))
        monkeypatch.setattr(guide, "_encode", encode)
        try:
            # six hours are 15 episodes: two pages, and the third is the first again
            assert await guide._page(moment, 0) == (b"\x01", 1)
            assert await guide._page(moment + 12, 1) == (b"\x02", 2)
            assert await guide._page(moment + 24, 2) == (b"\x01", 1)
            assert await guide._page(moment + 60, 0) == (b"\x03", 1)     # the next minute
            assert ImageChops.difference(encoded[0], encoded[1]).getbbox()
        finally:
            await station.close()
    asyncio.run(go())


def test_the_page_fits_every_picture_size(tmp_path):
    long = Item(1, 0, 100, Episode(1, "x", "Ș" * 300, None, None, "Î\n" * 300, [], 100, {}, "ok"))
    for width, height in ((1920, 1080), (640, 360), (160, 120)):
        config = make_config(tmp_path, video={"width": width, "height": height})
        picture = guide_channel.draw(config, "N" * 200, None, "20:15", [long] * guide_channel.ROWS, 50, 0, 0, 3)
        assert picture.size == (width, height)
        margin = Image.new("RGB", (round(width * 0.05) - 1, height), guide_channel._BACKGROUND)
        for left in (0, width - margin.width):       # nothing where old televisions cut the picture off
            edge = picture.crop((left, 0, left + margin.width, height))
            assert not ImageChops.difference(edge, margin).getbbox()
    guide_channel.draw(config, "Empty", tmp_path / "missing.png", "20:15", [], 0, 0, 0, 1)


def test_over_http_as_ts_and_hls(tools, tmp_path, shows):  # noqa: F811
    async def go():
        async with serving(tools, tmp_path, shows) as (client, station, channel):
            root = ET.fromstring((await client.get("/epg.xml")).content)
            assert [c.get("id") for c in root.iter("channel")] == ["comedylocal", "comedylocal-guide"]
            assert len(root.findall("programme[@channel='comedylocal-guide']")) == 27      # 3 past hours and 24
            assert (await client.head("/live/comedylocal-guide.ts")).status_code == 200
            assert station.guides["comedylocal-guide"].state == "stopped"

            address = urljoin(str(client.base_url), "/live/comedylocal-guide.m3u8")
            process = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", address,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            async with asyncio.timeout(30):
                output, errors = await process.communicate()
            assert errors == b"" and set(output.decode().split()) == {"h264", "aac"}
            assert channel.starts == 0
            assert (await client.get("/live/other-guide.ts")).status_code == 404
    asyncio.run(go())


def test_it_can_be_switched_off_and_renamed(tools, tmp_path, clips):  # noqa: F811
    async def go():
        for section, names in (({"channel": False}, []), ({"name": "Programul TV"}, ["Programul TV"])):
            station = await open_station(tools, tmp_path, clips, guide=section)
            assert [guide.name for guide in station.guides.values()] == names
            await station.close()
    asyncio.run(go())
    with pytest.raises(ConfigError, match=r"\[guide\] hours"):
        make_config(tmp_path, guide={"hours": 0})
