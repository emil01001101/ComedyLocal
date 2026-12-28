"""The clip between two shows."""

import asyncio

import pytest

from comedylocal.ident import DEFAULT, Ident
from comedylocal.stream.hls import Packager
from comedylocal.stream import ts
from conftest import make_clip, make_config
from test_channel import Player, scenario, until
from test_control import assert_regular
from test_splice import frame_at


def test_the_clip_that_comes_with_the_application(tools, tmp_path):
    ident = Ident(make_config(tmp_path, ident={"enabled": True}), tools)
    asyncio.run(ident.load())
    assert ident.path == DEFAULT and ident.seconds >= 15
    assert (ident.media["video"]["width"], ident.media["video"]["height"]) == (1920, 1080)


def test_a_missing_or_damaged_clip_is_left_out(tools, tmp_path):
    async def go():
        ident = Ident(make_config(tmp_path, ident={"enabled": True, "file": "own.mp4"}), tools)
        await ident.load()
        assert ident.seconds == 0
        (tmp_path / "own.mp4").write_bytes(b"not a video")
        await ident.load()
        assert ident.seconds == 0
        make_clip(tmp_path / "own.mp4", 3)
        await ident.load()
        assert ident.seconds == 3
        ident.config.ident.enabled = False
        await ident.load()
        assert ident.seconds == 0
    asyncio.run(go())


def shows(tmp_path):
    for show, color in (("A", "red"), ("B", "blue")):
        make_clip(tmp_path / "shows" / show / "S01E01.mkv", 6, color=color, size="640x360", audio=(("ron", 440),))
    make_clip(tmp_path / "own.mp4", 3, color="white", size="640x360", audio=((None, 660),))
    return tmp_path / "shows"


SETTINGS = {"ident": {"enabled": True, "file": "own.mp4"}, "logo": {"enabled": True, "opacity": 1.0}}


@pytest.mark.parametrize("same_show", [False, True])
def test_it_is_played_in_full_between_two_episodes(tools, tmp_path, same_show):
    async def body(station, channel):
        player = Player(channel)
        await until(lambda: channel.starts >= 4 and channel.state == "running" and channel.on_air.lead, 40)
        started = channel.schedule.between(0, 9e12)
        await asyncio.sleep(1)
        await player.leave()
        (tmp_path / "out.ts").write_bytes(player.received)
        # The file begins somewhere in the first episode; the rest is where the schedule says.
        first = started[1].start - player_start[0]
        for second in (first + 0.08, first + 2.88):                 # from its first to its last picture
            assert min(frame_at(tmp_path / "out.ts", second, tmp_path / "frame.png").getpixel((320, 180))) > 200
        colours = []
        for second in (first - 1, first + 1.5, first + 4):
            picture = frame_at(tmp_path / "out.ts", second, tmp_path / "frame.png").convert("RGB")
            middle, corner = picture.getpixel((320, 180)), picture.getpixel((52, 30))
            colours.append(middle)
            if min(middle) > 200:
                assert min(corner) > 200                            # no logo over it
        red, white, blue = colours
        assert red[0] > 200 > 60 > red[2] and min(white) > 200 and blue[2] > 200 > 60 > blue[0], colours
        assert_regular(tmp_path / "out.ts")

    player_start = []

    async def wrapped(station, channel):
        begin = channel.splicer.begin

        def remember(position, start):
            player_start.append(start)
            return begin(position, start)
        channel.splicer.begin = remember
        await body(station, channel)
    folder = shows(tmp_path)
    if same_show:
        (folder / "B" / "S01E01.mkv").rename(folder / "A" / "S01E02.mkv")
    scenario(tools, tmp_path, folder, wrapped, **SETTINGS)


@pytest.mark.parametrize("seconds", [2, 5])
def test_a_clip_replaced_by_one_of_another_length_is_played_in_full(tools, tmp_path, seconds):
    async def body(station, channel):
        first, second = channel.schedule.between(0, 9e12)[:2]
        assert second.lead == 3
        make_clip(tmp_path / "own.mp4", seconds, color="green", size="640x360", audio=((None, 660),))
        player = Player(channel)
        await until(lambda: channel.on_air and channel.on_air.id == second.id and channel.starts == 3, 30)
        now = channel.schedule.get(second.id)
        assert now.lead == seconds and now.duration == pytest.approx(6 + seconds, abs=0.1)
        following = channel.schedule.upcoming(now.start, 1)[0]
        assert following.start == pytest.approx(now.end, abs=1e-3) and following.lead == seconds
        await asyncio.sleep(1)
        await player.leave()
        (tmp_path / "out.ts").write_bytes(player.received)
        assert_regular(tmp_path / "out.ts")
    scenario(tools, tmp_path, shows(tmp_path), body, **SETTINGS)


def test_the_programme_follows_the_clip_before_a_long_scan_ends(tools, tmp_path):
    async def body(station, channel):
        scan, waiting = station.library.scan, asyncio.Event()

        async def slow():
            await waiting.wait()
            return await scan()
        station.library.scan = slow
        make_clip(tmp_path / "own.mp4", 2, size="640x360", audio=())
        task = station.rescan()
        await until(lambda: channel.schedule.between(0, 9e12)[1].lead == 2)
        assert not task.done()
        waiting.set()
        await task
    scenario(tools, tmp_path, shows(tmp_path), body, **SETTINGS)


def test_a_clip_that_vanishes_is_passed_over(tools, tmp_path):
    async def body(station, channel):
        assert channel.schedule.between(0, 9e12)[1].lead == 3
        (tmp_path / "own.mp4").unlink()
        player = Player(channel)
        await until(lambda: channel.on_air and channel.on_air.episode.series == "B" and channel.state == "running", 30)
        assert channel.schedule.get(channel.on_air.id).lead == 0
        await player.leave()
    scenario(tools, tmp_path, shows(tmp_path), body, **SETTINGS)


def test_subtitles_are_not_turned_on_by_themselves():
    class Video:
        bitrate_kbps, width, height, fps = 5000, 1920, 1080, 25
    packager = Packager(ts.Layout("Test", ("ron", "eng"), ("ron", "eng")))

    def subtitles(default):
        text = packager.master("Test", "test", "t", default, Video)
        return [line for line in text.splitlines() if "TYPE=SUBTITLES" in line]
    assert all("DEFAULT=NO,AUTOSELECT=NO" in line for line in subtitles("none"))
    assert "DEFAULT=YES,AUTOSELECT=YES" in subtitles("ron")[0]
