import asyncio
import json
from pathlib import PurePosixPath

import pytest

from comedylocal import library as library_module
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
    ("Show/Show S01E01-02 Pilot.mkv", 1, 1, "Pilot"),
    ("Show/Show S03E07 99 Problems.mkv", 3, 7, "99 Problems"),
    ("Show/Show S01E03 - 24 Hours.mkv", 1, 3, "24 Hours"),
    ("Show/Show.S01E05.The.Multi.Tool.720p.mkv", 1, 5, "The Multi Tool"),
    ("Show/Show S05E12 Dual Spires.mkv", 5, 12, "Dual Spires"),
    ("Show/Show S01E03 The Web.mkv", 1, 3, "The Web"),
    ("Show/Show.S01E08 – Ziua întâi.mkv", 1, 8, "Ziua întâi"), ("Show/Show S01E09 — The End.mkv", 1, 9, "The End"),
    ("Show/Show.S01E04.PROPER.NF.WEB.h264-GRP.mkv", 1, 4, "Episode 4"),
    ("Show/Show.S01E06.Home.Dual.Audio.1080p.mkv", 1, 6, "Home"),
    ("Show/Sezonul 3/Episodul 7.avi", 3, 7, "Episode 7"),
    ("Show/Show 1920x1080 clip.mkv", None, None, "Show 1920x1080 clip"),
    ("Show/Specials/Reunion.mkv", 0, None, "Reunion"),
    ("Demo.Show.S03.1080p.WEB/Episode 05.mkv", 3, 5, "Episode 5"),
    ("Show/Demo.Show.S04.1080p.WEB/05.mkv", 4, None, "05"),
    ("Demo Show S01-09 WEB/Episode 05.mkv", 1, 5, "Episode 5"),
    ("Demo Show S01-09 WEB/Season 2/Episode 05.mkv", 2, 5, "Episode 5"),
])
def test_episode_names(path, season, episode, title):
    parsed = naming.parse_episode(PurePosixPath(path))
    assert (parsed.season, parsed.episode, parsed.title) == (season, episode, title)


@pytest.mark.parametrize("folder, title", [
    ("Sample Show S01-09 WEB hevc-grp", "Sample Show"), ("ONE AND A HALF EXAMPLES", "One and a Half Examples"), ("Example Show", "Example Show"),
    ("One.and.a.Half.Examples.S01-S12.1080p.BluRay.x265-GRP", "One and a Half Examples"), ("Example Show (1994) Season 1-10", "Example Show"),
    ("My Show (US)", "My Show (US)"), ("My_Show_Complete_Series_720p", "My Show"), ("T.E.S.T.S01", "T.E.S.T"),
    ("Tales.of.T.E.S.T.E.R.S02.720p", "Tales of T.E.S.T.E.R"), ("[GRP] Demo [1080p]", "Demo"),
    ("XYZ", "XYZ"), ("TV EXAMPLES", "TV Examples"), ("Season 1", "Season 1"), ("42", "42"), ("1080p", "1080p"),
    ("Exemplul Meu Sezonul 3", "Exemplul Meu"), ("example show", "Example Show"), ("[x]", "[x]"), ("The Web", "The Web"),
])
def test_show_titles(folder, title):
    assert naming.show_title(folder) == title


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


@pytest.mark.parametrize("name, kind", [
    ("sample", "extra"), ("Sample-2", "extra"), ("trailer.the-show", "extra"), ("Show S01E01-trailer", "extra"),
    ("Trailer.Park.Boys.S01E01", "maybe"), ("sample-show.1x01", "maybe"), ("Trailer Park Boys S01E01", None),
])
def test_extras_by_name(name, kind):
    assert naming.extra_kind(name) == kind


def test_scan(tmp_path, tools):
    config = make_config(tmp_path)
    media = config.media_dirs[0]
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

    assert asyncio.run(library.scan()).probed == 1            # only the broken file is tried again
    first.with_suffix(".ro.srt").write_text(srt([(0, 1, "Salut!")]), encoding="utf-8")
    assert asyncio.run(library.scan()).probed == 2            # a changed subtitle counts
    (media / "B/B.1x02.avi").unlink()
    result = asyncio.run(library.scan())
    assert (result.missing, result.total) == (1, 1)


def test_unplugged_disk_keeps_the_library(tmp_path, tools):
    config = make_config(tmp_path)
    clip = make_clip(config.media_dirs[0] / "A/A.S01E01.mkv", 1.5)
    library = Library(config, Database(":memory:"), tools)
    assert asyncio.run(library.scan()).total == 1
    clip.unlink()
    assert asyncio.run(library.scan()).total == 1


def test_several_folders(tmp_path, tools, caplog):
    one, two = tmp_path / "one", tmp_path / "two"
    make_clip(one / "A/A.S01E01.mkv", 1.5)
    make_clip(one / "B/B.S01E01.mkv", 1.5)
    make_clip(two / "A/A.S01E02.mkv", 1.5)                   # a show spread over two disks
    make_clip(two / "B/B.S01E01.mkv", 3)                     # the same file name on both
    make_clip(two / "C/C.S01E01.mkv", 1.5)
    config = make_config(tmp_path, library={"media_dirs": [str(one), str(two)]})
    db = Database(":memory:")
    library = Library(config, db, tools)

    def scan():
        result = asyncio.run(library.scan())
        rows = db.query("SELECT path FROM episodes WHERE status='ok' ORDER BY path")
        return result, [row["path"] for row in rows]

    everything = ["A/A.S01E01.mkv", "A/A.S01E02.mkv", "B/B.S01E01.mkv", "C/C.S01E01.mkv"]
    result, paths = scan()
    assert (result.total, result.series, result.away, paths) == (4, 3, [], everything)
    assert library.path_of("A/A.S01E02.mkv") == two / "A/A.S01E02.mkv"
    assert library.path_of("B/B.S01E01.mkv") == one / "B/B.S01E01.mkv"       # the first one counts
    assert db.one("SELECT duration FROM episodes WHERE series='B'")["duration"] < 2

    two.rename(tmp_path / "unplugged")                       # one disk away: the other goes on
    assert library.available() and library.look() != library.scanned
    result, paths = scan()
    assert (result.away, result.missing, paths) == ([two], 2, ["A/A.S01E01.mkv", "B/B.S01E01.mkv"])
    scan()
    assert caplog.text.count("Media folder missing or empty") == 1

    (tmp_path / "unplugged").rename(two)
    result, paths = scan()
    assert (result.away, result.returned, paths) == ([], 2, everything)

    (two / "C").rename(one / "C")                            # moved to the other disk: the same show
    assert library.look() != library.scanned
    result, paths = scan()
    assert (result.probed, result.missing, paths) == (0, 0, everything)
    assert library.path_of("C/C.S01E01.mkv") == one / "C/C.S01E01.mkv"

    one.rename(tmp_path / "away1")
    two.rename(tmp_path / "away2")
    assert not library.available() and library.look() is None


def test_files_analysed_by_an_earlier_version_are_analysed_again(tmp_path, tools):
    config = make_config(tmp_path)
    make_clip(config.media_dirs[0] / "B/B.1x01.mkv", 2)
    db = Database(config.data_dir / "test.db")
    library = Library(config, db, tools)
    assert asyncio.run(library.scan()).probed == 1
    assert asyncio.run(library.scan()).probed == 0
    media = json.loads(db.one("SELECT media FROM episodes")["media"])
    del media["video"]["matrix"]
    db.execute("UPDATE episodes SET media=?", json.dumps(media))
    assert asyncio.run(library.scan()).probed == 1
    assert "matrix" in json.loads(db.one("SELECT media FROM episodes")["media"])["video"]


def test_a_file_that_could_not_be_read_once_is_tried_again(tmp_path, tools, monkeypatch, caplog):
    config = make_config(tmp_path)
    make_clip(tmp_path / "media/Show/S01E01.mkv", 2)
    library = Library(config, Database(":memory:"), tools)

    async def too_slow(tools, path):
        raise TimeoutError("no answer")

    with monkeypatch.context() as patch:
        patch.setattr(library_module, "probe", too_slow)
        for _ in range(2):
            result = asyncio.run(library.scan())
            assert (result.total, result.broken) == (0, 1)
    assert caplog.text.count("Skipping a broken file") == 1          # not again at every scan
    result = asyncio.run(library.scan())
    assert (result.total, result.broken) == (1, 0)


@pytest.mark.parametrize("name, subfolders, files, expected", [
    ("Example Show", ["Season 1", "Season 2", "Extras"], [], True),
    ("Sample Show S01-09 WEB hevc-grp", ["Sample Show.S01.1080p.WEB", "Sample Show.S02.1080p.WEB"], [], True),
    ("ONE AND A HALF EXAMPLES", ["One and a Half Examples - Season 1", "Subs"], [], True),
    ("Mr. Demo", [], ["Mr.Demo.S01E01.mkv"], True),
    ("Seriale", ["Example Show", "Sample Show S01-09 WEB hevc-grp"], [], False),
    ("Seriale", ["Example Show S01", "Example Show S02"], [], False),
    ("Seriale", ["Example Show", "Sample Show"], ["Loose.S01E01.mkv"], False),
    ("Seriale", [], [], False),
])
def test_show_folders_are_recognised(name, subfolders, files, expected):
    assert naming.is_show_folder(name, subfolders, files) is expected


def test_the_folder_of_one_show_can_be_listed(tmp_path, tools):
    old, more = tmp_path / "old", tmp_path / "more"
    make_clip(old / "Example Show/Season 1/Episode 01.mkv", 1.5)
    make_clip(old / "Example Show/Season 2/Episode 01.mkv", 1.5)
    make_clip(old / "Sample Show/Sample Show.S01.WEB/Sample Show.S01E01.mkv", 1.5)
    make_clip(old / "Not listed/Season 1/Episode 01.mkv", 1.5)
    make_clip(more / "Example Show/Season 3/Episode 01.mkv", 1.5)
    db = Database(":memory:")

    def scan(*folders):
        config = make_config(tmp_path, library={"media_dirs": [str(f) for f in folders]})
        library = Library(config, db, tools)
        result = asyncio.run(library.scan())
        rows = db.query("SELECT path, series FROM episodes WHERE status='ok' ORDER BY path")
        for row in rows:
            assert library.path_of(row["path"]).is_file()
        return result, [row["path"] for row in rows], {row["series"] for row in rows}

    result, paths, shows = scan(old / "Example Show", old / "Sample Show", more)
    assert shows == {"Example Show", "Sample Show"} and result.series == 2
    assert paths == [f"Example Show/Season {n}/Episode 01.mkv" for n in (1, 2, 3)] + [
        "Sample Show/Sample Show.S01.WEB/Sample Show.S01E01.mkv"]
    result, paths, shows = scan(old, more)                   # its parent instead: nothing is new
    assert result.probed == 1 and shows == {"Example Show", "Sample Show", "Not listed"}


def test_seasons_side_by_side_are_one_show():
    seasons = [f"The.Demo.S{n:02}.1080p.WEB.H264-GRP" for n in range(1, 11)]
    others = ["The Demo Hour", "Example Show (1994)", "Example Show (2020)", "XYZ", "Sample S01-09 WEB", "Season 1", "S02"]
    shows = naming.join_seasons(seasons + others)
    assert {shows[name] for name in seasons} == {seasons[0]}
    assert all(shows[name] == name for name in others)
    assert naming.join_seasons([*seasons, "The Demo"])[seasons[4]] == "The Demo"
    remakes = naming.join_seasons(["Demo (1994) S01", "Demo (2020) S01", "Demo (2020) Season 2"])
    assert remakes["Demo (1994) S01"] != remakes["Demo (2020) S01"] == remakes["Demo (2020) Season 2"]


def test_a_library_of_an_earlier_version_gets_its_seasons_joined(tmp_path, tools):
    media, db = tmp_path / "media", Database(":memory:")
    for season in (1, 2, 3):
        make_clip(media / f"The.Demo.S{season:02}.1080p-GRP/Episode 01.mkv", 1.5)
    make_clip(media / "Other/Other.S01E01.mkv", 1.5)
    library = Library(make_config(tmp_path, library={"media_dirs": [str(media)]}), db, tools)
    assert asyncio.run(library.scan()).series == 2
    db.execute("UPDATE episodes SET series=substr(path, 1, instr(path, '/') - 1), season=1")   # as it was
    result = asyncio.run(library.scan())
    assert (result.series, result.regrouped, result.probed) == (2, 2, 0)

    (media / "The.Demo.S01.1080p-GRP").rename(tmp_path / "away")            # the show keeps its name
    result = asyncio.run(library.scan())
    assert (result.series, result.regrouped, result.missing) == (2, 0, 1)
    rows = db.query("SELECT series, season FROM episodes WHERE status='ok' ORDER BY path")
    assert [tuple(row) for row in rows] == [
        ("Other", 1), ("The.Demo.S01.1080p-GRP", 2), ("The.Demo.S01.1080p-GRP", 3)]
