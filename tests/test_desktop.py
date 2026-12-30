"""The parts of the Windows version that work the same everywhere: its settings, its texts and how
the service runs the channel. The service itself and the installation need Windows."""

import json
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import ModuleType

import pytest

from comedylocal import config
from comedylocal.desktop import places, status
from comedylocal.desktop.runner import FAILED, NEEDS_CORRECTION, STOPPED, Runner

EXAMPLE = Path(config.__file__).with_name("config.example.toml")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("COMEDYLOCAL_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("comedylocal.desktop.runner.set_up_logging", lambda: None)
    places.state_dir().mkdir(parents=True)
    return places.home()


def write(home: Path, **sections) -> Path:
    lines = []
    for section, values in sections.items():
        lines += [f"[{section}]", *(f"{key} = {json.dumps(value)}" for key, value in values.items())]
    places.config_file().write_text("\n".join(lines), encoding="utf-8")
    return places.config_file()


# --- places ----------------------------------------------------------------------------------

def test_the_identity_of_a_service():
    assert places.service_sid("TrustedInstaller") == (          # documented by Microsoft
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464")


def test_windows_settings_survive_a_damaged_file(home):
    usual = {"firewall": "private", "automatic": True, "servers": {}, "applied": None}
    assert places.windows_settings() == usual
    for damaged in ("", "[1]", "nothing"):
        places.windows_file().write_text(damaged)
        assert places.windows_settings() == usual
    places.windows_file().write_text('{"automatic": false, "other": 1}')
    assert places.windows_settings() == usual | {"automatic": False}


def test_a_port_or_folder_added_by_hand_is_noticed(home):
    config_ = config.Config()
    config_.library.media_dirs = ["/a"]
    assert not places.unapplied(config_)                      # nothing is known yet
    places.windows_file().write_text(json.dumps({"applied": places.applied(config_)}))
    assert not places.unapplied(config_)
    config_.library.media_dirs = ["/a", "/b"]
    assert places.unapplied(config_)
    config_.library.media_dirs, config_.server.port = [], 8400
    assert places.unapplied(config_)


# --- config.toml -----------------------------------------------------------------------------

@pytest.fixture
def changes():
    pytest.importorskip("tomlkit")
    from comedylocal.desktop import changes
    return changes


def test_a_change_keeps_everything_else(changes, tmp_path):
    text = EXAMPLE.read_text(encoding="utf-8")
    media = tmp_path / "It's here"
    media.mkdir()
    edited = changes.edit(text, {"library": {"media_dirs": [str(media)]}, "server": {"port": 9000}})
    comments = [line for line in text.splitlines() if line.startswith("#")]
    assert [line for line in edited.splitlines() if line.startswith("#")] == comments
    settings, problems = changes.values(edited, tmp_path)
    assert (settings.server.port, settings.library.media_dirs, problems) == (9000, [str(media)], [])
    assert changes.edit(edited, {}) == edited


@pytest.mark.parametrize("folder", (r"D:\Series", r"\\server\share\Series", r"D:\It's \new", "D:\\Seriale și filme"))
def test_windows_paths(changes, tmp_path, folder):
    text = changes.edit("", {"library": {"media_dirs": [folder]}, "logo": {"file": folder}})
    data = config.tomllib.loads(text)
    assert data["library"]["media_dirs"] == [folder] and data["logo"]["file"] == folder


def test_the_older_name_of_the_folders_is_replaced(changes):
    text = changes.edit("[library]\nmedia_dir = '/old'\n", {"library": {"media_dirs": ["/new"]}})
    assert config.tomllib.loads(text) == {"library": {"media_dirs": ["/new"]}}


def test_a_wrong_file_shows_what_can_be_read(changes, tmp_path):
    text = f"[library]\nmedia_dirs = ['{tmp_path}']\n[channel]\nname = 'Mine'\n[video]\nfps = 'x'\n"
    settings, problems = changes.values(text, tmp_path)
    assert settings.channel.name == "Mine" and settings.library.media_dirs == [str(tmp_path)]
    assert [problem.split(":")[0] for problem in problems] == ["[video] fps"]
    assert settings.video.fps == config.Config().video.fps
    _, problems = changes.values("[library\n", tmp_path)
    assert "not valid" in problems[0]


def test_a_broken_file_is_not_changed(changes):
    with pytest.raises(config.ConfigError, match="not valid.*line 2"):
        changes.edit("[server]\noops oops\n", {"server": {"port": 1}})


@pytest.mark.parametrize("mine, there, result", (
    (["a", "c"], ["a"], ["a", "c"]),
    (["a", "c"], ["a", "b"], ["a", "b", "c"]),                # both added one
    ([], ["a", "b"], ["b"]),                                  # removed here, added there
    (["a", "c"], [], ["c"]),
    (["a", "b"], ["a", "b"], ["a", "b"]),
))
def test_two_people_change_the_folders(changes, mine, there, result):
    assert changes.merge(["a"], mine, there) == result


def test_writing_keeps_the_file_before(changes, tmp_path):
    file = tmp_path / "config.toml"
    changes.write(file, "one")
    changes.write(file, "două")
    assert changes.read(file) == "două" and (tmp_path / "config.toml.bak").read_text() == "one"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["config.toml", "config.toml.bak"]


# --- the form --------------------------------------------------------------------------------

def test_every_field_belongs_to_a_setting_and_comes_back_as_it_was(changes, tmp_path):
    from comedylocal.desktop import form
    shown = form.read(config.Config(), places.windows_settings())
    assert shown.keys() == form.FIELDS.keys()
    for name, field in form.FIELDS.items():
        if field.kind == form.NUMBER:
            assert field.low <= shown[name] <= field.high, name
        elif field.kind == form.CHOICE:
            assert shown[name] in [value for value, _ in field.choices], name
    wanted, windows = form.changes(shown)
    assert windows.keys() == {"firewall", "automatic"}
    settings, problems = changes.values(
        changes.edit(EXAMPLE.read_text(encoding="utf-8"), wanted | {"library": {
            **wanted["library"], "media_dirs": [str(tmp_path)]}}), tmp_path)
    assert not problems
    usual = config.Config()
    for section in wanted:
        for key in wanted[section]:
            assert getattr(getattr(settings, section), key) == getattr(getattr(usual, section), key), (section, key)


def test_every_choice_is_accepted(changes, tmp_path):
    from comedylocal.desktop import form
    for (section, key), field in form.FIELDS.items():
        if section == form.WINDOWS or field.kind not in (form.CHOICE, form.NUMBER):
            continue
        tried = [value for value, _ in field.choices[:8]] if field.kind == form.CHOICE else [field.low, field.high]
        for value in tried:
            wanted, _ = form.changes({(section, key): value})
            if (section, key) == ("subtitles", "default") and value != "none":
                wanted["subtitles"]["languages"] = [value]
            wanted["library"] = {**wanted.get("library", {}), "media_dirs": [str(tmp_path)]}
            assert not changes.check(changes.edit("", wanted), tmp_path), (section, key, value)


def test_problems_are_shown_at_their_field():
    from comedylocal.desktop import form
    assert form.field_of("[server] port: must be between 1 and 65535") == ("server", "port")
    assert form.field_of("[video] width/height: must be even numbers") == ("video", "size")
    assert form.field_of("[library] media_dirs: folder not found: D:\\x") == ("library", "media_dirs")
    assert form.field_of("config.toml is not valid: x") is None
    assert form.in_words("[server] port: is wrong") == "Port: is wrong"


# --- the state in words ----------------------------------------------------------------------

def answer(now=True, scanning=False, viewers=0):
    return {"now": {"title": ""} if now else None, "library": {"scanning": scanning}, "viewers": {"total": viewers}}


@pytest.mark.parametrize("look, headline, start, stop", (
    (status.Snapshot("missing"), "Not installed", False, False),
    (status.Snapshot("stopped", folders=0, problem="no folders"), "Add your folders", False, False),
    (status.Snapshot("stopped"), "Off", True, False),
    (status.Snapshot("stopped", problem="[server] port: wrong"), "Cannot start", True, False),
    (status.Snapshot("starting"), "Starting", False, True),
    (status.Snapshot("running"), "Starting", False, True),
    (status.Snapshot("running", answer(now=False, scanning=True)), "Starting", False, True),
    (status.Snapshot("running", answer(now=False)), "Running, nothing to show", False, True),
    (status.Snapshot("running", answer(viewers=2)), "On air", False, True),
    (status.Snapshot("stopping"), "Stopping", False, False),
))
def test_the_state_at_a_glance(look, headline, start, stop):
    assert (look.headline, look.can_start, look.can_stop) == (headline, start, stop) and look.detail


def test_only_an_unexpected_stop_is_worth_a_notification():
    on, off = status.Snapshot("running"), status.Snapshot("stopped")
    assert status.unexpected_stop(on, off, False)
    assert not status.unexpected_stop(on, off, True) and not status.unexpected_stop(None, off, False)
    assert not status.unexpected_stop(off, off, False)


# --- network folders -------------------------------------------------------------------------

def test_shares_and_their_passwords(home, monkeypatch):
    if sys.platform != "win32":
        for name in ("pywintypes", "win32crypt", "win32wnet"):
            monkeypatch.setitem(sys.modules, name, ModuleType(name))
    from comedylocal.desktop import shares
    assert shares.share_of(r"\\NAS\tv\Series\One") == r"\\NAS\tv" and shares.server_of(r"\\NAS\tv\Series") == "nas"
    assert shares.share_of("//NAS/tv/Series") == r"\\NAS\tv"
    for local in (r"D:\Series", r"\\?\D:\Series", r"\\server", "", "/media/tv"):
        assert shares.share_of(local) is None and shares.server_of(local) is None
    assert shares.save({"NAS": {"user": "me", "secret": "x"}, "other": {"user": "you", "secret": "y"}}) == {
        "nas": "me", "other": "you"}
    assert shares.save({"nas": None}) == {"other": "you"} and shares.load() == {"other": {"user": "you", "secret": "y"}}


# --- the channel as a service ----------------------------------------------------------------

def test_wrong_settings_are_explained_and_not_tried_again(home):
    connected = []
    write(home, library={"media_dirs": ["/not here"]}, server={"port": "x"})
    assert Runner(places.config_file(), connected.append).run() == NEEDS_CORRECTION
    assert "[server] port" in places.problem_file().read_text(encoding="utf-8")
    assert connected == [["/not here"]]                       # network folders come first


def test_stopping_does_not_wait_for_a_silent_server(home):
    write(home, library={"media_dirs": ["/not here"]})
    asked, over = threading.Event(), threading.Event()
    runner = Runner(places.config_file(), lambda _: (asked.set(), over.wait(20)))
    codes = []
    thread = threading.Thread(target=lambda: codes.append(runner.run()))
    thread.start()
    assert asked.wait(5)
    runner.stop()
    thread.join(5)
    over.set()
    assert codes == [STOPPED]


def test_a_failure_is_tried_again(home, monkeypatch):
    def broken(_):
        raise RuntimeError("no")
    monkeypatch.setattr("comedylocal.desktop.runner.load", broken)
    assert Runner(places.config_file()).run() == FAILED
    assert places.problem_file().exists()


@pytest.mark.parametrize("early", (False, True))
def test_run_until_told_to_stop(home, tmp_path, early):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    media = tmp_path / "media"
    media.mkdir()
    write(home, library={"media_dirs": [str(media)]}, server={"host": "127.0.0.1", "port": port},
          channel={"name": "As a service"}, video={"encoder": "cpu"})
    places.problem_file().write_text("from the last time")
    runner, codes = Runner(places.config_file()), []
    if early:
        runner.stop()
    thread = threading.Thread(target=lambda: codes.append(runner.run()))
    thread.start()
    name, end = "", time.monotonic() + 30
    while not early and not name and time.monotonic() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as said:
                name = json.load(said)["channel"]["name"]
        except OSError:
            time.sleep(0.1)
    runner.stop()
    thread.join(20)
    assert codes == [STOPPED]
    if not early:
        assert name == "As a service" and not places.problem_file().exists()
        assert (places.state_dir() / "comedylocal.log").exists()
