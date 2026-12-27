"""The programme guide inside the stream, read back the way a television does it."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from comedylocal.library import Episode
from comedylocal.schedule import Item
from comedylocal.stream import splicer, ts
from comedylocal.stream.eit import Guide
from conftest import make_clip, make_config
from pipeline import episode_of, play

MIDNIGHT = datetime(2026, 12, 27, tzinfo=timezone.utc).timestamp()


class Programme:
    """A schedule of equally long episodes."""

    def __init__(self, start: float, duration: float, count: int, title="Țara & 'ăsta'"):
        self.items = [
            Item(n + 1, start + n * duration, duration,
                 Episode(n, f"{n}.mkv", "Comédie", 1, n + 1, title, [], duration, {}, "ok"))
            for n in range(count)
        ]

    def at(self, moment):
        return next((i for i in self.items if i.start <= moment < i.end), None)

    def upcoming(self, moment, limit):
        return [i for i in self.items if i.start > moment][:limit]


def sections(packets: bytes, counted: bool = False) -> list[tuple[int, bytes]]:
    """(PID, section); checks the check sums, and the packet counters of a finished stream."""
    found, counters = [], {}
    unfinished: dict[int, bytes] = {}
    for at in range(0, len(packets), ts.PACKET):
        packet = packets[at:at + ts.PACKET]
        assert packet[0] == 0x47
        pid = (packet[1] & 0x1F) << 8 | packet[2]
        if pid not in (ts.PID_SDT, ts.PID_EIT, ts.PID_TDT):
            continue
        counter = packet[3] & 15
        assert not counted or counters.get(pid, counter) == counter
        counters[pid] = (counter + 1) & 15
        if packet[1] & 0x40:
            assert pid not in unfinished and packet[4] == 0
            data = packet[5:]
        else:
            data = unfinished.pop(pid) + packet[4:]
        length = ((data[1] & 15) << 8 | data[2]) + 3
        if len(data) < length:
            unfinished[pid] = data
            continue
        assert set(data[length:]) <= {0xFF}
        assert pid == ts.PID_TDT or ts.crc32(data[:length]) == 0
        found.append((pid, data[:length]))
    return found


def bcd(data: bytes) -> int:
    hours, minutes, seconds = (int(data[i:i + 1].hex()) for i in range(3))
    return hours * 3600 + minutes * 60 + seconds


def when(data: bytes) -> float:
    day = datetime(1858, 11, 17, tzinfo=timezone.utc) + timedelta(days=int.from_bytes(data[:2], "big"))
    return day.timestamp() + bcd(data[2:5])


def events(section: bytes) -> list[dict]:
    found, at = [], 14
    while at < len(section) - 4:
        size = (section[at + 10] & 15) << 8 | section[at + 11]
        short = section[at + 12:at + 12 + size]
        assert short[0] == 0x4D
        name = short[6:6 + short[5]]
        text = short[7 + short[5]:7 + short[5] + short[6 + short[5]]]
        assert name[:1] == b"\x15" and text[:1] in (b"\x15", b"")
        found.append({"id": int.from_bytes(section[at:at + 2], "big"), "start": when(section[at + 2:at + 7]),
                      "duration": bcd(section[at + 7:at + 10]), "status": section[at + 10] >> 5,
                      "language": short[2:5], "name": name[1:].decode(), "text": text[1:].decode()})
        at += 12 + size
    assert at == len(section) - 4
    return found


def tables(packets: bytes, counted: bool = False) -> dict[int, list[bytes]]:
    found: dict[int, list[bytes]] = {}
    for _, section in sections(packets, counted):
        found.setdefault(section[0], []).append(section)
    return found


def test_checksum():
    assert ts.crc32(b"123456789") == 0x0376E6E7              # the published value of CRC-32/MPEG-2


@pytest.mark.parametrize("hour", [0, 5.5, 23.9])
def test_now_next_and_the_coming_hours(hour):
    moment = MIDNIGHT + hour * 3600
    programme = Programme(moment - 600, 1500, 200)
    found = tables(Guide(programme, "ron").packets(moment))

    present, following = found[0x4E]
    assert [present[6], following[6], present[7], following[7]] == [0, 1, 1, 1]
    now, after = events(present)[0], events(following)[0]
    assert (now["id"], now["status"], now["start"], now["duration"]) == (1, 4, moment - 600, 1500)
    assert (now["name"], now["text"], now["language"]) == ("Comédie | S01E01 – Țara & 'ăsta'", "", b"ron")
    assert (after["id"], after["status"], after["start"]) == (2, 1, moment + 900)

    listed = [event for section in found[0x50] for event in events(section)]
    assert [e["id"] for e in listed] == list(range(1, len(listed) + 1))
    assert listed[-1]["start"] > moment + 23 * 3600
    # every event is in the segment of three hours its start belongs to
    for section in found[0x50]:
        assert section[7] == found[0x50][-1][6] and section[13] == 0x50
        assert section[6] // 8 == section[12] // 8
        for event in events(section):
            if event["start"] >= MIDNIGHT:
                assert (event["start"] - MIDNIGHT) // 10800 == section[6] // 8
    assert len({section[6] // 8 for section in found[0x50]}) == found[0x50][-1][6] // 8 + 1

    assert when(found[0x70][0][3:]) == int(moment)


def test_contents_get_a_new_version_only_when_they_change():
    guide = Guide(Programme(MIDNIGHT, 1000, 100), "eng")

    def versions(moment):
        return {table: {s[5] >> 1 & 31 for s in found} for table, found in tables(guide.packets(moment)).items()
                if table != 0x70}
    assert versions(MIDNIGHT + 10) == {0x4E: {0}, 0x50: {0}}
    assert versions(MIDNIGHT + 12) == {0x4E: {0}}            # the coming hours are sent less often
    assert versions(MIDNIGHT + 20) == {0x4E: {0}, 0x50: {0}}
    assert versions(MIDNIGHT + 1000) == {0x4E: {1}, 0x50: {1}}
    assert versions(MIDNIGHT + 990) == {0x4E: {2}, 0x50: {2}}     # the clock was set back


def test_very_short_episodes_and_long_titles_stay_small():
    guide = Guide(Programme(MIDNIGHT, 20, 5000, "ă" * 500), "ron")
    packets = guide.packets(MIDNIGHT + 5)
    assert len(packets) < 120_000
    found = tables(packets)
    assert max(map(len, found[0x50])) <= 4096
    # The table has no room for more in three hours: the beginning is what counts.
    listed = [event["id"] for section in found[0x50] for event in events(section)]
    assert len(listed) > 100 and listed == list(range(1, len(listed) + 1))


def test_nothing_scheduled_and_errors():
    found = tables(Guide(Programme(0, 1, 0), "ron").packets(MIDNIGHT))
    assert [events(s) for s in found[0x4E]] == [[], []] and events(found[0x50][0]) == []
    assert Guide(None, "ron").packets(MIDNIGHT) == b""        # never at the expense of the picture


def test_the_stream_stays_continuous_with_the_guide(tools, tmp_path, monkeypatch):
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media" / "Show" / "a.mkv", 10)
    episode = asyncio.run(episode_of(tools, config, clip))
    asked, original = [], splicer.Splicer.__init__

    def with_guide(self, *args):
        original(self, *args)
        guide = Guide(None, "ron")

        def packets(moment):
            if guide.schedule is None:                       # the second episode begins after four seconds
                guide.schedule = Programme(moment - 996, 1000, 50)
            asked.append(moment)
            return guide.packets(moment)
        self.guide = packets
    monkeypatch.setattr(splicer.Splicer, "__init__", with_guide)
    recorder, _ = play(tools, config, [(episode, 0, 10)])
    found = tables(recorder.bytes(), counted=True)
    now = [events(s)[0]["id"] for s in found[0x4E] if s[6] == 0]
    assert now == [1, 1, 2, 2, 2]
    assert [round(b - a, 2) for a, b in zip(asked, asked[1:])] == [2, 2, 2, 2]
    assert len(found[0x70]) == 2


def test_the_stream_announces_its_guide():
    announced = [tables(ts.Layout("C", ("ron",), (), guide=g).tables())[0x42][0][13] & 3 for g in (True, False)]
    assert announced == [3, 0]
