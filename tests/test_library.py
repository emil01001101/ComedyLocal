import asyncio
import json
from pathlib import PurePosixPath

import pytest

from comedylocal import naming
from comedylocal.db import Database
from comedylocal.library import Library
from conftest import make_clip, make_config, srt


@pytest.mark.parametrize("path, season, episode, title", [
    ("Example Show/Season 01/Example.Show.S01E01.mkv", 1, 1, "Episode 1"),
    ("My Show/My.Show.1x01.mp4", 1, 1, "Episode 1"),
    ("Show/Season 1/Episode 01.mkv", 1, 1, "Episode 1"),
    ("Show/Season 2/Episode 11 - The End.mkv", 2, 11, "The End"),
    ("Show/Show.S02E03.The.One.With.1080p.WEB-DL.x264-GRP.mkv", 2, 3, "The One With"),
    ("Show/Show S01E01E02 Pilot.mkv", 1, 1, "Pilot"),
    ("Show/Sezonul 3/Episodul 7.avi", 3, 7, "Episode 7"),
    ("Show/Show 1920x1080 clip.mkv", None, None, "Show 1920x1080 clip"),
    ("Show/Specials/Reunion.mkv", 0, None, "Reunion"),
])
def test_episode_names(path, season, episode, title):
    parsed = naming.parse_episode(PurePosixPath(path))
    assert (parsed.season, parsed.episode, parsed.title) == (season, episode, title)


def test_natural_order_for_unknown_names():
    names = ["Show/Part 10.mkv", "Show/Part 2.mkv", "Show/part 1.mkv", "Show/Bonus.mkv"]
    ordered = sorted(names, key=lambda n: naming.parse_episode(PurePosixPath(n)).sort_key)
    assert ordered == ["Show/Bonus.mkv", "Show/part 1.mkv", "Show/Part 2.mkv", "Show/Part 10.mkv"]


@pytest.mark.parametrize("sub, expected", [
    ("Ep 1", (None, False)), ("Ep 1.ro", ("ron", False)), ("Ep 1.rum", ("ron", False)),
    ("Ep 1.eng.forced", ("eng", True)), ("ep 1.EN", ("eng", False)), ("Ep 1.pt-BR", ("por", False)),
    ("Ep 10", None), ("Ep 1 Part Two", None), ("Other", None),
])
def test_sidecar_names(sub, expected):
    match = naming.match_subtitle("Ep 1", sub)
    assert (match and (match.language, match.forced)) == expected


def test_scan(tmp_path, tools):
    config = make_config(tmp_path)
    media = config.media_dir
    first = make_clip(
        media / "Știri și Glume/Season 01/Show.S01E01.mkv", 2, audio=(("ron", 440), ("eng", 880), (None, 200)),
        subtitles=(("eng", [(0, 1, "Hello")]),),
    )
    first.with_suffix(".ro.srt").write_text(srt([(0, 1, "Bună")]), encoding="utf-8")
    (first.parent / "Subs").mkdir()
    (first.parent / "Subs/Show.S01E01.en.srt").write_text(srt([(0, 1, "Hi")]), encoding="utf-8")
    make_clip(media / "B/B.1x02.avi", 2, vcodec=("mpeg4",), acodec=("libmp3lame",))
    make_clip(media / "B/B.1x02.sample.avi", 2, vcodec=("mpeg4",), acodec=("libmp3lame",))
    make_clip(media / "B/Season 00/B.S00E01.mkv", 2)
    make_clip(media / "B/Trailers/clip.mkv", 2)
    make_clip(media / "B/B-trailer.mkv", 2)
    (media / "B/B.1x03.mkv").write_bytes(b"this is not a video")
    (media / "Empty").mkdir()
    db = Database(config.data_dir / "test.db")
    library = Library(config, db, tools)

    result = asyncio.run(library.scan())
    assert (result.total, result.series, result.broken) == (2, 2, 1)
    row = db.one("SELECT * FROM episodes WHERE path LIKE '%S01E01%'")
    assert row["duration"] == pytest.approx(2, abs=0.1)
    info = json.loads(row["media"])
    assert [a["language"] for a in info["audio"]] == ["ron", "eng", None]
    assert info["subtitles"][0]["language"] == "eng" and info["subtitles"][0]["kind"] == "text"
    assert {s["file"]: s["language"] for s in info["sidecars"]} == {
        "Show.S01E01.ro.srt": "ron", "Subs/Show.S01E01.en.srt": "eng",
    }

    assert asyncio.run(library.scan()).probed == 0            # nothing changed
    first.with_suffix(".ro.srt").write_text(srt([(0, 1, "Salut!")]), encoding="utf-8")
    assert asyncio.run(library.scan()).probed == 1            # a changed subtitle counts
    (media / "B/B.1x02.avi").unlink()
    result = asyncio.run(library.scan())
    assert (result.missing, result.total) == (1, 1)


def test_unplugged_disk_keeps_the_library(tmp_path, tools):
    config = make_config(tmp_path)
    clip = make_clip(config.media_dir / "A/A.S01E01.mkv", 1.5)
    library = Library(config, Database(":memory:"), tools)
    assert asyncio.run(library.scan()).total == 1
    clip.unlink()
    assert asyncio.run(library.scan()).total == 1
