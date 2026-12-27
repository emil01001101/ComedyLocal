"""Episode changes without interruption, tracks, subtitle sync, logo, HLS pieces."""

import asyncio
import re
import subprocess

import pytest
from PIL import Image

from comedylocal.ffmpeg import choose_encoder
from comedylocal.stream import command, ts
from comedylocal.stream.splicer import FIRST_BASE, Splicer
from conftest import ffmpeg, make_clip, make_config
from pipeline import episode_of, ffprobe, packets, play

START = FIRST_BASE / ts.CLOCK


@pytest.fixture(scope="module")
def spliced(tools, tmp_path_factory):
    """Three very different episodes; the first one is joined in the middle."""
    folder = tmp_path_factory.mktemp("splice")
    config = make_config(folder)
    show = folder / "media" / "Show"
    clips = [
        make_clip(show / "a.mkv", 6, audio=[("rum", 440), ("eng", 880)], subtitles=[
            ("rum", [(1, 2.4, "Țânțar"), (3, 5, "Știință")]), ("eng", [(3, 4, "Science")]),
        ]),
        # one audio track without a language, no subtitles, other size and frame rate
        make_clip(show / "b.mp4", 5, size="720x576", fps="30000/1001", audio=[(None, 300)]),
        make_clip(show / "c.avi", 4, size="640x272", fps="24000/1001", vcodec=("mpeg4",),
                  acodec=("libmp3lame",), audio=[("eng", 600)]),
    ]

    async def analyse():
        return [await episode_of(tools, config, clip) for clip in clips]

    a, b, c = asyncio.run(analyse())
    recorder, runs = play(tools, config, [(a, 2, 4), (b, 0, 5), (c, 0, 4)])
    file = folder / "out.ts"
    file.write_bytes(recorder.bytes())
    return file, recorder, runs


def test_tracks_never_change(spliced):
    streams = ffprobe(spliced[0], "-show_streams")["streams"]
    assert [(s["codec_name"], s.get("tags", {}).get("language")) for s in streams] == [
        ("h264", None), ("aac", "ron"), ("aac", "eng"), ("dvb_subtitle", "ron"), ("dvb_subtitle", "eng"),
    ]
    tables = {}
    data = spliced[1].bytes()
    for at in range(0, len(data), ts.PACKET):
        packet = data[at:at + ts.PACKET]
        pid = (packet[1] & 0x1F) << 8 | packet[2]
        if pid in (ts.PID_PAT, ts.PID_PMT, ts.PID_SDT):
            tables.setdefault(pid, set()).add(packet[4:])
    assert all(len(versions) == 1 for versions in tables.values()) and len(tables) == 3


def test_video_timestamps_are_perfectly_regular(spliced):
    video = packets(spliced[0], "v")
    assert len(video) == 13 * 25
    decode = [int(p["dts"]) for p in video]
    assert {b - a for a, b in zip(decode, decode[1:])} == {3600}
    shown = sorted(int(p["pts"]) for p in video)
    assert {b - a for a, b in zip(shown, shown[1:])} == {3600}
    assert shown[0] == FIRST_BASE


@pytest.mark.parametrize("track", ["a:0", "a:1"])
def test_audio_timestamps_are_perfectly_regular(spliced, track):
    times = [int(p["pts"]) for p in packets(spliced[0], track)]
    assert {b - a for a, b in zip(times, times[1:])} == {1920}
    assert times[0] / ts.CLOCK == pytest.approx(START, abs=0.012)
    assert times[-1] / ts.CLOCK == pytest.approx(START + 13, abs=0.06)


def test_complete_silence_is_as_regular_as_sound(tools, tmp_path):
    """FFmpeg puts many tiny silent frames in one packet; at a joint they must be separate."""
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media" / "Show" / "a.mkv", 3, audio=[])
    episode = asyncio.run(episode_of(tools, config, clip))
    recorder, _ = play(tools, config, [(episode, 0, 3), (episode, 0, 3), (episode, 1, 2)])
    data, layout = recorder.bytes(), recorder.packager.layout
    for index in range(2):
        times = [pts for pts, _ in ts.read_pes(data, layout.audio_pid(index))]
        assert {b - a for a, b in zip(times, times[1:])} == {1920}
        assert (times[-1] - times[0]) / ts.CLOCK == pytest.approx(8, abs=0.06)
    file = tmp_path / "out.ts"
    file.write_bytes(data)
    ffmpeg("-xerror", "-i", file, "-map", "0:v", "-map", "0:a", "-f", "null", "-")


def test_packet_counters_and_clock(spliced):
    data, counters, clocks = spliced[1].bytes(), {}, []
    for at in range(0, len(data), ts.PACKET):
        packet = data[at:at + ts.PACKET]
        assert packet[0] == 0x47
        pid, counter = (packet[1] & 0x1F) << 8 | packet[2], packet[3] & 15
        if packet[3] & 0x10:
            if pid in counters:
                assert counter == (counters[pid] + 1) & 15, hex(pid)
            counters[pid] = counter
        if packet[3] & 0x20 and packet[4] and packet[5] & 0x10:
            assert pid == ts.PID_VIDEO
            assert not packet[5] & 0x80                 # no "discontinuity" flag anywhere
            clocks.append(int.from_bytes(packet[6:10], "big") << 1 | packet[10] >> 7)
    steps = [b - a for a, b in zip(clocks, clocks[1:])]
    assert min(steps) >= 0 and max(steps) <= 9000       # PCR at least every 100 ms


def test_decoder_sees_one_uninterrupted_stream(spliced):
    result = subprocess.run(
        ["ffmpeg", "-v", "warning", "-i", spliced[0], "-map", "0:v", "-map", "0:a", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0 and result.stderr.strip() == ""


def loudest(file, track, start):
    """The frequency heard at a given moment."""
    import array
    import math
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", file, "-map", f"0:a:{track}", "-af",
         f"atrim={start}:{start + 0.5},asetpts=PTS-STARTPTS", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
        capture_output=True, check=True,
    ).stdout
    samples = array.array("f", out)
    assert len(samples) > 3000

    def power(frequency):
        step = 2 * math.pi * frequency / 8000
        return abs(complex(
            sum(v * math.cos(step * i) for i, v in enumerate(samples)),
            sum(v * math.sin(step * i) for i, v in enumerate(samples))))

    levels = {f: power(f) for f in (300, 440, 600, 880)}
    best = max(levels, key=levels.get)
    assert levels[best] > 50                            # really audible
    return best


def test_languages_are_in_their_slots_and_never_silent(spliced):
    file = spliced[0]
    assert (loudest(file, 0, 1), loudest(file, 1, 1)) == (440, 880)
    assert (loudest(file, 0, 6), loudest(file, 1, 6)) == (300, 300)     # single track: in both slots
    assert (loudest(file, 0, 11), loudest(file, 1, 11)) == (600, 600)


def displayed(file, track):
    """Show time, end time, show time... of the subtitles, as a real decoder sees them."""
    frames = ffprobe(file, "-select_streams", f"s:{track}", "-show_frames")
    result, current = [], None
    for frame in frames.get("frames", []):
        moment = float(frame["pts_time"]) - START
        if current is not None:
            result += [round(current, 2), round(moment, 2)]
            current = None
        if frame["num_rects"]:
            current = moment
    return result


def test_subtitles_are_in_sync_when_joining_mid_episode(spliced):
    # Joined at second 2: the first text (1-2.4) is on screen at once, "Știință" (3-5) at 1-3.
    assert displayed(spliced[0], 0) == pytest.approx([0, 0.4, 1, 3], abs=0.03)
    assert displayed(spliced[0], 1) == pytest.approx([1, 2], abs=0.03)


def test_late_subtitles_join_in(tools, tmp_path):
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media/Show/a.mkv", 5, audio=(), subtitles=[
        ("ron", [(0.2, 3, "Unu"), (4, 4.5, "Doi")]),
    ])
    episode = asyncio.run(episode_of(tools, config, clip))
    recorder, _ = play(tools, config, [(episode, 0, 5)], late_subtitles=True)
    file = tmp_path / "out.ts"
    file.write_bytes(recorder.bytes())
    first, *others = displayed(file, 0)
    assert 0.9 < first < 3
    assert others == pytest.approx([3, 4, 4.5], abs=0.03)


def frame_at(file, seconds, target, *extra):
    ffmpeg("-i", file, *extra, "-ss", seconds, "-frames:v", 1, target)
    with Image.open(target) as picture:
        return picture.convert("RGB")


def test_subtitle_picture_is_white_text_at_the_bottom(spliced, tmp_path):
    def look(seconds):
        return frame_at(spliced[0], seconds, tmp_path / f"{seconds}.png", "-filter_complex",
                        "[0:s:0]scale=640:360[s];[0:v][s]overlay")
    white = [(x, y) for x in range(640) for y in range(360) if min(look_pixels[x, y]) > 200] \
        if (look_pixels := look(2).load()) else []
    assert len(white) > 100
    assert min(y for _, y in white) > 300 and max(y for _, y in white) < 350
    centre = (min(x for x, _ in white) + max(x for x, _ in white)) / 2
    assert centre == pytest.approx(320, abs=6)
    empty = look(3.6).load()
    assert not any(min(empty[x, y]) > 200 for x in range(640) for y in range(300, 360))


@pytest.mark.parametrize("corner", ["top-right", "top-left", "bottom-right", "bottom-left"])
def test_logo_is_in_the_chosen_corner_even_on_4_3(tools, tmp_path, corner):
    Image.new("RGBA", (200, 100), (255, 0, 0, 255)).save(tmp_path / "logo.png")
    config = make_config(tmp_path, logo={
        "enabled": True, "file": "logo.png", "corner": corner, "size_percent": 10, "opacity": 0.5, "margin": 20,
    })
    clip = make_clip(tmp_path / "media/Show/a.mp4", 2, size="320x240", color="white", audio=())
    episode = asyncio.run(episode_of(tools, config, clip))
    recorder, _ = play(tools, config, [(episode, 0, 1)])
    (tmp_path / "out.ts").write_bytes(recorder.bytes())
    picture = frame_at(tmp_path / "out.ts", 0.5, tmp_path / "frame.png")
    assert picture.size == (640, 360)
    centres = {"top-left": (52, 36), "top-right": (588, 36), "bottom-left": (52, 324), "bottom-right": (588, 324)}
    for name, place in centres.items():
        red, green, _ = picture.getpixel(place)
        if name == corner:
            assert 100 < red < 160 and green < 30       # half-transparent red on the black bar
        else:
            assert red < 30                             # just the black bar
    assert min(picture.getpixel((320, 180))) > 225      # 4:3 picture, centred
    assert picture.getpixel((60, 180))[0] < 30


def test_hls_segments(spliced, tmp_path):
    _, recorder, runs = spliced
    packager = recorder.packager
    segments = list(packager.segments)
    assert sum(s.duration for s in segments) == pytest.approx(segments[-1].end / ts.CLOCK - START)
    assert all(0 < s.duration <= 2.1 for s in segments)
    assert all(a.end == b.start for a, b in zip(segments, segments[1:]))
    playlist = packager.playlist("video", "ts", "tok")
    assert len(re.findall(r"^video-\d+\.ts\?s=tok$", playlist, re.M)) == len(segments)
    # each piece of video and of audio is playable by itself
    file = tmp_path / "v.ts"
    file.write_bytes(bytes(segments[2].video))
    assert len(packets(file, "v")) == round(segments[2].duration * 25)
    file = tmp_path / "a.aac"
    file.write_bytes(packager.audio_segment(segments[0], "eng"))
    probe = ffprobe(file, "-show_streams", "-show_format")
    assert probe["streams"][0]["codec_name"] == "aac"
    assert file.read_bytes()[:3] == b"ID3"
    # the text is found in the segments where it is on screen, always with the same times
    texts = [packager.subtitle_segment(s, "ron") for s in segments]
    assert "Țânțar" in texts[0] and "Știință" in texts[0] and "Știință" in texts[1]
    assert "-->" not in "".join(texts[2:])
    origin = int(re.search(r"MPEGTS:(\d+)", texts[0])[1])
    assert origin == runs[0].base - 2 * ts.CLOCK


def test_audio_choice():
    def track(position, language, default=False, commentary=False):
        return {"position": position, "language": language, "default": default, "commentary": commentary}

    choose = lambda *tracks: command.choose_audio({"audio": list(tracks)}, ["ron", "eng"], "eng")  # noqa: E731
    assert choose(track(0, "eng", True), track(1, "ron")) == [1, 0]
    assert choose(track(0, "eng", True)) == [0, 0]
    assert choose(track(0, None, True), track(1, "ron")) == [1, 0]
    assert choose(track(0, "eng", commentary=True), track(1, "eng"), track(2, "fra", True)) == [2, 1]
    assert choose() == [None, None]


def test_many_languages_still_make_valid_tables(tmp_path):
    codes = ("ron", "eng", "fra", "deu", "spa", "ita", "por", "nld")
    tables = ts.Layout("Comedy", codes, codes).tables()
    assert len(tables) == 4 * ts.PACKET                 # the PMT needs two packets


def test_timestamp_wrap():
    assert ts.nearest(5, ts.WRAP - 10) == ts.WRAP + 5
    assert ts.nearest(ts.WRAP - 10, ts.WRAP * 3 + 5) == ts.WRAP * 3 - 10
    packet = ts.write_timestamp(ts.WRAP + 77, 2)
    assert ts.read_timestamp(packet, 0) == 77




def test_hardware_encoder_starts_every_episode_with_a_playable_picture(tools, tmp_path):
    """Some drivers now and then lose the first key frame, which hides two seconds of picture."""
    config = make_config(tmp_path, video={"width": 1920, "height": 1080, "bitrate_kbps": 5000,
                                          "encoder": "auto"})
    if asyncio.run(choose_encoder(tools, config.video)).kind == "cpu":
        pytest.skip("no hardware encoder here")
    clip = make_clip(tmp_path / "media" / "Show" / "a.mkv", 2, audio=[("eng", 440)])
    episode = asyncio.run(episode_of(tools, config, clip))
    recorder, _ = play(tools, config, [(episode, 0, 0.6)] * 10)
    (tmp_path / "out.ts").write_bytes(recorder.bytes())
    pictures = ffprobe(tmp_path / "out.ts", "-select_streams", "v", "-count_frames",
                       "-show_entries", "stream=nb_read_frames")["streams"][0]
    assert int(pictures["nb_read_frames"]) == 10 * 15


def test_burned_subtitles_are_in_the_picture(tools, tmp_path):
    """The fallback for players without DVB subtitles, joined in the middle of an episode."""
    config = make_config(tmp_path, subtitles={"burn": "ron"})
    clip = make_clip(tmp_path / "media" / "Show" / "a.mkv", 7, audio=[("eng", 440)], subtitles=[
        ("rum", [(1.5, 3.5, "Țânțar"), (5, 6, "Știință")]),
    ])
    episode = asyncio.run(episode_of(tools, config, clip))
    recorder, _ = play(tools, config, [(episode, 2, 5)], burn="ron")
    (tmp_path / "out.ts").write_bytes(recorder.bytes())

    def white(seconds):
        """White text pixels in the lower part of the picture (testsrc2 has no white there)."""
        picture = frame_at(tmp_path / "out.ts", seconds, tmp_path / f"{seconds}.png")
        lower = picture.crop((0, 300, 640, 360)).tobytes()
        return sum(min(lower[at:at + 3]) > 225 for at in range(0, len(lower), 3))

    # On the screen from 0 to 1.5 s and from 3 to 4 s after joining at 2 s.
    assert white(0.8) > 100 and white(3.5) > 100
    assert white(2.2) < 10 and white(4.6) < 10


def test_a_4k_file_is_sent_in_full_hd(tools, tmp_path):
    """Also next to an ordinary file: size, rate and rhythm never change."""
    config = make_config(tmp_path, video={"width": 1920, "height": 1080, "bitrate_kbps": 5000})
    show = tmp_path / "media" / "Show"
    large = make_clip(show / "a.mkv", 2, size="3840x2160", fps="60", audio=[("eng", 440)], pattern=True)
    small = make_clip(show / "b.mkv", 2, size="1280x720", fps="24000/1001", audio=[("eng", 440)])
    episodes = [asyncio.run(episode_of(tools, config, clip)) for clip in (large, small)]
    recorder, _ = play(tools, config, [(episodes[0], 0.5, 1), (episodes[1], 0, 1), (episodes[0], 0, 1)])
    (tmp_path / "out.ts").write_bytes(recorder.bytes())
    pictures = ffprobe(tmp_path / "out.ts", "-select_streams", "v", "-show_frames")["frames"]
    assert len(pictures) == 75
    assert {(p["width"], p["height"]) for p in pictures} == {(1920, 1080)}
    times = [int(p["pts"]) for p in pictures]
    assert {b - a for a, b in zip(times, times[1:])} == {3600}


@pytest.mark.parametrize("size, tagged, expected", [
    ("1280x720", False, (81, 90, 240)),      # HD without a colour description: sent as it is
    ("1280x720", True, (81, 90, 240)),
    ("720x576", False, (63, 102, 240)),      # SD is converted to the colours of HD
])
def test_colours_are_right_even_if_the_file_does_not_describe_them(tools, tmp_path, size, tagged, expected):
    config = make_config(tmp_path)
    codec = ("libx264", "-preset", "ultrafast", "-qp", "0")
    if tagged:
        codec += ("-bsf:v", "h264_metadata=matrix_coefficients=1")
    clip = make_clip(tmp_path / "media" / "Show" / "a.mkv", 2, size=size, color="red", vcodec=codec)
    episode = asyncio.run(episode_of(tools, config, clip))
    assert (episode.media["video"]["matrix"] == "bt709") is tagged
    recorder, _ = play(tools, config, [(episode, 0, 1)])
    (tmp_path / "out.ts").write_bytes(recorder.bytes())
    ffmpeg("-i", tmp_path / "out.ts", "-map", "0:v", "-frames:v", "1", "-f", "rawvideo", tmp_path / "out.yuv")
    raw, luma = (tmp_path / "out.yuv").read_bytes(), 640 * 360
    middle = (raw[luma // 2 + 320], raw[luma + luma // 8 + 160], raw[luma + luma // 4 + luma // 8 + 160])
    assert middle == pytest.approx(expected, abs=2)


def test_players_can_join_when_the_encoder_describes_the_video_only_once(tools, tmp_path, monkeypatch):
    """Like the encoder of a Raspberry Pi: no parameter sets after the first key frame."""
    original, stripped = Splicer._key_frame, []

    def only_once(self, packet):
        at = ts.payload_offset(packet)
        es = at + 9 + packet[at + 8]
        headers = ts.video_headers(packet[es:])
        assert headers
        if self.run.frames:
            picture = packet[es:].replace(headers, b"").replace(headers[1:], b"")
            removed = ts.PACKET - es - len(picture)
            assert removed >= len(headers) - 1 and not ts.has_headers(picture)
            packet = (packet[:4] + bytes((packet[4] + removed,)) + packet[5:at] + b"\xff" * removed
                      + packet[at:es] + picture)
            stripped.append(packet)
        return original(self, packet)

    monkeypatch.setattr(Splicer, "_key_frame", only_once)
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media" / "Show" / "a.mkv", 6, audio=[("eng", 440)], pattern=True)
    episode = asyncio.run(episode_of(tools, config, clip))
    recorder, _ = play(tools, config, [(episode, 0, 6)])
    assert len(stripped) == 2 and all(len(p) == ts.PACKET for p in stripped)
    starts = [i for i, (_, key, _) in enumerate(recorder.chunks) if key]
    assert len(starts) == 3
    late = tmp_path / "late.ts"
    late.write_bytes(b"".join(c[0] for c in recorder.chunks[starts[1]:]))
    result = subprocess.run(["ffmpeg", "-v", "error", "-i", str(late), "-map", "0:v", "-f", "framemd5", "-"],
                            capture_output=True, text=True)
    assert result.stderr == ""
    assert sum(not line.startswith("#") for line in result.stdout.splitlines()) == 4 * 25
