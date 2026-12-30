"""What can be changed while the channel is on air, by the user or by the station itself."""

import asyncio
import re

import pytest
from PIL import Image

from comedylocal.banner import Banner, windows
from comedylocal.config import Config, ConfigError
from comedylocal.db import Database
from comedylocal.ffmpeg import Encoder
from comedylocal.journal import Journal
from comedylocal.library import Library
from comedylocal.logo import Logo
from comedylocal.schedule import Episode, Item
from comedylocal.settings import Settings
from comedylocal.stream import quality
from conftest import make_clip, make_config
from pipeline import packets
from test_channel import Player, clips, scenario, until  # noqa: F401 (clips is a fixture)
from test_web import serving, shows  # noqa: F401 (shows is a fixture)


# --- settings ---

def test_page_settings_survive_a_restart_until_the_file_changes(tmp_path):
    db = Database(":memory:")
    settings = Settings(make_config(tmp_path), db, "c")
    settings.change({"library": {"exclude": ["A"]}, "schedule": {"block_size": 2}})
    assert settings.config.library.exclude == ["A"] and settings.config.schedule.block_size == 2

    again = make_config(tmp_path)
    Settings(again, db, "c")
    assert again.library.exclude == ["A"] and again.schedule.block_size == 2

    edited = make_config(tmp_path, schedule={"block_size": 6})       # the user edits config.toml afterwards
    Settings(edited, db, "c")
    assert edited.schedule.block_size == 6 and edited.library.exclude == ["A"]

    back = make_config(tmp_path)                                     # and then takes that back
    Settings(back, db, "c")
    assert back.schedule.block_size == 4 and back.library.exclude == ["A"]


def test_rules_of_shows_survive_a_restart(tmp_path):
    db = Database(":memory:")
    settings = Settings(make_config(tmp_path), db, "c")
    settings.change({"schedule": {"rules": [{"show": "A", "per_day": 1, "hours": "20-22"}]}})
    again = Settings(make_config(tmp_path), db, "c")
    assert again.current()["schedule"]["rules"] == [{"show": "A", "per_day": 1, "hours": "20:00-22:00"}]
    again.change({"schedule": {"rules": []}})
    assert Settings(make_config(tmp_path), db, "c").current()["schedule"]["rules"] == []


def test_prime_time_survives_a_restart_as_a_whole(tmp_path):
    db = Database(":memory:")
    in_file = {"hours_1": "8-10", "shows_1": ["A"]}
    settings = Settings(make_config(tmp_path, prime_time=in_file), db, "c")
    # Prime time 1 now overlaps with what the file has: checked one by one, these would be refused.
    settings.change({"prime_time": {"hours_1": "19:00-22:00", "shows_1": ["B"], "hours_2": "9-11", "shows_2": ["A"]}})
    chosen = settings.current()["prime_time"]
    assert (chosen["hours_1"], chosen["hours_2"]) == ("19:00-22:00", "09:00-11:00")
    for _ in range(2):
        assert Settings(make_config(tmp_path, prime_time=in_file), db, "c").current()["prime_time"] == chosen
    edited = {"hours_1": "8-10", "shows_1": ["A"], "hours_3": "20-21", "shows_3": ["C"]}
    file = Settings(make_config(tmp_path, prime_time=edited), db, "c").current()["prime_time"]
    assert (file["hours_1"], file["hours_2"], file["shows_3"]) == ("08:00-10:00", "", ["C"])    # the file counts, all of it


@pytest.mark.parametrize("wrong", [
    [], {"server": {"port": 1}}, {"library": {"media_dirs": ["/"]}}, {"library": ["exclude"]},
    {"schedule": {"block_size": 0}}, {"schedule": {"block_size": "4"}}, {"schedule": {"order": "x"}},
    {"library": {"exclude": [1]}}, {"logo": {"corner": None}}, {"banner": {"text": "x" * 500}},
    {"library": {"exclude": ["x"] * 10_001}}, {"banner": {"text": "Hi \ud800"}},
    {"library": {"exclude": ["\ud800"]}}, {"schedule": {"block_size": 10 ** 400}},
])
def test_wrong_settings_change_nothing(tmp_path, wrong):
    db = Database(":memory:")
    settings = Settings(make_config(tmp_path), db, "c")
    before = settings.current()
    if isinstance(wrong, dict):
        wrong = {"logo": {"enabled": True}, **wrong} if "logo" not in wrong else wrong
    with pytest.raises(ConfigError):
        settings.change(wrong)
    assert settings.current() == before and not db.get_state("c", "page_settings")


# --- quality ---

def test_quality_levels(tmp_path):
    def sizes(encoder, **video):
        config = make_config(tmp_path, video={"width": 1920, "height": 1080, "x264_preset": "veryfast", **video})
        return [(c.video.width, c.video.height) for c, _ in quality.levels(config, encoder)]
    cpu = Encoder("cpu", "libx264", options=["-preset", "veryfast"])
    full, medium, half = (1920, 1080), (1280, 720), (960, 540)
    assert sizes(cpu) == [full, full, medium, half]
    assert quality.levels(make_config(tmp_path, video={"x264_preset": "veryfast"}), cpu)[1][1].options[1] == "ultrafast"
    assert sizes(Encoder("vaapi", "h264_vaapi")) == [full, medium, half]
    assert sizes(cpu, adapt=False) == [full]
    fastest = Encoder("cpu", "libx264", options=["-preset", "ultrafast"])
    assert sizes(fastest, width=640, height=360) == [(640, 360)]


def test_only_a_lasting_delay_counts_as_too_slow():
    def noticed(ahead, seconds=300):
        pace = quality.Pace(8)
        return next((t for t in range(seconds) if pace.too_slow(t, ahead(t))), None)
    assert noticed(lambda t: 8) is None                                        # as it should be
    assert noticed(lambda t: 8 if t % 60 > 8 else 0.5 + t % 60 / 10) is None    # hiccups, made good
    assert noticed(lambda t: 1.0) is None                                      # little in reserve, but stable
    assert 0 < noticed(lambda t: 8 - 0.4 * t) < 30                             # 0.6 times real time
    assert 0 < noticed(lambda t: 8 - 0.03 * t) < 270                           # just a little too slow


def test_a_slow_computer_gets_a_smaller_picture(tools, tmp_path, clips, monkeypatch):  # noqa: F811
    slow = [True]
    monkeypatch.setattr(quality.Pace, "too_slow", lambda self, now, ahead: ahead > 3 and slow and slow.pop())

    async def body(station, channel):
        player = Player(channel)
        await until(lambda: channel.starts == 2 and channel.state == "running")
        before = len(player.received)
        await until(lambda: len(player.received) > before + 1_000_000)
        config, _, lowered = channel.quality()
        assert lowered and (config.video.width, config.video.height) == (854, 480)
        assert channel.db.get_state(channel.id, "quality") == 1
        assert "lowering the picture to 854x480" in station.journal.latest()[0]["text"]
        # HLS players are told, in every playlist
        for playlist in (channel.hls.playlist("video", "ts", "t"), channel.hls.playlist("audio-ron", "aac", "t")):
            assert playlist.count("#EXT-X-DISCONTINUITY\n") == 1
        await player.leave()
        file = tmp_path / "out.ts"
        file.write_bytes(player.received)
        assert_regular(file)
        # after a while the full quality is tried again, at the beginning of an episode
        channel._retry_at = 0
        channel.schedule.cut(channel.schedule.at(channel.clock()), channel.clock(), channel.clock())
        channel._raise_quality()
        assert not channel.quality()[2]
    scenario(tools, tmp_path, clips, body, channel={"idle_timeout": 5},
             video={"width": 1280, "height": 720, "bitrate_kbps": 3000})


def assert_regular(file):
    """Nothing is repeated, and at most a few frames miss where FFmpeg was started again:
    those that are sent after a frame that follows them."""
    times = sorted(float(p["pts_time"]) for p in packets(file, "v"))[:-3]   # the recording ends anywhere
    steps = [round((b - a) * 25) for a, b in zip(times, times[1:])]
    assert len(times) > 50 and min(steps) == 1 and sum(steps) - len(steps) <= 3


# --- banner ---

def _item(duration=1200.0, number=2, title="Second"):
    episode = Episode(number, "A/x.mkv", "Țara & Râsul", 1, number, title, [], duration, {}, "ok")
    return Item(number, 0.0, duration, episode)


def test_banner_times():
    config = Config()

    def at(start, duration):
        return windows(config, Item(1, start, duration, _item().episode))
    assert at(3600, 1300) == at(4200, 1300) == [(400, 410)]         # when 15 minutes are left
    assert at(3600, 2700) == [(1800, 1810)]                         # once, however long the episode
    assert at(3600, 900) == at(3600, 930) == [(60, 70)]             # short episodes: after the first minute
    assert at(3600, 60) == [(30, 40)]
    assert windows(config, Item(1, 3600, 1320, _item().episode, 20)) == [(400, 410)]     # without the ident
    config.banner.every_minutes, config.banner.before_end = 15, 0
    for start in (3600, 3660, 4200):                                # whatever the clock says
        assert at(start, 1200) == [(900, 910)]
    assert at(3600, 2700) == [(900, 910), (1800, 1810)]
    assert at(3600, 900) == []                                      # too short for it
    assert at(3600, 904) == [(894, 904)]                            # complete before the episode ends
    assert at(3600, 5) == []
    after_ident = Item(1, 3600, 1215, _item().episode, 15)
    assert windows(config, after_ident) == [(900, 910)]             # counted without the ident
    config.banner.before_end = 120
    assert windows(config, after_ident) == [(900, 910), (1080, 1090)]
    assert at(3600, 1200) == [(900, 910), (1080, 1090)]
    config.banner.every_minutes = 0
    assert at(3600, 1200) == [(1080, 1090)]
    config.banner.enabled = False
    assert at(3600, 1200) == []


def test_banner_is_beside_the_logo(tmp_path):
    config = make_config(tmp_path, logo={"enabled": True, "corner": "top-left"})
    item, following = _item(1200), _item().episode
    banner, logo = Banner(config), Logo(config).overlay()

    def width(overlay):
        with Image.open(overlay.file) as picture:
            return picture.width

    def middle(overlay):
        with Image.open(overlay.file) as picture:
            assert picture.height < 30                                                 # of 360: small
            return overlay.y + picture.height / 2
    overlay = banner.overlay(item, following, 0, config, logo)
    assert overlay.visible == ((300, 310),) and overlay.fade == 2
    assert abs(middle(overlay) - middle(logo)) <= 1 and 0 < overlay.x - (logo.x + width(logo)) < 15
    assert banner.overlay(item, following, 305, config, logo).visible == ((-5, 5),)
    assert banner.overlay(item, following, 310, config, logo) is None
    assert banner.overlay(item, following, 0, config, None).x == logo.x                # no logo: in its place
    config.logo.corner = "top-right"
    logo = Logo(config).overlay()
    overlay = banner.overlay(item, following, 0, config, logo)
    assert abs(middle(overlay) - middle(logo)) <= 1 and 0 < logo.x - (overlay.x + width(overlay)) < 15
    config.logo.corner = "bottom-left"                                                 # never over the subtitles
    overlay = banner.overlay(item, following, 0, config, Logo(config).overlay())
    assert overlay.y == 60 and overlay.x == 96
    long = _item(title="Very " * 100).episode
    assert width(banner.overlay(item, long, 0, config)) <= 640 * 0.33


@pytest.mark.parametrize("fade", [0, 1])
def test_banner_is_in_the_picture_only_at_its_time(tools, tmp_path, fade):
    from comedylocal.stream import command
    from pipeline import FAST, episode_of
    from test_splice import frame_at
    import subprocess
    config = make_config(tmp_path, banner={"seconds": 3, "before_end": 5, "fade_seconds": fade})
    clip = make_clip(tmp_path / "media/Show/a.mp4", 10, color="white", size="640x360", audio=())
    episode = asyncio.run(episode_of(tools, config, clip))
    overlay = Banner(config).overlay(Item(1, 0, 10, episode), _item().episode, 2, config)
    encoder = Encoder("cpu", "libx264", options=["-preset", "ultrafast"])
    args = command.build(config, tools, encoder, clip, episode.media, 2, 8, FAST, None, None, overlay)
    (tmp_path / "out.ts").write_bytes(subprocess.run(args, check=True, capture_output=True).stdout)

    def light(second):
        picture = frame_at(tmp_path / "out.ts", second, tmp_path / f"{second}.png")
        with Image.open(overlay.file) as card:
            return min(picture.getpixel((overlay.x + card.width - 3, overlay.y + card.height // 2)))
    assert light(2.8) > 230 and light(6.3) > 230 and light(7.5) > 230
    full = light(4.5)
    assert full < 120
    for second in (3.5, 5.5):                                        # half way in, and out
        assert (full + 30 < light(second) < 210) if fade else light(second) == pytest.approx(full, abs=4)


def test_banner_goes_on_after_ffmpeg_was_started_again(tools, tmp_path):
    """It does not fade in a second time, and a picture that goes on for ever does not hide a short file."""
    from comedylocal.stream import command
    from pipeline import FAST, episode_of
    from test_splice import frame_at
    import subprocess
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media/Show/a.mp4", 4, color="white", size="640x360", audio=())
    episode = asyncio.run(episode_of(tools, config, clip))
    Image.new("RGBA", (40, 20), (0, 0, 0, 255)).save(tmp_path / "card.png")
    card = command.Overlay(tmp_path / "card.png", 100, 100, ((-3, 2), (200, 210)), 1)
    encoder = Encoder("cpu", "libx264", options=["-preset", "ultrafast"])
    args = command.build(config, tools, encoder, clip, episode.media, 0, 60, FAST, None, None, card)
    done = subprocess.run(args, check=True, capture_output=True, timeout=30)
    (tmp_path / "out.ts").write_bytes(done.stdout)
    light = [min(frame_at(tmp_path / "out.ts", s, tmp_path / "f.png").getpixel((120, 110))) for s in (0.2, 1.5, 2.5)]
    assert light[0] < 40 and 90 < light[1] < 170 and light[2] > 230
    assert max(float(p["pts_time"]) for p in packets(tmp_path / "out.ts", "v")) < 12


def test_a_change_on_air_is_seen_without_a_break(tools, tmp_path, clips):  # noqa: F811
    async def body(station, channel):
        player = Player(channel)
        await until(lambda: channel.state == "running")
        on_air = channel.on_air
        station.change_settings({"banner": {"text": "Urmează"}})
        await until(lambda: channel.starts == 2 and channel.state == "running")
        assert channel.on_air.id == on_air.id                        # the same episode goes on
        station.change_settings({"schedule": {"block_size": 3}})     # not visible in the picture: no restart
        before = len(player.received)
        await until(lambda: len(player.received) > before + 300_000)
        assert channel.starts == 2
        await player.leave()
        (tmp_path / "out.ts").write_bytes(player.received)
        assert_regular(tmp_path / "out.ts")
    scenario(tools, tmp_path, clips, body)


def test_an_excluded_show_leaves_after_its_current_episode(tools, tmp_path, clips):  # noqa: F811
    async def body(station, channel):
        now = channel.clock()
        current = channel.schedule.at(now)
        station.change_settings({"library": {"exclude": [current.episode.series]}})
        assert channel.schedule.at(now).id == current.id
        later = channel.schedule.upcoming(current.start, 50)
        assert len(later) == 50 and {i.episode.series for i in later} == {"AB".replace(current.episode.series, "")}
        assert [s["on_air"] for s in channel.schedule.shows()].count(False) == 1
    scenario(tools, tmp_path, clips, body)


# --- new files ---

def test_a_new_show_is_noticed_and_can_be_aired_today(tools, tmp_path):
    make_clip(tmp_path / "media/A/S01E01.mkv", 20)

    async def body(station, channel):
        assert {s["name"] for s in channel.schedule.shows()} == {"A"}
        make_clip(tmp_path / "media/B/S01E01.mkv", 20)
        await until(lambda: len(channel.schedule.shows()) == 2, 10)
        now = channel.clock()
        assert "B" not in {i.episode.series for i in channel.schedule.between(now, now + 3600)}
        channel.replan()
        assert "B" in {i.episode.series for i in channel.schedule.between(now, now + 3600)}
        assert "new episodes" in station.journal.latest()[0]["text"]
    scenario(tools, tmp_path, tmp_path / "media", body,
             library={"watch_seconds": 1, "rescan_minutes": 0}, schedule={"hours_ahead": 2})


def test_a_file_still_being_copied_is_left_alone(tools, tmp_path, monkeypatch):
    make_clip(tmp_path / "media/A/S01E01.mkv", 5)
    scans = []
    original = Library.scan

    async def counted(self):
        scans.append(1)
        return await original(self)
    monkeypatch.setattr(Library, "scan", counted)

    async def body(station, channel):
        await asyncio.sleep(0.5)
        before = len(scans)
        growing = tmp_path / "media/A/S01E02.mkv"
        for _ in range(12):
            with open(growing, "ab") as file:
                file.write(b"x" * 1000)
            await asyncio.sleep(0.3)
        assert len(scans) == before
        make_clip(growing, 5)
        await until(lambda: len(scans) == before + 1, 6)
        await until(lambda: station.library.last_result.total == 2)
        await asyncio.sleep(2.5)
        assert len(scans) == before + 1                               # nothing new: no more scans
    scenario(tools, tmp_path, tmp_path / "media", body, library={"watch_seconds": 1})


def test_a_show_that_was_away_comes_back_where_it_was(tools, tmp_path):
    media = tmp_path / "media"
    for name in ("A/1", "A/2", "B/1", "B/2"):
        make_clip(media / f"{name}.mkv", 3)

    async def body(station, channel):
        await until(lambda: channel.schedule.at(channel.clock()))
        assert channel.schedule.at(channel.clock()).episode.series == "A"
        (media / "B").rename(tmp_path / "away")
        assert (await station.library.scan()).missing == 2
        channel.refresh()
        assert {i.episode.series for i in channel.schedule.upcoming(0, 30)} == {"A"}
        (tmp_path / "away").rename(media / "B")
        await station.rescan()
        assert station.library.last_result.returned == 2
        assert {i.episode.series for i in channel.schedule.upcoming(0, 8)} == {"A", "B"}
    scenario(tools, tmp_path, media, body, library={"watch_seconds": 0})


def test_a_vanished_show_is_noticed_as_a_whole(tools, tmp_path):
    media = tmp_path / "media"
    for name in ("A/1", "B/1", "B/2"):
        make_clip(media / f"{name}.mkv", 3)

    async def go():
        db = Database(":memory:")
        library = Library(make_config(tmp_path), db, tools)
        await library.scan()
        (media / "B").rename(tmp_path / "away")
        # Files are read at the same time, so their numbers come in any order.
        number = db.query("SELECT id FROM episodes WHERE path='B/2.mkv'")[0]["id"]
        await library.mark_missing(Episode(number, "B/2.mkv", "B", None, 2, "", [], 3, {}, "ok"))
        return {row["path"]: row["status"] for row in db.query("SELECT path, status FROM episodes")}
    assert asyncio.run(go()) == {"A/1.mkv": "ok", "B/1.mkv": "missing", "B/2.mkv": "missing"}


# --- the web page's side ---

def test_settings_guide_and_health_over_http(tools, tmp_path, shows):  # noqa: F811
    async def go():
        async with serving(tools, tmp_path, shows) as (http, station, channel):
            own = {"Origin": str(http.base_url).rstrip("/")}
            answer = (await http.get("/api/settings")).json()
            assert [(s["name"], s["episodes"], s["on_air"]) for s in answer["shows"]] == [("Țara & Râsul", 3, True)]
            answer["settings"]["schedule"]["block_size"] = 1
            changed = await http.post("/api/settings", json=answer["settings"], headers=own)
            assert changed.status_code == 200 and changed.json()["settings"]["schedule"]["block_size"] == 1
            for body, code in (
                (b"{", 400), (b"[" * 100_000, 400), (b"[]", 422), (b'{"server":{"port":1}}', 422),
                (b"x" * 1_000_001, 413), (b'{"library":{"exclude":5}}', 422),
                (b'{"schedule":{"\\ud800":1}}', 400),
                ('{"library":{"exclude":["ȚARA & râsul"]}}'.encode(), 422),   # nothing would be left to air
            ):
                response = await http.post("/api/settings", content=body, headers=own)
                assert response.status_code == code and isinstance(response.json()["detail"], str)
            only = {"prime_time": {"hours_1": "19:00-22:00", "shows_1": ["Țara & Râsul"]}}
            refused = await http.post("/api/settings", json=only, headers=own)      # and the rest of the day?
            assert refused.status_code == 422 and "out of prime time" in refused.json()["detail"]
            only["prime_time"] |= {"hours_2": "22:00-19:00", "shows_2": ["Țara & Râsul"]}
            assert (await http.post("/api/settings", json=only, headers=own)).status_code == 200
            timing = {"schedule": {"rules": [{"show": "Țara & Râsul", "per_day": 1, "hours": "20-22"}]}}
            response = await http.post("/api/settings", json=timing, headers=own)
            assert response.status_code == 200
            assert response.json()["settings"]["schedule"]["rules"] == [
                {"show": "Țara & Râsul", "per_day": 1, "hours": "20:00-22:00"}]
            timing["schedule"]["rules"][0]["hours"] = "8 to 9"
            response = await http.post("/api/settings", json=timing, headers=own)
            assert response.status_code == 422 and "write the hours as" in response.json()["detail"]
            assert re.fullmatch(r"\d\d:\d\d", (await http.get("/api/settings")).json()["clock"])
            foreign = {"Origin": "http://evil.example"}
            assert (await http.post("/api/settings", json={}, headers=foreign)).status_code == 403
            assert (await http.post("/api/replan", headers=foreign)).status_code == 403
            for name, code in (("attacker.example:8383", 403), ("evilfritz.box", 403), ("a@b", 403),
                               ("192.168.1.20:8383", 202), ("[fd00::1]:8383", 202), ("raspberrypi", 202),
                               ("comedy.local:8383", 202)):          # a hostile site may use a name for our address
                there = {"Host": name, "Origin": f"http://{name}"}
                assert (await http.post("/api/replan", headers=there)).status_code == code, name
            assert (await http.get("/api/replan")).status_code == 405
            assert (await http.post("/api/replan", headers=own)).status_code == 202

            show = {"show": "Țara & Râsul"}
            assert (await http.post("/api/reset-show", json=show, headers=foreign)).status_code == 403
            assert (await http.get("/api/reset-show")).status_code == 405
            for body, code in (({"show": "Other"}, 404), ({"show": 5}, 422), ([], 422), ({}, 422)):
                assert (await http.post("/api/reset-show", json=body, headers=own)).status_code == code
            number = [i.episode.number for i in channel.schedule.upcoming(0, 9)][0]
            answer = await http.post("/api/reset-show", json=show, headers=own)
            assert answer.status_code == 200 and "starts again" in answer.json()["message"]
            assert [i.episode.number for i in channel.schedule.upcoming(0, 9)][:3] == [number, 1, 2]
            assert any("starts again" in e["text"] for e in (await http.get("/api/health")).json()["events"])

            programme = (await http.get("/api/guide")).json()["programme"]
            assert 23 * 3600 < programme[-1]["end"] - programme[0]["start"] < 25 * 3600
            assert all(a["end"] == pytest.approx(b["start"], abs=0.01) for a, b in zip(programme, programme[1:]))
            station.db.execute("UPDATE episodes SET status='broken', error='/secret/path' WHERE episode=3")
            health = (await http.get("/api/health")).json()
            assert health["broken"] == [
                {"show": "Țara & Râsul", "season": 1, "episode": 3, "title": "Ăla & 'ăsta'"}]
            assert channel.starts == 0                                 # none of this starts FFmpeg
    asyncio.run(go())


def test_repeated_events_are_counted():
    journal = Journal(size=2)
    for text in ("a", "b", "b", "b", "c"):
        journal.add(text)
    assert [(e["text"], e["count"]) for e in journal.latest()] == [("c", 1), ("b", 3)]


def test_every_part_the_script_uses_is_on_the_page():
    from importlib.resources import files
    static = files("comedylocal") / "static"
    script, page = (static / "app.js").read_text(), (static / "index.html").read_text()
    used = set(re.findall(r'\$\("([\w-]+)"\)', script)) | set(re.findall(r'\b(?:text|say)\("([\w-]+)"', script))
    ids = re.findall(r'\bid="([\w-]+)"', page)
    assert used <= set(ids) and len(ids) == len(set(ids))


def test_one_of_two_disks_goes_away_while_watching(tools, tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    make_clip(one / "A/1.mkv", 4, subtitles=(("eng", [(0, 3, "Hello")]),))
    make_clip(two / "B/1.mkv", 4, subtitles=(("eng", [(0, 3, "Hello")]),))

    async def body(station, channel):
        player = Player(channel)
        await until(lambda: channel.on_air and channel.on_air.episode.series == "B" and player.received, 15)
        two.rename(tmp_path / "unplugged")
        await station.rescan()
        await until(lambda: channel.on_air.episode.series == "A", 15)
        size = len(player.received)
        await until(lambda: len(player.received) > size + 50_000, 15)
        assert any(e["text"] == "1 of the 2 media folders missing or empty" for e in station.journal.latest())
        assert not any(str(tmp_path) in e["text"] for e in station.journal.latest())
        (tmp_path / "unplugged").rename(two)
        await station.rescan()
        await until(lambda: channel.on_air.episode.series == "B", 20)
        assert station.journal.latest() and not player.task.done()
        await player.leave()
    scenario(tools, tmp_path, one, body,
             library={"media_dirs": [str(one), str(two)], "watch_seconds": 0}, schedule={"block_size": 1})


def test_the_shows_of_an_added_folder_are_aired_soon(tools, tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    for name in ("A/1", "A/2"):
        make_clip(one / f"{name}.mkv", 3)
    make_clip(two / "B/1.mkv", 3)
    unplugged = two.rename(tmp_path / "unplugged")

    async def soon(channel):
        await until(lambda: channel.schedule.at(channel.clock()))
        return {item.episode.series for item in channel.schedule.upcoming(channel.clock(), 8)}

    async def first(station, channel):
        await station.rescan()
        assert await soon(channel) == {"A"}

    async def second(station, channel):
        await station.rescan()                               # its disk is not there yet
        assert await soon(channel) == {"A"}
        unplugged.rename(two)
        await station.rescan()
        assert await soon(channel) == {"A", "B"}
        planned = [item.id for item in channel.schedule.upcoming(0, 100)]
        await station.rescan()                               # only once, not at every scan
        assert [item.id for item in channel.schedule.upcoming(0, 100)] == planned

    options = {"watch_seconds": 0}
    scenario(tools, tmp_path, one, first, library=options)
    scenario(tools, tmp_path, one, second, library={**options, "media_dirs": [str(one), str(two)]})
