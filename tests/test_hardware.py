"""Raspberry Pi 4 and 5. Their real encoders and decoders cannot be tried here."""

import asyncio
from pathlib import Path

import pytest

from comedylocal import hardware
from comedylocal.config import VideoConfig
from comedylocal.ffmpeg import Tools, candidates, check_hevc_decoder
from comedylocal.stream import command
from conftest import make_config


@pytest.fixture
def pi(tmp_path, monkeypatch):
    def pretend(name: str) -> None:
        (tmp_path / "model").write_bytes(name.encode() + b"\0")
        monkeypatch.setattr(hardware, "MODEL", tmp_path / "model")
    return pretend


@pytest.mark.parametrize("name, number, preset, encoders", [
    ("Raspberry Pi 4 Model B Rev 1.5", 4, "ultrafast", ["v4l2m2m"]),
    ("Raspberry Pi 400 Rev 1.0", 4, "ultrafast", ["v4l2m2m"]),
    ("Raspberry Pi Compute Module 5 Rev 1.0", 5, "superfast", []),
    ("Raspberry Pi 5 Model B Rev 1.0", 5, "superfast", []),
    ("Raspberry Pi 3 Model B", None, "veryfast", None),
    ("Some Other Board", None, "veryfast", None),
])
def test_models(pi, name, number, preset, encoders):
    pi(name)
    assert hardware.raspberry_pi() == number
    chosen = candidates("cpu", VideoConfig())[0].options
    assert chosen[chosen.index("-preset") + 1] == preset
    assert hardware.encoders() == encoders or encoders is None and "vaapi" in hardware.encoders()


def test_a_chosen_preset_stays(pi):
    pi("Raspberry Pi 4 Model B")
    assert "medium" in candidates("cpu", VideoConfig(x264_preset="medium"))[0].options


def test_an_ordinary_computer(monkeypatch, tmp_path):
    monkeypatch.setattr(hardware, "MODEL", tmp_path / "missing")
    assert hardware.raspberry_pi() is None and hardware.model() == ""


def test_hardware_that_does_not_work_is_not_used(tools):
    assert asyncio.run(check_hevc_decoder(tools, "no-such-hardware")) == ()


def test_only_suitable_files_go_to_the_hardware(tmp_path):
    config = make_config(tmp_path)
    tools = Tools("ffmpeg", "ffprobe", hevc_hardware=("yuv420p",))
    encoder = candidates("cpu", config.video)[0]

    def hardware_used(codec: str, pixels: str) -> bool:
        media = {"video": {"index": 0, "codec": codec, "pixels": pixels, "width": 1920, "height": 1080, "fps": "25/1"}}
        args = command.build(config, tools, encoder, Path("a.mkv"), media, 0, 60, 5)
        return "-hwaccel" in args and args.index("-hwaccel") < args.index("-i")

    assert hardware_used("hevc", "yuv420p")
    assert not hardware_used("hevc", "yuv420p10le") and not hardware_used("h264", "yuv420p")
