import json
import time

import pytest

from comedylocal.db import Database
from comedylocal.schedule import Episode, Rotation, Schedule
from conftest import make_config

T0 = 1_800_000_000.0
HOUR = 3600


def test_how_an_episode_is_shown():
    def line(season, number, title):
        return Episode(1, "x", "Sample Show S01-09 WEB", season, number, title, [], 60, {}, "ok").line
    assert line(1, 3, "The First Day") == "Sample Show | S01E03 – The First Day"
    assert line(1, 5, "Episode 5") == "Sample Show | S01E05"            # the file name has no title
    assert line(None, None, "Reunion") == "Sample Show | Reunion"


def add(db, series, count, duration=1200.0, first=1):
    for number in range(first, first + count):
        db.execute(
            "INSERT INTO episodes(path, series, season, episode, title, sort_key, signature, duration,"
            " media, status) VALUES(?,?,1,?,?,?,'x',?,'{}','ok')",
            f"{series}/{number}.mkv", series, number, f"Title {number}", json.dumps([1, 0, number, [], ""]),
            duration,
        )


def make(tmp_path, shows, db=None, **options):
    db = db or Database(":memory:")
    for series, count in shows.items():
        add(db, series, count)
    return Schedule(make_config(tmp_path, schedule=options), db, "c"), db


def codes(items):
    return " ".join(f"{i.episode.series}{i.episode.number}" for i in items)


def test_blocks_of_four_with_rotation(tmp_path):
    schedule, _ = make(tmp_path, {"A": 10, "B": 5, "C": 2}, hours_ahead=10)
    schedule.prepare(T0)
    assert codes(schedule.between(T0, T0 + 10 * HOUR)) == (
        "A1 A2 A3 A4 B1 B2 B3 B4 C1 C2 "      # C has 2 episodes: aired once per round
        "A5 A6 A7 A8 B5 C1 C2 "               # B: only one left, then the next show
        "A9 A10 B1 B2 B3 B4 C1 C2 "           # B starts over in the following round
        "A1 A2 A3 A4 B5"
    )


def test_items_are_contiguous(tmp_path):
    schedule, _ = make(tmp_path, {"A": 3, "B": 9})
    schedule.prepare(T0)
    items = schedule.between(T0, T0 + 24 * HOUR)
    assert items[0].start == T0 and items[-1].end >= T0 + 24 * HOUR
    for previous, following in zip(items, items[1:]):
        assert following.start == pytest.approx(previous.end, abs=1e-4)


def test_position_survives_a_restart(tmp_path):
    path = tmp_path / "data" / "s.db"
    schedule, db = make(tmp_path, {"A": 9, "B": 9}, Database(path), hours_ahead=2)
    schedule.prepare(T0)
    before = schedule.between(T0, T0 + 2 * HOUR)
    assert codes(before) == "A1 A2 A3 A4 B1 B2"
    db.close()

    reopened = Schedule(schedule.config, Database(path), "c")
    reopened.prepare(T0 + HOUR)
    assert codes(reopened.between(T0, T0 + 3 * HOUR)) == "A1 A2 A3 A4 B1 B2 B3 B4 A5"
    # Even after being off for longer than the generated programme.
    reopened.prepare(T0 + 100 * HOUR)
    assert codes([reopened.at(T0 + 100 * HOUR)]) == "A6"


def test_live_position(tmp_path):
    schedule, _ = make(tmp_path, {"A": 4, "B": 4})
    schedule.prepare(T0)
    moment = T0 + 5 * 1200 + 754.5
    item = schedule.at(moment)
    assert codes([item]) == "B2"
    assert moment - item.start == pytest.approx(754.5, abs=0.01)
    assert codes([schedule.at(T0 + 1200)]) == "A2"
    assert codes(schedule.upcoming(moment, 2)) == "B3 B4"


def test_new_files_only_enter_the_ungenerated_part(tmp_path):
    schedule, db = make(tmp_path, {"A": 4, "C": 4}, hours_ahead=3)
    schedule.prepare(T0)
    announced = codes(schedule.between(T0, T0 + 3 * HOUR))
    assert announced == "A1 A2 A3 A4 C1 C2 C3 C4 A1"
    add(db, "B", 4)
    schedule.refresh(T0)
    assert codes(schedule.between(T0, T0 + 3 * HOUR)) == announced
    schedule.refresh(T0 + 2 * HOUR)     # the round in progress (A, C) is completed first
    schedule.refresh(T0 + 5 * HOUR)
    assert codes(schedule.between(T0 + 3 * HOUR, T0 + 8 * HOUR - 1)) == (
        "A2 A3 A4 C1 C2 C3 C4 A1 A2 A3 A4 B1 B2 B3 B4")


def test_vanished_file_is_replaced_and_times_move(tmp_path):
    schedule, db = make(tmp_path, {"A": 4, "B": 4}, hours_ahead=3)
    schedule.prepare(T0)
    db.execute("UPDATE episodes SET status='missing' WHERE path='A/3.mkv'")
    schedule.refresh(T0 + 60)
    items = schedule.between(T0, T0 + 2 * HOUR)
    assert codes(items) == "A1 A2 A4 B1 B2 B3"
    assert items[2].start == pytest.approx(T0 + 2400)


def test_a_show_that_was_away_for_a_moment_loses_nothing(tmp_path):
    schedule, db = make(tmp_path, {"A": 100, "B": 100})
    schedule.prepare(T0)
    db.execute("UPDATE episodes SET status='missing' WHERE series='B'")
    schedule.refresh(T0 + 60)
    assert codes(schedule.between(T0, T0 + 2 * HOUR)) == "A1 A2 A3 A4 A5 A6"
    assert schedule.at(T0 + 20 * HOUR) is not None
    db.execute("UPDATE episodes SET status='ok'")
    schedule.replan(T0 + 120)
    assert codes(schedule.between(T0, T0 + 4 * HOUR)) == "A1 A2 A3 A4 B1 B2 B3 B4 A5 A6 A7 A8"


def test_the_guide_before_a_vanished_file_stays(tmp_path):
    schedule, db = make(tmp_path, {"A": 9, "B": 9}, order="random")
    schedule.prepare(T0)
    before = schedule.between(T0, T0 + 24 * HOUR)
    gone = before[10]
    first = next(i for i, item in enumerate(before) if item.episode.id == gone.episode.id)
    db.execute("UPDATE episodes SET status='missing' WHERE id=?", gone.episode.id)
    schedule.refresh(T0 + 60)
    after = schedule.between(T0, T0 + 24 * HOUR)
    assert codes(after[:first]) == codes(before[:first])
    assert gone.episode.id not in {item.episode.id for item in after}
    assert after[-1].end >= T0 + 24 * HOUR


def test_names_of_shows_are_compared_loosely(tmp_path):
    db = Database(":memory:")
    for series in ("Spaced ", "T\u0326ara", "\u0103", "C"):
        add(db, series, 2)
    config = make_config(tmp_path, library={"exclude": ["spaced", "t\u0326ARA", "a\u0306"]})
    assert [s["name"] for s in Schedule(config, db, "c").shows() if s["on_air"]] == ["C"]


def test_skip(tmp_path):
    schedule, _ = make(tmp_path, {"A": 4, "B": 4})
    schedule.prepare(T0)
    current = schedule.at(T0 + 100)
    schedule.cut(current, T0 + 100, T0 + 100)
    assert codes([schedule.at(T0 + 100)]) == "A2"
    assert schedule.at(T0 + 100).start == pytest.approx(T0 + 100)
    assert codes(schedule.between(T0, T0 + 3600)) == "A1 A2 A3 A4"


def test_pause_shift_keeps_the_position(tmp_path):
    schedule, _ = make(tmp_path, {"A": 4})
    schedule.prepare(T0)
    frozen = T0 + 1500
    schedule.shift(frozen, 7000)
    item = schedule.at(frozen + 7000)
    assert codes([item]) == "A2"
    assert frozen + 7000 - item.start == pytest.approx(300)
    assert schedule.between(T0, T0 + 1)[0].start == T0  # what was aired is history


def test_changed_settings_finish_the_block_then_apply(tmp_path):
    schedule, db = make(tmp_path, {"A": 9, "B": 9, "C": 9}, hours_ahead=6)
    schedule.prepare(T0)
    changed = Schedule(make_config(tmp_path, schedule={"block_size": 2, "hours_ahead": 3}), db, "c")
    changed.prepare(T0 + 4 * 1200 + 5)  # B1 is on air
    assert codes(changed.between(T0 + 4800, T0 + 4800 + 3 * HOUR)) == "B1 B2 C1 C2 A5 A6 B3 B4 C3"


def test_orders_and_exclusions(tmp_path):
    db = Database(":memory:")
    for show in "ABCD":
        add(db, show, 1)
    config = make_config(tmp_path, schedule={"order": "manual", "manual_order": ["c", "A"], "hours_ahead": 1},
                         library={"exclude": ["b"]})
    schedule = Schedule(config, db, "c")
    schedule.prepare(T0)
    assert codes(schedule.between(T0, T0 + HOUR)) == "C1 A1 D1"

    catalogue = {name: episodes for name, episodes in Schedule(make_config(tmp_path), db, "x")._episodes().items()}
    rotation, state, aired = Rotation(catalogue, 4, "random"), {}, []
    for _ in range(80):
        episode, state = rotation.step(state)
        aired.append(episode.series)
    rounds = ["".join(aired[i:i + 4]) for i in range(0, 80, 4)]
    assert all(sorted(r) == list("ABCD") for r in rounds) and len(set(rounds)) > 1
    assert all(a != b for a, b in zip(aired, aired[1:]))


def test_empty_library(tmp_path):
    schedule, _ = make(tmp_path, {})
    schedule.prepare(T0)
    assert schedule.at(T0) is None


# --- the ident between shows ---

def with_ident(tmp_path, shows, seconds=15, db=None, **options):
    schedule, db = make(tmp_path, shows, db, **options)
    schedule.config.ident.enabled, schedule.config.ident.between = True, "shows"
    schedule.ident_seconds = seconds
    return schedule, db


def leads(schedule):
    return [(f"{i.episode.series}{i.episode.number}", i.lead) for i in schedule.between(T0, T0 + 100 * HOUR)]


def contiguous(schedule):
    items = schedule.between(T0, T0 + 100 * HOUR)
    assert all(b.start == pytest.approx(a.end, abs=1e-4) for a, b in zip(items, items[1:]))
    assert all(i.duration == pytest.approx(1200 + i.lead) for i in items)


def test_an_ident_where_the_show_changes(tmp_path):
    schedule, _ = with_ident(tmp_path, {"A": 4, "B": 4}, block_size=2, hours_ahead=2)
    schedule.prepare(T0)
    assert leads(schedule) == [("A1", 0), ("A2", 0), ("B1", 15), ("B2", 0), ("A3", 15), ("A4", 0)]
    contiguous(schedule)
    schedule.extend(T0 + 1200)                                      # continues from the show scheduled last
    assert leads(schedule)[6] == ("B3", 15)
    schedule.config.ident.between = "episodes"
    schedule.refresh(T0)
    assert [lead for _, lead in leads(schedule)] == [0] + [15] * (len(leads(schedule)) - 1)
    contiguous(schedule)


def test_no_ident_within_a_single_show(tmp_path):
    schedule, _ = with_ident(tmp_path, {"A": 3}, block_size=2)
    schedule.prepare(T0)
    assert not any(lead for _, lead in leads(schedule))


def test_an_existing_schedule_follows_the_ident(tmp_path):
    schedule, _ = with_ident(tmp_path, {"A": 4, "B": 4}, None, block_size=2, hours_ahead=2)
    schedule.prepare(T0)
    assert not any(lead for _, lead in leads(schedule))
    schedule.ident_seconds = 15
    schedule.refresh(T0)
    assert [name for name, lead in leads(schedule) if lead] == ["B1", "A3"]
    contiguous(schedule)
    schedule.ident_seconds = None                                   # after a restart, before the file is read
    schedule.refresh(T0)
    assert [name for name, lead in leads(schedule) if lead] == ["B1", "A3"]
    schedule.ident_seconds = 0
    schedule.refresh(T0)
    assert not any(lead for _, lead in leads(schedule))
    contiguous(schedule)


# --- "Reset progress" ---

def test_one_show_starts_again_and_the_others_go_on(tmp_path):
    schedule, db = make(tmp_path, {"A": 9, "B": 9, "C": 9}, block_size=2, hours_ahead=6)
    schedule.prepare(T0)
    assert codes(schedule.between(T0, T0 + 6 * HOUR)) == "A1 A2 B1 B2 C1 C2 A3 A4 B3 B4 C3 C4 A5 A6 B5 B6 C5 C6"
    now = T0 + 7 * 1200 + 60                                        # A4 is on air
    on_air = schedule.at(now)
    schedule.reset_show("B", now)
    assert schedule.at(now) == on_air
    after = "A1 A2 B1 B2 C1 C2 A3 A4 B1 B2 C3 C4 A5 A6 B3 B4 C5 C6"
    assert codes(schedule.between(T0, T0 + 6 * HOUR)) == after
    again = Schedule(schedule.config, db, "c")                      # the server was started again
    again.prepare(now)
    assert codes(again.between(T0, T0 + 6 * HOUR)) == after
    again.replan(now)
    assert codes(again.between(T0, T0 + 6 * HOUR)) == after


def test_the_show_on_air_starts_again_after_its_episode(tmp_path):
    schedule, db = make(tmp_path, {"A": 9, "B": 9}, block_size=4, hours_ahead=4)
    schedule.prepare(T0)
    now = T0 + 8 * 1200 + 60                                        # A5
    schedule.reset_show("A", now)
    assert codes(schedule.between(now, T0 + 5 * HOUR)).startswith("A5 A1 A2 A3 B5 B6 B7")
    schedule.reset_show("A", now)                                   # twice makes no difference
    assert codes(schedule.between(now, T0 + 5 * HOUR)).startswith("A5 A1 A2 A3 B5")
    # The next one vanishes: the state kept with the episode on air must know about the reset too.
    db.execute("UPDATE episodes SET status='missing' WHERE series='A' AND episode=1")
    schedule.refresh(now)
    assert codes(schedule.between(now, T0 + 5 * HOUR)).startswith("A5 A2 A3 A4 B5")


def test_a_show_with_specials_starts_again_from_season_one(tmp_path):
    schedule, db = make(tmp_path, {"A": 4, "B": 4}, block_size=1, hours_ahead=3)
    schedule.config.library.include_specials = True
    db.execute("INSERT INTO episodes(path, series, season, episode, title, sort_key, signature, duration, media,"
               " status) VALUES('A/s.mkv','A',0,90,'',?,'x',1200,'{}','ok')", json.dumps([0, 0, 90, [], ""]))
    schedule.prepare(T0)
    schedule.reset_show("A", T0 + 4 * 1200 + 60)
    assert codes(schedule.between(T0, T0 + 3 * HOUR)).startswith("A90 B1 A1 B2 A2 B3 A1 B4 A2")


def test_an_ident_before_every_episode_by_default(tmp_path):
    """Also within a block of the same show, and in a programme made before that was the default."""
    from comedylocal.config import IdentConfig
    schedule, db = with_ident(tmp_path, {"A": 6, "B": 6}, 20, block_size=4, hours_ahead=3)
    schedule.prepare(T0)
    assert [name for name, lead in leads(schedule) if lead] == ["B1", "A5"]
    schedule.config.ident.between = IdentConfig().between
    schedule.refresh(T0 + 100)                                      # what a new version does at its first start
    assert [lead for _, lead in leads(schedule)] == [0] + [20] * (len(leads(schedule)) - 1)
    contiguous(schedule)


@pytest.mark.parametrize("seconds", [5, 40])
def test_the_ident_was_replaced_by_one_of_another_length(tmp_path, seconds):
    schedule, _ = with_ident(tmp_path, {"A": 4, "B": 4}, 20, block_size=2, hours_ahead=2)
    schedule.prepare(T0)
    item = schedule.at(T0 + 2405)
    schedule.set_lead(item, seconds)
    changed = schedule.get(item.id)
    assert (changed.start, changed.duration, changed.lead) == (item.start, 1200 + seconds, seconds)
    contiguous(schedule)


def test_an_ident_that_cannot_be_played(tmp_path):
    schedule, _ = with_ident(tmp_path, {"A": 4, "B": 4}, block_size=2, hours_ahead=2)
    schedule.prepare(T0)
    item = schedule.at(T0 + 2405)
    assert item.lead == 15
    schedule.end_ident(item, item.start + 5)
    changed = schedule.get(item.id)
    assert (changed.start, changed.duration, changed.lead) == (item.start, 1205, 5)
    contiguous(schedule)


def test_a_database_from_before_the_ident(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE schedule (id INTEGER PRIMARY KEY, channel TEXT NOT NULL, start REAL NOT NULL,"
        " duration REAL NOT NULL, episode_id INTEGER NOT NULL, state_after TEXT NOT NULL);"
        "INSERT INTO schedule VALUES(1,'c',5,10,1,'{}')")
    old.close()
    for _ in range(2):
        db = Database(path)
        assert db.one("SELECT lead FROM schedule")["lead"] == 0
        db.close()


# --- prime time ---

MIDNIGHT = time.mktime((2027, 1, 15, 0, 0, 0, 0, 0, -1))      # by this computer's clock


def with_prime(tmp_path, shows, prime, db=None, **options):
    schedule, db = make(tmp_path, shows, db, **options)
    schedule.config = make_config(tmp_path, schedule=options, prime_time=prime)
    return schedule, db


def by_hour(schedule, begin, end):
    return codes(i for i in schedule.between(MIDNIGHT + begin * HOUR, MIDNIGHT + end * HOUR)
                 if i.start >= MIDNIGHT + begin * HOUR - 0.01)


EVENING = {"hours_1": "19:00-22:00", "shows_1": ["p"]}         # the names are compared loosely


def test_a_prime_time_show_is_aired_then_and_only_then(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 9, "B": 90, "P": 90}, EVENING)
    schedule.prepare(MIDNIGHT + 17 * HOUR)
    assert by_hour(schedule, 17, 19) == "A1 A2 A3 A4 B1 B2"
    assert by_hour(schedule, 19, 22) == "P1 P2 P3 P4 P5 P6 P7 P8 P9"
    assert by_hour(schedule, 22, 24) == "B3 B4 A5 A6 A7 A8"             # as if nothing had been between
    rest = schedule.between(MIDNIGHT + 22 * HOUR, MIDNIGHT + 40 * HOUR)
    assert "P" not in codes(rest)
    schedule.refresh(MIDNIGHT + 30 * HOUR)
    assert by_hour(schedule, 43, 46) == "P10 P11 P12 P13 P14 P15 P16 P17 P18"


def test_episodes_are_not_cut_for_prime_time(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING)
    schedule.prepare(MIDNIGHT + 17 * HOUR + 600)
    prime = [i for i in schedule.between(MIDNIGHT, MIDNIGHT + 30 * HOUR) if i.episode.series == "P"]
    assert prime[0].start == pytest.approx(MIDNIGHT + 19 * HOUR + 600)
    assert prime[-1].end == pytest.approx(MIDNIGHT + 22 * HOUR + 600)


def test_three_prime_times(tmp_path):
    prime = {"hours_1": "08:00-10:00", "shows_1": ["P"], "hours_2": "19:00-22:00", "shows_2": ["Q", "R"],
             "hours_3": "23:00-01:00", "shows_3": ["P"]}
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90, "Q": 90, "R": 90}, prime, block_size=2)
    schedule.prepare(MIDNIGHT + 7 * HOUR)
    assert by_hour(schedule, 7, 8) == "A1 A2 A3"
    assert by_hour(schedule, 8, 10) == "P1 P2 P3 P4 P5 P6"
    assert by_hour(schedule, 19, 22) == "Q1 Q2 R1 R2 Q3 Q4 R3 R4 Q5"    # taking turns
    assert by_hour(schedule, 23, 25) == "P7 P8 P9 P10 P11 P12"          # across midnight, where it was
    assert set(codes(schedule.between(MIDNIGHT + 10 * HOUR, MIDNIGHT + 19 * HOUR - 1))) == set("A 0123456789")


def test_prime_time_follows_when_times_move(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING)
    now = MIDNIGHT + 18 * HOUR
    schedule.prepare(now)
    assert by_hour(schedule, 18, 20) == "A1 A2 A3 P1 P2 P3"
    schedule.cut(schedule.at(now), now + 600, now + 600)                # ten minutes earlier: one more is needed
    items = schedule.between(now, MIDNIGHT + 30 * HOUR)
    assert codes(items[:6]) == "A1 A2 A3 A4 P1 P2"
    for item in items:
        assert (item.episode.series == "P") == (19 * HOUR <= item.start - MIDNIGHT < 22 * HOUR)
    for previous, following in zip(items, items[1:]):
        assert following.start == pytest.approx(previous.end, abs=1e-4)
    schedule.cut(items[4], items[4].start, items[4].start)              # nothing is lost within prime time
    assert codes(schedule.upcoming(items[3].start, 2)) == "P2 P3"


def test_skipping_into_the_time_before(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING)
    now = MIDNIGHT + 18 * HOUR
    schedule.prepare(now)
    last = schedule.at(MIDNIGHT + 18.8 * HOUR)
    assert codes([last]) == "A3"
    schedule.cut(last, last.start + 60, last.start + 60)                # P1 would begin at 18:41
    assert codes(schedule.upcoming(last.start, 2)) == "A4 P1"


def test_a_frozen_programme_uses_the_hours_of_the_clock(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING)
    frozen = MIDNIGHT + 10 * HOUR
    schedule.prepare(frozen)
    assert "P" not in codes(schedule.between(frozen, frozen + HOUR))
    schedule.delay = lambda: 9.5 * HOUR                                 # "pause" mode: it is 19:30 now
    schedule.refresh(frozen)
    assert codes(schedule.between(frozen, frozen + HOUR)) == "A1 P1 P2"
    schedule.shift(frozen, 9.5 * HOUR)
    schedule.delay = lambda: 0
    schedule.extend(frozen + 9.5 * HOUR)
    assert codes(schedule.between(frozen + 9.5 * HOUR, frozen + 10.5 * HOUR)) == "A1 P1 P2"


def test_prime_time_is_set_changed_and_removed(tmp_path):
    schedule, db = make(tmp_path, {"A": 90, "B": 90, "P": 90})
    now = MIDNIGHT + 18 * HOUR
    schedule.prepare(now)                                               # A1 is on air
    schedule.config = make_config(tmp_path, prime_time=EVENING)
    schedule.prepare(now + 60)
    assert by_hour(schedule, 18, 20) == "A1 A2 A3 P1 P2 P3"
    assert by_hour(schedule, 22, 24) == "A4 B1 B2 B3 B4 A5"
    schedule.config = make_config(tmp_path, prime_time={**EVENING, "hours_1": "20:00-22:00"})
    schedule.prepare(now + 60)
    assert by_hour(schedule, 18, 21) == "A1 A2 A3 A4 B1 B2 P1 P2 P3"
    schedule.config = make_config(tmp_path)
    schedule.prepare(MIDNIGHT + 20 * HOUR + 60)                         # P1 is on air: it ends
    assert by_hour(schedule, 20, 23) == "P1 B3 B4 P2 P3 P4 P5 A5 A6"


def test_the_channel_is_never_empty(tmp_path):
    schedule, db = with_prime(tmp_path, {"A": 90, "P": 90}, {"hours_1": "19-22", "shows_1": ["Gone"]})
    schedule.prepare(MIDNIGHT + 18 * HOUR)                              # that show does not exist
    assert by_hour(schedule, 19, 20) == "A4 P1 P2"
    everything, _ = with_prime(tmp_path, {"P": 90, "Q": 90}, {"hours_1": "19-22", "shows_1": ["P", "Q"]})
    everything.prepare(MIDNIGHT + 10 * HOUR)                            # all are in prime time
    items = everything.between(MIDNIGHT + 10 * HOUR, MIDNIGHT + 34 * HOUR)
    assert items[-1].end >= MIDNIGHT + 34 * HOUR


def test_a_prime_time_show_that_comes_back(tmp_path):
    schedule, db = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING)
    schedule.prepare(MIDNIGHT + 18 * HOUR)
    db.execute("UPDATE episodes SET status='missing' WHERE series='P'")
    schedule.refresh(MIDNIGHT + 18 * HOUR + 60)
    assert by_hour(schedule, 19, 20) == "A4 A5 A6"
    db.execute("UPDATE episodes SET status='ok'")
    schedule.refresh(MIDNIGHT + 18 * HOUR + 120)
    assert by_hour(schedule, 18, 20) == "A1 A2 A3 P1 P2 P3"


def test_idents_around_prime_time(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING)
    schedule.config.ident.between = "shows"
    schedule.ident_seconds = 20
    schedule.prepare(MIDNIGHT + 18 * HOUR)
    items = schedule.between(MIDNIGHT + 18 * HOUR, MIDNIGHT + 24 * HOUR)
    for previous, following in zip(items, items[1:]):
        assert (following.lead == 20) == (previous.episode.series != following.episode.series)


def test_a_schedule_longer_than_a_day_is_shortened(tmp_path):
    schedule, _ = make(tmp_path, {"A": 90, "B": 90})
    schedule.config.schedule.hours_ahead = 48                           # as an earlier version did
    schedule.prepare(T0)
    before = codes(schedule.between(T0, T0 + 30 * HOUR))
    schedule.config.schedule.hours_ahead = 24
    schedule.refresh(T0)
    assert schedule.at(T0 + 26 * HOUR) is None
    schedule.refresh(T0 + 6 * HOUR)
    assert codes(schedule.between(T0, T0 + 30 * HOUR)) == before        # nobody lost a place


# --- rules of single shows ---

def rule(show, per_day=0, hours=""):
    return {"show": show, "per_day": per_day, "hours": hours}


def begins(planned, show, begin=0, end=24):
    """Hours of the day at which the episodes of a show begin, rounded to the minute."""
    if isinstance(planned, Schedule):
        planned = planned.between(MIDNIGHT + begin * HOUR, MIDNIGHT + end * HOUR)
    items = [i for i in planned if i.episode.series == show and i.start < MIDNIGHT + end * HOUR - 0.01]
    return [round((i.start - MIDNIGHT) / 60) / 60 for i in items if i.start >= MIDNIGHT + begin * HOUR - 0.01]


def through(schedule, begin, end):
    """What is on air while time passes: the guide does not reach further than a day."""
    schedule.prepare(MIDNIGHT + begin * HOUR)
    aired = {}
    for hour in range(begin, end):
        schedule.extend(MIDNIGHT + hour * HOUR)
        items = schedule.between(MIDNIGHT + hour * HOUR, MIDNIGHT + (hour + 1) * HOUR)
        aired |= {i.id: i for i in items if i.start < MIDNIGHT + end * HOUR}
    return list(aired.values())


def test_one_episode_a_day_in_its_hours(tmp_path):
    schedule, _ = make(tmp_path, {"A": 400, "B": 400, "R": 9}, rules=[rule("r", 1, "20:00-22:00")])
    aired = through(schedule, 6, 72)
    assert begins(aired, "R", 6, 72) == [20, 44, 68]
    assert codes(i for i in aired if i.episode.series == "R") == "R1 R2 R3"
    # The others go on as if nothing had been between.
    others = [i for i in aired if i.episode.series != "R"]
    assert codes(others).startswith("A1 A2 A3 A4 B1 B2 B3 B4 A5 A6 A7 A8 B5")
    assert [i.episode.series for i in others] == [("A", "B")[n // 4 % 2] for n in range(len(others))]


@pytest.mark.parametrize("before, after", [(1, 10), (10, 1), (2, 40)])
def test_a_rule_changed_during_the_day_is_not_made_up_for(tmp_path, before, after):
    schedule, _ = make(tmp_path, {"A": 200, "R": 90}, rules=[rule("R", before)])
    schedule.prepare(MIDNIGHT)
    now = MIDNIGHT + 14 * HOUR
    schedule.extend(now)
    schedule.config.schedule.rules = [rule("R", after)]
    schedule.prepare(now)
    hours = begins(schedule, "R", 14.5, 24)
    assert len(hours) <= after * 10 / 24 + 1
    assert all(b - a > 0.8 * 24 / after - 0.4 for a, b in zip(hours, hours[1:]))


def test_ten_episodes_a_day_are_spread_over_the_hours(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "R": 90}, rules=[rule("R", 10, "08:00-23:00")])
    aired = through(schedule, 0, 48)
    for day in (0, 24):
        hours = begins(aired, "R", day, day + 24)
        assert len(hours) == 10 and hours[0] == day + 8 and hours[-1] < day + 23
        assert all(1 <= b - a <= 2 for a, b in zip(hours, hours[1:]))


def test_shows_without_hours_are_not_all_due_at_once(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "R": 9, "S": 9, "T": 9}, rules=[rule(show, 1) for show in "RST"])
    aired = through(schedule, 0, 48)
    for day in (0, 24):
        hours = [begins(aired, show, day, day + 24) for show in "RST"]
        assert [len(h) for h in hours] == [1, 1, 1]
        assert hours[1][0] - hours[0][0] > 6 and hours[2][0] - hours[1][0] > 6


def test_hours_across_midnight_are_one_day_of_the_show(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "R": 30}, rules=[rule("R", 3, "22:00-03:00")])
    aired = through(schedule, 12, 60)
    for night in (22, 46):
        hours = begins(aired, "R", night, night + 12)
        assert len(hours) == 3 and hours[0] == night and hours[-1] < night + 5
    assert not begins(aired, "R", 27, 46)


def test_a_show_with_only_hours_takes_turns_in_them(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "B": 200, "R": 90}, rules=[rule("R", 0, "20:00-23:00")])
    schedule.prepare(MIDNIGHT + 16 * HOUR)
    assert "R" not in codes(schedule.between(MIDNIGHT + 16 * HOUR, MIDNIGHT + 20 * HOUR - 1))
    assert by_hour(schedule, 20, 23) == "R1 R2 R3 R4 B5 B6 B7 B8 A9"
    schedule.extend(MIDNIGHT + 23 * HOUR)
    assert not begins(schedule, "R", 23, 44) and begins(schedule, "R", 44, 47)


def test_all_shows_with_the_same_hours_get_their_turn(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, **dict.fromkeys("RST", 90)},
                       rules=[rule(s, 0, "20:00-22:00") for s in "RST"])
    aired = through(schedule, 12, 72)
    assert [codes(i for i in aired if day + 20 <= (i.start - MIDNIGHT) / HOUR < day + 22) for day in (0, 24, 48)] == [
        "R1 R2 R3 R4 S1 S2", "T1 T2 T3 T4 R5 R6", "S3 S4 S5 S6 R7 R8"]


def test_short_hours_within_the_longer_ones_of_another_show(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "R": 90, "S": 90},
                       rules=[rule("R", 0, "20:00-23:00"), rule("S", 0, "20:30-21:00")])
    schedule.prepare(MIDNIGHT + 19 * HOUR)
    assert by_hour(schedule, 20, 21) == "R1 R2 S1"


def test_hours_interrupt_the_block_of_another_show(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "R": 90}, rules=[rule("R", 0, "20:00-20:30")])
    schedule.prepare(MIDNIGHT + 19 * HOUR)
    assert by_hour(schedule, 19, 22) == "A1 A2 A3 R1 R2 A4 A5 A6 A7"


def test_a_number_of_episodes_in_prime_time(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90, "Q": 90}, {"hours_1": "19:00-22:00", "shows_1": ["P", "Q"]},
                             rules=[rule("P", 1, "08:00-09:00")])            # prime time's hours count
    schedule.prepare(MIDNIGHT + 17 * HOUR)
    assert by_hour(schedule, 19, 22) == "P1 Q1 Q2 Q3 Q4 Q5 Q6 Q7 Q8"
    assert begins(schedule, "P", 17, 41) == [19]


def test_prime_time_whose_shows_have_had_their_episodes_is_filled(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90}, EVENING, rules=[rule("P", 2)])
    schedule.prepare(MIDNIGHT + 18 * HOUR)
    evening = by_hour(schedule, 18, 23).split()
    assert evening[:4] == ["A1", "A2", "A3", "P1"] and evening.count("P2") == 1
    assert [code for code in evening if code[0] == "A"] == [f"A{n}" for n in range(1, 14)]


def test_rules_give_way_to_prime_time(tmp_path):
    schedule, _ = with_prime(tmp_path, {"A": 90, "P": 90, "R": 9}, EVENING, rules=[rule("R", 1, "19:00-23:00")])
    schedule.prepare(MIDNIGHT + 17 * HOUR)
    assert begins(schedule, "R", 17, 41) == [22]


def test_rules_never_empty_the_channel(tmp_path):
    for rules in ([rule("A", 1), rule("B", 1)], [rule("A", 0, "8-9"), rule("B", 0, "9-10")],
                  [rule("A", 2, "8-9"), rule("B", 0, "9-10")]):
        schedule, _ = make(tmp_path, {"A": 90, "B": 90}, rules=rules)
        through(schedule, 0, 24)
        items = schedule.between(MIDNIGHT, MIDNIGHT + 48 * HOUR)
        assert items[-1].end >= MIDNIGHT + 47 * HOUR
        for previous, following in zip(items, items[1:]):
            assert following.start == pytest.approx(previous.end, abs=1e-3)
        assert {i.episode.series for i in items} == {"A", "B"}


def test_beyond_their_rules_the_frequent_shows_fill_the_day(tmp_path):
    schedule, _ = make(tmp_path, {"A": 90, "B": 90}, rules=[rule("A", 10), rule("B", 1)])
    through(schedule, 0, 24)
    assert len(begins(schedule, "B")) == 1


def test_rules_follow_when_times_move(tmp_path):
    schedule, _ = make(tmp_path, {"A": 90, "R": 9}, rules=[rule("R", 1, "20:00-22:00")])
    now = MIDNIGHT + 19 * HOUR
    schedule.prepare(now)
    assert by_hour(schedule, 19, 21) == "A1 A2 A3 R1 A4 A5"
    schedule.cut(schedule.at(now), now + 600, now + 600)
    assert codes(schedule.between(now, now + 2 * HOUR)) == "A1 A2 A3 A4 R1 A5 A6"
    late = next(i for i in schedule.between(now, now + 3 * HOUR) if i.episode.series == "R")
    schedule.cut(late, late.start + 60, late.start + 60)                 # skipped: it has had its episode
    assert len(begins(schedule, "R", 19, 30)) == 1


def test_a_rule_that_is_new_during_the_day_does_not_catch_up(tmp_path):
    schedule, _ = make(tmp_path, {"A": 200, "R": 90})
    now = MIDNIGHT + 18 * HOUR
    schedule.prepare(now)
    schedule.config = make_config(tmp_path, schedule={"rules": [rule("R", 10, "08:00-23:00")]})
    schedule.prepare(now + 60)
    assert codes(schedule.between(now, now + 1)) == "A1"                 # what is on air stays
    assert 3 <= len(begins(schedule, "R", 18, 24)) <= 5
    schedule.config = make_config(tmp_path)
    schedule.prepare(now + 120)
    assert [i.episode.series for i in schedule.between(now, now + 3 * HOUR)] == list("AAAARRRRA")


def test_a_guide_from_before_the_rules_stays_as_it_is(tmp_path):
    schedule, db = make(tmp_path, {"A": 90, "B": 90})
    schedule.prepare(T0)
    before = db.query("SELECT id, start, episode_id FROM schedule ORDER BY id")
    again = Schedule(make_config(tmp_path, schedule={"rules": []}), db, "c")
    again.prepare(T0 + 60)
    after = db.query("SELECT id, start, episode_id FROM schedule ORDER BY id")
    assert [tuple(row) for row in after][:len(before)] == [tuple(row) for row in before]


def test_excluded_and_missing_shows_with_rules_do_not_matter(tmp_path):
    schedule, _ = make(tmp_path, {"A": 90}, rules=[rule("Gone", 3), rule("Away", 0, "8-9")])
    schedule.prepare(T0)
    assert set(i.episode.series for i in schedule.between(T0, T0 + 5 * HOUR)) == {"A"}
