"""The hours without programme, which come before every other rule."""
import datetime
import json
import time

import pytest

from comedylocal.config import ConfigError, Slot, load
from comedylocal.db import Database
from comedylocal.off_air import window
from comedylocal.schedule import Schedule
from conftest import make_config
from test_schedule import add, codes

HOUR = 3600


def at(hour, minute=0, day=10):
    return datetime.datetime(2027, 3, day, hour, minute).timestamp()


def make(tmp_path, shows, hours="00:00-06:00", duration=1200.0, prime=None, ident=None, **options):
    db = Database(":memory:")
    for series, count in shows.items():
        add(db, series, count, duration)
    schedule = Schedule(make_config(tmp_path, schedule=options, off_air={"hours": hours}, prime_time=prime or {}),
                        db, "c")
    schedule.ident_seconds = ident
    return schedule


def pauses(schedule, start, end):
    return [item for item in schedule.between(start, end) if item.off_air]


def check(schedule, start, end, hours=(0, 6)):
    """No gaps, and nothing in the hours without programme but the logo."""
    items = schedule.between(start, end)
    for item, following in zip(items, items[1:]):
        assert following.start == pytest.approx(item.end, abs=1e-3)
    for item in items:
        if not item.off_air:
            for moment in (item.start + 0.1, (item.start + item.end) / 2, item.end - 0.1):
                assert not hours[0] <= time.localtime(moment).tm_hour < hours[1]
    return items


def test_the_hours_are_exact_and_the_cut_episode_is_aired_again(tmp_path):
    schedule = make(tmp_path, {"A": 90}, duration=2000)
    schedule.prepare(at(22))
    items = check(schedule, at(22), at(20, day=11))
    pause = next(item for item in items if item.off_air)
    assert (pause.start, pause.end) == (pytest.approx(at(0, day=11), abs=.05), pytest.approx(at(6, day=11), abs=.05))
    index = items.index(pause)
    before, after = items[index - 1], items[index + 1]
    assert before.cut and before.duration < 2000 and not after.cut and after.duration == 2000
    assert before.episode.id == after.episode.id
    assert codes(items[:3]) == "A1 A2 A3" and codes(items[index + 1:index + 3]) == "A4 A5"
    assert (pause.episode.line, pause.episode.text, pause.episode.show) == ("No programme", "", "No programme")


def test_an_episode_is_not_begun_for_a_few_minutes(tmp_path):
    schedule = make(tmp_path, {"A": 90}, duration=1200)
    schedule.prepare(at(23, 17))                           # 23:17, 23:37, and at 23:57 only three minutes are left
    items = check(schedule, at(23, 17), at(12, day=11))
    assert items[2].off_air and items[2].start == pytest.approx(at(23, 57)) and items[2].end == pytest.approx(
        at(6, day=11), abs=.05)
    assert codes(items[:2]) == "A1 A2" and codes(items[3:5]) == "A3 A4"
    schedule.refresh(at(23, 58))                           # it is right as it is
    assert schedule.at(at(23, 58)).id == items[2].id


def test_an_episode_that_ends_exactly_then_is_not_cut(tmp_path):
    schedule = make(tmp_path, {"A": 90}, duration=1200)
    schedule.prepare(at(23, 20))
    items = schedule.between(at(23, 20), at(12, day=11))
    assert not any(item.cut for item in items) and items[2].off_air and codes(items[3:4]) == "A3"


def test_before_prime_time_and_the_rules_of_shows(tmp_path):
    schedule = make(
        tmp_path, {"A": 90, "B": 90, "C": 90}, "20:00-22:00", prime={"hours_1": "19:00-23:00", "shows_1": ["B"]},
        rules=[{"show": "C", "per_day": 6, "hours": "18:00-21:30"}])
    schedule.prepare(at(12))
    items = check(schedule, at(12), at(12, day=11), (20, 22))
    assert len(pauses(schedule, at(12), at(12, day=11))) == 1
    for item in items:
        hour = time.localtime(item.start).tm_hour
        assert item.off_air or (item.episode.series == "B") == (19 <= hour < 23)
    # Its hours now have only 18:00 to 19:00 with a programme, for it is not in prime time.
    assert {time.localtime(i.start).tm_hour for i in items if i.episode.series == "C"} == {18}


def test_episodes_a_day_are_spread_over_the_hours_with_programme(tmp_path):
    schedule = make(tmp_path, {"A": 90, "B": 90}, "00:00-12:00", rules=[{"show": "B", "per_day": 4}])
    schedule.prepare(at(11))
    hours = [time.localtime(i.start).tm_hour for i in check(schedule, at(12), at(23, 59), (0, 12))
             if i.episode.series == "B"]
    assert len(hours) == 4 and min(hours) >= 12 and all(b - a >= 2 for a, b in zip(hours, hours[1:]))


def test_set_and_removed_while_an_episode_is_on_air(tmp_path):
    schedule = make(tmp_path, {"A": 90}, "", duration=1200)
    schedule.prepare(at(1))
    now = at(1, 30)                                        # the second one, since 01:20
    schedule.config.off_air.hours = "00:00-06:00"
    schedule.prepare(now)
    items = check(schedule, now, at(12, day=10))
    assert items[0].off_air and items[0].start == pytest.approx(now) and items[0].end == pytest.approx(at(6), abs=.05)
    assert codes(items[1:3]) == "A2 A3"
    cut = schedule.at(now - 60)
    assert cut.cut and cut.end == pytest.approx(now)

    now = at(2)
    schedule.config.off_air.hours = "00:00-04:00"
    schedule.prepare(now)
    assert schedule.at(now).off_air and schedule.at(now).end == pytest.approx(at(4), abs=.05)
    assert codes(schedule.upcoming(now, 2)) == "A2 A3"

    schedule.config.off_air.hours = ""
    schedule.prepare(now)
    assert codes(schedule.upcoming(now - 1, 2)) == "A2 A3" and not pauses(schedule, now, at(12))
    assert schedule.upcoming(now - 1, 1)[0].start == pytest.approx(now)


def test_a_cut_that_is_no_longer_needed(tmp_path):
    schedule = make(tmp_path, {"A": 90}, duration=1200)
    schedule.prepare(at(23, 50))
    now = at(23, 55)
    assert schedule.at(now).cut and codes(schedule.upcoming(now, 2)[1:]) == "A1"
    schedule.config.off_air.hours = "01:00-06:00"
    schedule.prepare(now)
    items = check(schedule, now, at(12, day=11), (1, 6))
    assert not items[0].cut and items[0].duration == 1200 and codes(items[:3]) == "A1 A2 A3"


def test_skipping_moves_the_cut(tmp_path):
    schedule = make(tmp_path, {"A": 90}, duration=1200)
    schedule.prepare(at(23))
    now = at(23, 10)
    schedule.cut(schedule.at(now), now, now)
    items = check(schedule, now, at(12, day=11))
    assert codes(items[:2]) == "A2 A3" and items[2].cut and items[3].off_air
    assert items[2].episode.id == items[4].episode.id

    now = at(23, 58)                                       # the one that is cut: skipped, it is not aired again
    schedule.cut(schedule.at(now), now, now)
    items = check(schedule, now, at(12, day=11))
    assert items[0].off_air and items[0].start == pytest.approx(now) and codes(items[1:2]) == "A5"


def test_the_ident_before_the_first_episode_after_them(tmp_path):
    schedule = make(tmp_path, {"A": 90}, ident=20)
    schedule.prepare(at(23))
    items = check(schedule, at(23), at(12, day=11))
    first = items[next(i for i, item in enumerate(items) if item.off_air) + 1]
    assert first.lead == 20 and first.duration == 1220
    schedule.refresh(at(23, 1))
    again = schedule.between(at(23), at(12, day=11))
    assert [(i.start, i.lead, i.end) for i in again] == [(i.start, i.lead, i.end) for i in items]


def test_refreshing_keeps_what_is_right_and_follows_what_moves(tmp_path):
    schedule = make(tmp_path, {"A": 90, "B": 90})
    schedule.prepare(at(20, 7))
    before = [item.id for item in schedule.between(at(20, 7), at(19, day=11))]
    schedule.refresh(at(20, 8))
    schedule.extend(at(20, 9))
    assert [item.id for item in schedule.between(at(20, 7), at(19, day=11))] == before
    schedule.db.execute("UPDATE episodes SET duration=1500")
    schedule.refresh(at(20, 10))
    check(schedule, at(20, 10), at(19, day=11))
    schedule.db.execute("UPDATE episodes SET status='missing' WHERE series='B'")
    schedule.refresh(at(20, 11))
    assert {i.episode.series for i in check(schedule, at(21), at(19, day=11))} == {"A", ""}


def test_beginning_a_show_again_and_restarting(tmp_path):
    schedule = make(tmp_path, {"A": 90})
    schedule.prepare(at(23, 50))
    schedule.reset_show("A", at(3, day=11))
    assert codes(schedule.upcoming(at(3, day=11), 2)) == "A1 A2"
    again = Schedule(schedule.config, schedule.db, "c")
    again.prepare(at(3, 30, day=11))
    assert again.at(at(3, 30, day=11)).off_air
    # Off for days: it comes back in the middle of the hours without programme.
    again.prepare(at(2, day=20))
    items = check(again, at(2, day=20), at(12, day=20))
    assert items[0].off_air and items[0].end == pytest.approx(at(6, day=20), abs=.05) and not items[1].off_air


def test_frozen_while_nobody_watches(tmp_path):
    """In "pause" mode the hours count when somebody watches; the place in an episode is not lost before."""
    schedule = make(tmp_path, {"A": 90})
    frozen = at(22, 10)
    schedule.prepare(at(22))
    late = [at(23, 30) - frozen]
    schedule.delay = lambda: late[0]
    schedule.refresh(frozen)
    assert codes([schedule.at(frozen)]) == "A1" and not schedule.at(frozen).cut
    pause = pauses(schedule, frozen, frozen + 12 * HOUR)[0]
    assert pause.end + late[0] == pytest.approx(at(6, day=11), abs=.05)
    late[0] = at(3, day=11) - frozen
    schedule.refresh(frozen)
    assert not schedule.at(frozen).cut

    schedule.shift(frozen, late[0])                        # somebody watches, at three o'clock
    late[0] = 0
    now = at(3, day=11)
    schedule.extend(now)
    assert schedule.upcoming(now - 1, 1)[0].off_air and codes(schedule.upcoming(now, 1)) == "A1"

    late[0] = at(9, day=11) - at(4, day=11)                # they left at four, and it is nine
    schedule.refresh(at(4, day=11))
    assert codes(schedule.upcoming(at(4, day=11) - 1, 1)) == "A1"


def test_a_film_longer_than_the_day(tmp_path):
    schedule = make(tmp_path, {"A": 1, "B": 3}, "06:00-22:00", duration=9 * HOUR, block_size=1)
    schedule.prepare(at(22))
    now, seen = at(22), []
    for _ in range(12):
        item = schedule.at(now)
        seen += [] if item.off_air else codes([item]).split()
        now = item.end + 1
        schedule.extend(now)
    assert len(seen) == 6 and len(set(seen)) == 4         # it goes on with the others, nothing is stuck


@pytest.mark.parametrize("hours, first, last", [("22:00-02:00", 22, 26), ("23:30-00:30", 23.5, 24.5)])
def test_across_midnight(tmp_path, hours, first, last):
    schedule = make(tmp_path, {"A": 90}, hours)
    schedule.prepare(at(12))
    pause, = pauses(schedule, at(12), at(12, day=11))
    assert pause.start == pytest.approx(at(0) + first * HOUR, abs=300) and pause.end == pytest.approx(
        at(0) + last * HOUR, abs=.05)


def test_when_the_clock_is_changed(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Madrid")
    time.tzset()
    try:
        def local(day, month, hour):
            return datetime.datetime(2027, month, day, hour).timestamp()
        night = Slot("", 0, 360, [])
        assert window(night, local(27, 3, 12)) == (local(28, 3, 0), local(28, 3, 6))
        assert local(28, 3, 6) - local(28, 3, 0) == 5 * HOUR
        begin, end = window(night, local(30, 10, 12))
        assert end - begin == 7 * HOUR
        # From two to three does not exist on that day.
        assert window(Slot("", 120, 180, []), local(27, 3, 12)) == (local(29, 3, 2), local(29, 3, 3))
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_setting(tmp_path):
    def read(text):
        (tmp_path / "config.toml").write_text(f'[library]\nmedia_dirs = "."\n[off_air]\nhours = "{text}"\n', encoding="utf-8")
        return load(tmp_path / "config.toml").off_air
    assert read("0-6").hours == "00:00-06:00" and read("").slot() is None
    for wrong in ("night", "06:00-06:00", "25:00-06:00"):
        with pytest.raises(ConfigError, match=r'\[off_air\] hours: write the hours as "00:00-06:00"'):
            read(wrong)


def test_nothing_changes_without_the_setting(tmp_path):
    schedule = make(tmp_path, {"A": 90}, "")
    assert "off_air" not in schedule._settings_signature()
    schedule.prepare(at(12))
    assert not any('"again"' in row["state_after"] for row in schedule.db.query("SELECT state_after FROM schedule"))
    assert json.loads(schedule._settings_signature())[0] == schedule.config.schedule.block_size
