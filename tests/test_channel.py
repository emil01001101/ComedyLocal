"""The life of the channel: FFmpeg only for viewers, one process for all of them."""

import asyncio
import os
import shutil
import signal
import time

import pytest

from comedylocal import station as station_module
from comedylocal.ffmpeg import Encoder, choose_encoder
from comedylocal.station import Station
from comedylocal.stream import live as live_module
from comedylocal.stream import ts
from comedylocal.stream.live import Viewer
from conftest import make_clip, make_config


@pytest.fixture(scope="session")
def clips(tmp_path_factory):
    """Two shows with episodes of 20 seconds, shared by all the tests here."""
    folder = tmp_path_factory.mktemp("shows")
    for show in "AB":
        for number in (1, 2, 3):
            make_clip(folder / show / f"S01E0{number}.mkv", 20, audio=(("ron", 440), ("eng", 880)))
    return folder


async def open_station(tools, tmp_path, clips, **sections) -> Station:
    sections.setdefault("channel", {}).setdefault("idle_timeout", 1)
    sections["library"] = {"media_dirs": [str(clips)], **sections.get("library", {})}
    config = make_config(tmp_path, **sections)
    station = Station(config, tools, await choose_encoder(tools, config.video))
    station.start()
    await station.rescan()
    return station


def running(process) -> bool:
    try:
        os.kill(process.pid, 0)
        return True
    except ProcessLookupError:
        return False


async def until(condition, timeout=15):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.05)


class Player:
    """Reads the stream like a real player."""

    def __init__(self, channel):
        self.channel, self.viewer = channel, Viewer("test")
        self.received = bytearray()
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        async for data in self.channel.watch(self.viewer):
            self.received += data

    async def leave(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


def scenario(tools, tmp_path, clips, body, **sections):
    async def go():
        station = await open_station(tools, tmp_path, clips, **sections)
        try:
            await body(station, next(iter(station.channels.values())))
        finally:
            await station.close()
    asyncio.run(go())


def test_no_viewers_no_ffmpeg(tools, tmp_path, clips):
    async def body(station, channel):
        assert channel.schedule.at(time.time()) is not None
        await asyncio.sleep(1.5)
        assert channel.starts == 0 and channel.process is None and channel.state == "stopped"
    scenario(tools, tmp_path, clips, body)


def test_viewers_share_one_process_which_ends_after_the_last(tools, tmp_path, clips):
    async def body(station, channel):
        first = Player(channel)
        await until(lambda: len(first.received) > 50_000)
        process = channel.process
        second = Player(channel)
        await until(lambda: len(second.received) > 50_000)
        assert channel.viewer_count == 2
        assert channel.starts == 1 and channel.process is process
        # both start with the tables and a key frame, so they can show a picture at once
        for player in (first, second):
            assert player.received[:3] == b"\x47\x40\x00"
        await first.leave()
        await asyncio.sleep(1.5)
        assert running(process)                          # one viewer is still there
        await second.leave()
        await asyncio.sleep(0.4)
        assert running(process)                          # the waiting time
        await until(lambda: channel.state == "stopped" and channel.process is None, 5)
        assert not running(process)
        # and it starts again for the next one
        third = Player(channel)
        await until(lambda: len(third.received) > 50_000)
        assert channel.starts == 2
        await third.leave()
    scenario(tools, tmp_path, clips, body)


def test_a_new_viewer_within_the_waiting_time_keeps_the_process(tools, tmp_path, clips):
    async def body(station, channel):
        one = Player(channel)
        await until(lambda: one.received)
        await one.leave()
        await asyncio.sleep(0.5)
        two = Player(channel)
        await asyncio.sleep(1.5)
        assert channel.starts == 1 and two.received
        await two.leave()
    scenario(tools, tmp_path, clips, body)


def test_a_viewer_during_the_very_first_scan_does_not_wait_long(tools, tmp_path, clips):
    async def go():
        config = make_config(tmp_path, library={"media_dirs": [str(clips)]})
        station = Station(config, tools, await choose_encoder(tools, config.video))
        channel = next(iter(station.channels.values()))
        try:
            station.start()
            player = Player(channel)
            await until(lambda: player.received, timeout=6)
            assert channel.starts == 1
            await player.leave()
        finally:
            await station.close()

    asyncio.run(go())


def test_live_mode_joins_at_the_current_second(tools, tmp_path, clips):
    async def body(station, channel):
        await asyncio.sleep(2)                           # nobody watches; the clock goes on
        expected = channel.schedule.at(time.time())
        moment = time.time()
        player = Player(channel)
        await until(lambda: channel.on_air is not None and player.received)
        assert channel.on_air.id == expected.id
        assert channel.ring.chunks[0].wall == pytest.approx(moment, abs=0.5)
        await player.leave()
    scenario(tools, tmp_path, clips, body)


def test_pause_mode_resumes_where_it_stopped(tools, tmp_path, clips):
    async def body(station, channel):
        await asyncio.sleep(1)
        player = Player(channel)
        await until(lambda: len(player.received) > 50_000)
        await asyncio.sleep(1)
        await player.leave()
        left = time.time()
        await until(lambda: channel.state == "stopped", 5)
        item = channel.schedule.at(channel.present())
        position = channel.present() - item.start
        assert channel.present() == pytest.approx(left, abs=0.4)
        await asyncio.sleep(2)
        assert channel.present() - channel.schedule.at(channel.present()).start == position
        assert channel.delay() > 2
        shift = channel.schedule.shift
        channel.schedule.shift = lambda *when: (shift(*when), time.sleep(0.5))      # a slow disk
        player = Player(channel)
        await until(lambda: player.received)
        moved = channel.schedule.get(item.id)
        assert channel.ring.chunks[0].wall - moved.start == pytest.approx(position, abs=0.3)
        assert moved.start > item.start + 2
        await player.leave()
    scenario(tools, tmp_path, clips, body, channel={"mode": "pause", "idle_timeout": 1})


def pids(data: bytes):
    counters = {}
    for at in range(0, len(data) - ts.PACKET + 1, ts.PACKET):
        packet = data[at:at + ts.PACKET]
        assert packet[0] == 0x47
        pid, counter = (packet[1] & 0x1F) << 8 | packet[2], packet[3] & 15
        if packet[3] & 0x10:
            assert counters.get(pid, counter - 1 & 15) == counter - 1 & 15, "lost packets"
            counters[pid] = counter
    return counters


def test_next_episode_keeps_the_stream_going(tools, tmp_path, clips):
    async def body(station, channel):
        player = Player(channel)
        await until(lambda: len(player.received) > 50_000)
        before = channel.on_air
        following = channel.schedule.upcoming(before.start, 1)[0]
        assert channel.skip() is True
        assert channel.skip() is False
        await until(lambda: channel.on_air.id == following.id)
        size = len(player.received)
        await until(lambda: len(player.received) > size + 50_000)
        assert not player.task.done()
        pids(bytes(player.received))
        await player.leave()
    scenario(tools, tmp_path, clips, body)


def test_ffmpeg_crash_continues_at_the_right_place(tools, tmp_path, clips):
    async def body(station, channel):
        player = Player(channel)
        await until(lambda: len(player.received) > 50_000)
        item, process = channel.on_air, channel.process
        os.kill(process.pid, signal.SIGKILL)
        await until(lambda: channel.starts == 2 and channel.process is not None)
        size = len(player.received)
        await until(lambda: len(player.received) > size + 50_000)
        assert channel.on_air.id == item.id
        walls = [c.wall for c in channel.ring.chunks]
        assert max(b - a for a, b in zip(walls, walls[1:])) < 0.5
        pids(bytes(player.received))
        await player.leave()
    scenario(tools, tmp_path, clips, body)


def test_a_file_that_always_fails_is_left_after_three_attempts(tools, tmp_path):
    good = make_clip(tmp_path / "shows/B/S01E01.mkv", 20)
    bad = make_clip(tmp_path / "shows/A/S01E01.mkv", 20)

    async def body(station, channel):
        content = bytes(1000) + bad.read_bytes()[1000:]  # damaged after the scan
        bad.write_bytes(content[:1000])
        player = Player(channel)
        await until(lambda: channel.on_air and channel.on_air.episode.series == "B" and player.received, 20)
        assert channel.starts == 4                       # three failures, then the next episode
        await player.leave()
    scenario(tools, tmp_path, good.parent.parent, body)


@pytest.mark.parametrize("joined", [0, 14])
def test_an_incomplete_copy_is_aired_as_far_as_it_goes(tools, tmp_path, joined):
    good = make_clip(tmp_path / "shows/B/S01E01.mkv", 20)
    part = make_clip(tmp_path / "shows/A/S01E01.mkv", 20)
    part.write_bytes(part.read_bytes()[:part.stat().st_size // 3])           # it still says 20 seconds

    async def body(station, channel):
        item = channel.schedule.at(time.time())
        assert item.episode.series == "A" and item.duration == pytest.approx(20, abs=0.1)
        channel.schedule.shift(time.time() - 1, -joined)
        player = Player(channel)
        await until(lambda: channel.on_air and channel.on_air.episode.series == "B" and player.received, 20)
        assert channel.starts == 2                       # it was not tried again
        assert "incomplete" in str(channel.journal.latest())
        lengths = {i.episode.series: i.duration for i in channel.schedule.upcoming(time.time(), 6)}
        assert lengths["B"] == pytest.approx(20, abs=0.1)
        assert lengths["A"] < 15 or joined               # known from now on
        await player.leave()
    scenario(tools, tmp_path, good.parent.parent, body, schedule={"block_size": 1})


def test_a_vanished_file_is_replaced_by_the_next(tools, tmp_path):
    for show in "AB":
        make_clip(tmp_path / f"shows/{show}/S01E01.mkv", 20)

    async def body(station, channel):
        (tmp_path / "shows/A/S01E01.mkv").unlink()
        player = Player(channel)
        await until(lambda: player.received)
        assert channel.on_air.episode.series == "B" and channel.starts == 1
        item = channel.schedule.at(time.time())
        assert item.episode.series == "B"
        await player.leave()
    scenario(tools, tmp_path, tmp_path / "shows", body)


def test_a_slow_viewer_is_dismissed_without_disturbing_others(tools, tmp_path, clips, monkeypatch):
    monkeypatch.setattr(live_module, "RING_SECONDS", -4)      # leaves four seconds

    async def body(station, channel):
        good = Player(channel)
        stuck = Viewer("stuck")
        stream = channel.watch(stuck)
        await anext(stream)                              # reads once, then never again
        await until(lambda: stuck.gone.is_set(), 12)
        assert stuck.reason == "too slow"
        size = len(good.received)
        await until(lambda: len(good.received) > size)
        await stream.aclose()
        assert channel.viewer_count == 1 and channel.starts == 1
        await good.leave()
    scenario(tools, tmp_path, clips, body)


def test_hls_viewer_expires_without_segment_requests(tools, tmp_path, clips, monkeypatch):
    monkeypatch.setattr(live_module, "HLS_TIMEOUT", 1.5)

    async def body(station, channel):
        player = Player(channel)
        token = channel.new_token()
        assert channel.hls_open(token)
        assert await channel.hls_ready(token, 15)
        assert channel.viewer_count == 2 and channel.starts == 1     # one picture for both kinds
        await player.leave()
        for _ in range(4):
            await asyncio.sleep(0.5)
            channel.hls_segment(token)
        assert channel.viewer_count == 1
        await until(lambda: channel.viewer_count == 0, 4)
        assert not channel.hls_open(token)               # only refreshing playlists: not a viewer
        await until(lambda: channel.state == "stopped", 4)
    scenario(tools, tmp_path, clips, body)


def test_idle_time_counts_from_the_last_thing_an_hls_viewer_fetched(tools, tmp_path, clips, monkeypatch):
    monkeypatch.setattr(live_module, "HLS_TIMEOUT", 3)

    async def body(station, channel):
        token = channel.new_token()
        assert channel.hls_open(token) and await channel.hls_ready(token, 15)
        channel.hls_segment(token)
        left = time.monotonic()
        while channel.hls_open(token):                   # a paused player still asks for playlists
            await asyncio.sleep(0.2)
        assert channel.state == "running"                # not a viewer any more, but may come back
        await until(lambda: channel.state == "stopped", 5)
        assert 4 <= time.monotonic() - left < 5.5
    scenario(tools, tmp_path, clips, body, channel={"idle_timeout": 4})


def test_invented_hls_viewers_do_not_lock_out_real_ones(tools, tmp_path, clips, monkeypatch):
    monkeypatch.setattr(live_module, "MAX_HLS_VIEWERS", 5)

    async def body(station, channel):
        assert all(channel.hls_open(f"invented-{n}") for n in range(8))
        assert channel.hls_open("real")
        assert channel.viewer_count == 5
    scenario(tools, tmp_path, clips, body)


def test_an_emptied_cache_does_not_stop_the_picture(tools, tmp_path, caplog):
    cues = [(n, n + 0.5, f"Line {n}") for n in range(1, 19)]
    for number in (1, 2):
        make_clip(tmp_path / f"media/Show/S01E0{number}.mkv", 20, subtitles=(("eng", cues),))

    async def body(station, channel):
        player = Player(channel)
        await until(lambda: channel.splicer.run and channel.splicer.run.tracks.get("eng"))
        shutil.rmtree(tmp_path / "data/cache")
        await until(lambda: "No eng subtitles for the rest" in caplog.text)
        received = len(player.received)
        await until(lambda: len(player.received) > received + 100_000)
        assert channel.starts == 1
        episode = channel.on_air.episode
        tracks = await channel.preparer.start(episode)               # aired again: made again
        assert tracks["eng"].events and tracks["eng"].read(tracks["eng"].events[0])
        await player.leave()
    scenario(tools, tmp_path, tmp_path / "media", body)
    assert "unexpected error" not in caplog.text


def test_the_disk_may_come_later(tools, tmp_path, clips, monkeypatch):
    monkeypatch.setattr(station_module, "MEDIA_CHECK_SECONDS", 0.1)
    (tmp_path / "disk").mkdir()                          # an empty mount point

    async def body(station, channel):
        assert channel.schedule.at(time.time()) is None
        player = Player(channel)
        await asyncio.sleep(0.5)
        assert not player.received
        shutil.copytree(clips, tmp_path / "disk", dirs_exist_ok=True)
        await until(lambda: len(player.received) > 50_000)
        await player.leave()
    scenario(tools, tmp_path, tmp_path / "disk", body)


def test_a_clock_that_was_wrong_does_not_leave_the_channel_empty(tools, tmp_path, clips):
    async def body(station, channel):
        channel.db.execute("UPDATE schedule SET start=start+500000")      # made with a clock far ahead
        player = Player(channel)
        await until(lambda: len(player.received) > 50_000)
        clock = channel.clock
        channel.clock = lambda: clock() - 500_000                         # set back while watching
        channel.skip()
        await until(lambda: channel.starts >= 2 and channel.head and channel.head < clock() - 400_000)
        size = len(player.received)
        await until(lambda: len(player.received) > size + 50_000)
        await player.leave()
    scenario(tools, tmp_path, clips, body)


def test_an_encoder_that_stops_working_is_replaced(tools, tmp_path, clips):
    async def body(station, channel):
        channel.encoder = Encoder("vaapi", "h264_vaapi", options=["-no_such_option", "1"])
        player = Player(channel)
        await until(lambda: len(player.received) > 50_000)
        assert channel.encoder.kind == "cpu" and channel.starts == 3
        await player.leave()
    scenario(tools, tmp_path, clips, body)


def test_closing_leaves_no_process_behind(tools, tmp_path, clips):
    async def go():
        station = await open_station(tools, tmp_path, clips)
        channel = next(iter(station.channels.values()))
        player = Player(channel)
        await until(lambda: player.received)
        process = channel.process
        await station.close()
        assert not running(process)
        await asyncio.wait_for(player.task, 2)           # the viewer's stream has ended
    asyncio.run(go())
