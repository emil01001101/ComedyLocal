import tomllib
from pathlib import Path

import pytest

from comedylocal import config
from conftest import make_config

ROOT = Path(__file__).parent.parent


def test_example_matches_the_defaults(tmp_path):
    data = tomllib.loads((ROOT / "comedylocal/config.example.toml").read_text(encoding="utf-8"))
    data["library"]["media_dirs"] = [str(tmp_path)]
    loaded = config.from_dict(data, tmp_path)
    default = config.Config(base_dir=tmp_path)
    default.library.media_dirs = [str(tmp_path)]
    assert loaded == default
    for section in config.SECTIONS:  # and every option is documented
        assert set(data[section]) == set(vars(getattr(default, section)))


def test_all_errors_are_reported_together(tmp_path):
    with pytest.raises(config.ConfigError) as error:
        make_config(tmp_path, channel={"mode": "vod"}, server={"port": 99999},
                    audio={"languages": ["klingon"]}, logo={"corner": "middle"})
    text = str(error.value)
    for expected in ("[channel] mode", "[server] port", "klingon", "[logo] corner"):
        assert expected in text


def test_wrong_types_and_unknown_options(tmp_path):
    with pytest.raises(config.ConfigError) as error:
        make_config(tmp_path, schedule={"block_size": "four", "colour": 1}, nonsense={})
    text = str(error.value)
    assert "block_size" in text and "colour" in text and "nonsense" in text


def test_missing_media_folder(tmp_path):
    with pytest.raises(config.ConfigError, match="folder not found"):
        make_config(tmp_path, library={"media_dirs": [str(tmp_path / "nope")]})


def test_languages_are_normalised(tmp_path):
    loaded = make_config(tmp_path, audio={"languages": ["ro", "English"]}, subtitles={"default": "RO"})
    assert loaded.audio.languages == ["ron", "eng"]
    assert loaded.subtitles.default == "ron"
    assert config.Config().subtitles.default == "none"      # off until a viewer asks for them


def test_backslash_hint(tmp_path):
    file = tmp_path / "config.toml"
    file.write_text('[library]\nmedia_dir = "D:\\Seriale"\n', encoding="utf-8")
    with pytest.raises(config.ConfigError, match="single quotes"):
        config.load(file)


def test_the_picture_is_never_larger_than_full_hd(tmp_path):
    video = config.Config().video
    assert (video.width, video.height) == (1920, 1080)
    with pytest.raises(config.ConfigError) as error:
        make_config(tmp_path, video={"width": 3840, "height": 2160})
    assert "[video] width: must be between 160 and 1920" in str(error.value)
    assert "[video] height: must be between 120 and 1080" in str(error.value)


def test_a_file_saved_by_notepad(tmp_path):
    file = tmp_path / "config.toml"
    file.write_bytes(b"\xef\xbb\xbf[library]\r\nmedia_dir = '.'\r\n")
    assert [f.resolve() for f in config.load(file).media_dirs] == [tmp_path.resolve()]


@pytest.mark.parametrize("line, expected", [
    ("media_dirs = ['one', 'two']", ["one", "two"]),
    ("media_dirs = [\n  'one',\n  'two',\n]", ["one", "two"]),
    ("media_dirs = 'one'", ["one"]),
    ("media_dir = 'one'", ["one"]),                          # a file of an earlier version
    ("media_dir = 'one'\nmedia_dirs = ['two']", ["one", "two"]),
    ("media_dir = ''\nmedia_dirs = ['two']", ["two"]),
])
def test_several_media_folders(tmp_path, line, expected):
    for name in ("one", "two", "three"):
        (tmp_path / name).mkdir()
    file = tmp_path / "config.toml"
    file.write_text(f"[library]\n{line}\n", encoding="utf-8")
    assert config.load(file).media_dirs == [tmp_path / name for name in expected]
    assert config.load(file, ["three"]).media_dirs == [tmp_path / "three"]


@pytest.mark.parametrize("folders, message", [
    ([], "set the folder"), ([""], "set the folder"), (["one", "nope"], "folder not found: .*nope"),
    (["one", "one/../one"], "listed twice"), (["one", "one/sub"], "sub is inside .*one; list only one"),
    (["one/sub", "one"], "sub is inside .*one; list only one"), ([5], "expected a list of texts"),
])
def test_wrong_media_folders(tmp_path, folders, message):
    (tmp_path / "one/sub").mkdir(parents=True)
    with pytest.raises(config.ConfigError, match=message):
        config.from_dict({"library": {"media_dirs": folders}}, tmp_path)


@pytest.mark.parametrize("content", ["[server]\nport = inf", "[server]\nport = nan", "library = 5"])
def test_nonsense_is_an_error_not_a_crash(tmp_path, content):
    file = tmp_path / "config.toml"
    file.write_text(content, encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.load(file, str(tmp_path))


@pytest.mark.parametrize("text, hours", [
    ("19:00-22:00", (1140, 1320)), ("8 - 10", (480, 600)), ("22:30–01:00", (1350, 60)), ("21-24:00", (1260, 0)),
    ("19:00", None), ("19:60-20:00", None), ("24:00-01:00", None), ("20-25", None), ("20-20", None), ("evening", None),
])
def test_hours_of_prime_time(text, hours):
    assert config.parse_hours(text) == hours


def test_prime_times_are_checked(tmp_path):
    good = make_config(tmp_path, prime_time={"hours_1": "8-10", "shows_1": ["A"], "hours_3": "22-1", "shows_3": ["B"]})
    assert good.prime_time.hours_1 == "08:00-10:00" and [slot.key for slot in good.prime_time.slots()] == ["1", "3"]
    for prime, expected in (
        ({"hours_1": "19-22"}, "shows_1: choose at least one show"),
        ({"hours_2": "late", "shows_2": ["A"]}, "hours_2: write the hours as"),
        ({"hours_1": "22-2", "shows_1": ["A"], "hours_2": "1-3", "shows_2": ["B"]}, "hours_2: overlaps with prime time 1"),
        ({"hours_1": "19-22", "shows_1": ["A"], "hours_3": "18-23", "shows_3": ["B"]}, "hours_3: overlaps"),
    ):
        with pytest.raises(config.ConfigError, match=expected):
            make_config(tmp_path, prime_time=prime)
    make_config(tmp_path, prime_time={"hours_1": "19-22", "shows_1": ["A"], "hours_2": "22-23", "shows_2": ["A"]})


def test_never_more_than_a_day_ahead(tmp_path):
    assert make_config(tmp_path, schedule={"hours_ahead": 48}).schedule.hours_ahead == 24    # older settings


def test_rules_of_single_shows(tmp_path):
    rules = make_config(tmp_path, schedule={"rules": [
        {"show": "One", "per_day": 1, "hours": "20-22"}, {"show": "Two", "per_day": 10},
        {"show": "Three", "hours": "22:00-2:00"}, {"show": "Four"}]}).schedule.rules
    assert rules == [{"show": "One", "per_day": 1, "hours": "20:00-22:00"}, {"show": "Two", "per_day": 10, "hours": ""},
                     {"show": "Three", "per_day": 0, "hours": "22:00-02:00"}]       # "Four" says nothing


@pytest.mark.parametrize("rules, expected", [
    ("One", "expected a list like"),
    ([["One", 1]], "expected a list like"),
    ([{"per_day": 1}], "number 1: show must be the name"),
    ([{"show": "One", "per_day": -1}], '"One": per_day must be a whole number up to 100'),
    ([{"show": "One", "per_day": 1.5}], "whole number"),
    ([{"show": "One", "per_day": 101}], "whole number"),
    ([{"show": "One", "per_day": True}], "per_day"),
    ([{"show": "One", "hours": "20:00-20:00"}], "write the hours as"),
    ([{"show": "One", "times": 3}], "unknown option 'times'"),
    ([{"show": "One", "per_day": 1}, {"show": "ONE", "hours": "8-9"}], "has two rules"),
])
def test_wrong_rules_are_explained(tmp_path, rules, expected):
    with pytest.raises(config.ConfigError, match=expected.replace("(", r"\(")):
        make_config(tmp_path, schedule={"rules": rules})


def test_hours_that_are_all_prime_time(tmp_path):
    prime = {"hours_1": "19-22", "shows_1": ["P"]}
    make_config(tmp_path, prime_time=prime, schedule={"rules": [
        {"show": "P", "hours": "20-21"}, {"show": "A", "hours": "20-23"}]})
    with pytest.raises(config.ConfigError, match="all its hours are prime time"):
        make_config(tmp_path, prime_time=prime, schedule={"rules": [{"show": "A", "hours": "20-21"}]})
