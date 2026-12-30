"""The window of the app. It runs on every system that has Qt, without a screen."""

import os
import time

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("tomlkit")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from comedylocal.desktop import changes, pages, places, status, theme  # noqa: E402
from comedylocal.desktop.backend import Backend, BackendError, Cancelled  # noqa: E402
from comedylocal.desktop.window import Window  # noqa: E402


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("COMEDYLOCAL_HOME", str(tmp_path / "home"))
    (tmp_path / "media").mkdir()
    places.state_dir().mkdir(parents=True)
    changes.write(places.config_file(), f"# mine\n[library]\nmedia_dirs = ['{tmp_path / 'media'}']\n[server]\nport = 1\n")
    window = Window(Backend(), QSettings(str(tmp_path / "app.ini"), QSettings.Format.IniFormat))
    window.show()
    until(app, lambda: window.snapshot)
    yield window
    window.timer.stop()
    window.work.close()
    window.deleteLater()


def until(app, condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it never happened"
        app.processEvents()
        time.sleep(0.005)


def test_a_change_is_saved_and_only_that(app, window):
    assert window.request() == {} and window.bar.isHidden()
    window.editors["channel", "name"].control.setText("Living room")
    window.editors["channel", "idle_timeout"].control.setValue(5)
    window.editors["windows", "automatic"].control.setChecked(False)
    assert not window.bar.isHidden() and window.save_button.text() == "Save"
    assert window.request() == {"config": {"channel": {"name": "Living room", "idle_timeout": 300}},
                                "windows": {"automatic": False}}
    window.save()
    until(app, lambda: not window.busy)
    text = changes.read(places.config_file())
    assert text.startswith("# mine") and 'name = "Living room"' in text and "idle_timeout = 300" in text
    assert "size" not in text and places.windows_settings()["automatic"] is False
    assert window.request() == {} and window.bar.isHidden()


def test_discard(window):
    window.editors["server", "port"].control.setValue(8000)
    window.discard.click()
    assert window.editors["server", "port"].value() == 1 and window.bar.isHidden()


def test_a_number_counts_while_it_is_typed(window):
    port = window.editors["server", "port"].control
    port.lineEdit().selectAll()
    port.lineEdit().insert("8400")
    assert window.request() == {"config": {"server": {"port": 8400}}}


def test_a_wrong_value_is_shown_at_its_field_and_not_saved(app, window):
    before = changes.read(places.config_file())
    window.editors["logo", "file"].control.setText("missing.png")
    window._changed()
    window.save()
    assert not window.busy and changes.read(places.config_file()) == before
    assert not window.editors["logo", "file"].problem.isHidden()
    assert window.names[window.menu.currentRow()] == "channel"
    window.editors["logo", "file"].control.setText("")
    window.folders.add("/not here")
    window.save()
    assert "not here" in window.folders.problem.text() and window.names[window.menu.currentRow()] == "folders"


def test_what_windows_refuses(app, window, monkeypatch):
    def refuse(exc):
        def apply(_request):
            raise exc
        monkeypatch.setattr(window.backend, "apply", apply)
        window.editors["server", "port"].control.setValue(8000)
        window.save()
        until(app, lambda: not window.busy)
        assert window.request() and window.save_button.isEnabled()        # nothing typed is lost
    refuse(Cancelled("Nothing was changed"))
    assert window.toast.text() == "Nothing was changed" and window.notice.isHidden()
    refuse(BackendError("netsh.exe failed: no"))
    assert "netsh.exe" in window.notice_text.text() and not window.notice.isHidden()


def test_a_running_channel_is_restarted(app, window):
    window.control("start")
    until(app, lambda: not window.busy and window.snapshot.service == "running")
    window.editors["server", "port"].control.setValue(2)
    assert window.save_button.text() == "Save and restart"
    asked = []
    window.backend.apply = lambda request: asked.append(request) or []
    window.save()
    until(app, lambda: not window.busy)
    assert asked[0]["start"] is True


def test_the_first_folder_starts_the_channel(app, window, tmp_path):
    changes.write(places.config_file(), "[library]\nmedia_dirs = []\n")
    window.load()
    window.look()
    until(app, lambda: not window._looking)
    assert window.snapshot.mood == status.SETUP and window.notice.isHidden()
    window.folders.add(str(tmp_path / "media"))
    assert window.save_button.text() == "Save and start"
    window.save()
    until(app, lambda: not window.busy and not window._looking)
    assert window.backend.state() == "running"


def test_a_network_folder_asks_for_its_account_once(app, window, monkeypatch):
    asked = []

    class SignIn:
        def __init__(self, _parent, server, user):
            asked.append((server, user))
            self.user = self.password = type("Field", (), {"text": lambda _: "me"})()

        def exec(self):
            return True

    monkeypatch.setattr(pages, "SignIn", SignIn)
    window.folders.add("\\\\NAS\\tv\\Series")
    window.folders.add("\\\\nas\\tv\\More")
    window.folders.add("\\\\NAS\\tv\\series")                             # the same one again
    assert asked == [("nas", "")] and len(window.folders.rows.values) == 3
    assert window.request()["shares"] == {"nas": {"user": "me", "secret": ""}}


def test_new_colours_keep_what_was_typed(window):
    window.editors["server", "port"].control.setValue(8000)
    window.show_page("server")
    window.new_colours()
    assert window.request() == {"config": {"server": {"port": 8000}}}
    assert window.names[window.menu.currentRow()] == "server" and not window.bar.isHidden()
