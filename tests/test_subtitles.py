import asyncio
import io

import pytest
from PIL import Image, ImageChops

from comedylocal.library import probe
from comedylocal.stream import ts
from comedylocal.subtitles import prepare, render, text
from conftest import make_clip, make_config, srt
from pipeline import episode_of

PHRASE = "Ăsta-i un țânțar șmecher: ȘTIINȚĂ, Încă"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_unicode_files(encoding):
    data = srt([(1, 2, PHRASE)]).encode(encoding)
    assert text.parse(data, "ron") == [text.Cue(1, 2, PHRASE)]


@pytest.mark.parametrize("encoding", ["cp1250", "iso-8859-2"])
def test_legacy_romanian_encodings(encoding):
    old = PHRASE.translate(str.maketrans("șțȘȚ", "şţŞŢ"))     # these only have the cedilla forms
    data = srt([(1, 2, old)]).encode(encoding)
    assert text.parse(data, "ron")[0].text == PHRASE


def test_cp1250_typographic_quotes():
    data = srt([(1, 2, "„Bună ziua” – şi pa")]).encode("cp1250")
    assert text.parse(data, "ron")[0].text == "„Bună ziua” – și pa"


def test_a_damaged_utf8_file_keeps_its_letters():
    data = srt([(1, 2, "Și țara"), (3, 4, "stric@t"), (5, 6, PHRASE)]).encode().replace(b"@", b"\xc8")
    assert [cue.text for cue in text.parse(data, "ron")] == ["Și țara", "strict", PHRASE]


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_utf16_without_a_mark(encoding):
    assert text.parse(srt([(1, 2, "Și țara")]).encode(encoding), "ron") == [text.Cue(1, 2, "Și țara")]


def test_ass_is_reduced_to_plain_text():
    source = (
        "[Script Info]\nTitle: x\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.50,0:00:03.00,D,,0,0,0,,{\\i1}Salut{\\i0}, lume\\Nrândul doi\n"
        "Dialogue: 0,0:00:01.50,0:00:03.00,D,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}\n"
    )
    assert text.parse(source.encode()) == [text.Cue(1.5, 3.0, "Salut, lume\nrândul doi")]


def test_overlapping_cues_are_merged():
    cues = text.flatten([text.Cue(1, 4, "a"), text.Cue(2, 3, "b"), text.Cue(4, 5, "c")])
    assert cues == [
        text.Cue(1, 2, "a"), text.Cue(2, 3, "a\nb"), text.Cue(3, 4, "a"), text.Cue(4, 5, "c"),
    ]


def test_romanian_letters_are_drawn_distinctly():
    renderer = render.Renderer(1920, 1080)
    pictures = [renderer.draw(letter)[2] for letter in "sșştțţaăâiî"]
    boxes = [Image.new("L", (200, 200)) for _ in pictures]
    for box, picture in zip(boxes, pictures):
        box.paste(picture)
    for i, one in enumerate(boxes):
        for other in boxes[i + 1:]:
            assert ImageChops.difference(one, other).getbbox()


def test_choice_of_subtitles():
    def track(position, language, kind="text", **more):
        return {"position": position, "language": language, "kind": kind, "forced": False,
                "sdh": False, "commentary": False, **more}

    media = {"sidecars": [], "subtitles": [
        track(0, "eng", forced=True), track(1, "eng", "image"), track(2, "eng", sdh=True), track(3, "eng"),
    ]}
    assert prepare.select(media, "eng", "ron")["position"] == 3
    assert prepare.select(media, "ron", "ron") is None
    media["sidecars"] = [{"file": "x.srt", "language": None, "forced": False, "sdh": False}]
    assert prepare.select(media, "ron", "ron")["file"] == "x.srt"
    assert prepare.select(media, "eng", "ron")["position"] == 3


def prepared(tools, config, path, sidecars=()):
    async def go():
        preparer = prepare.Preparer(config, tools)
        episode = await episode_of(tools, config, path, sidecars)
        first = await preparer.start(episode)
        again = await prepare.Preparer(config, tools).start(episode)      # from the disk cache
        assert {k: (v.cues, v.events) for k, v in first.items()} == {
            k: (v.cues, v.events) for k, v in again.items()}
        return first
    return asyncio.run(go())


def test_internal_and_external_text_becomes_dvb(tools, tmp_path):
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media/Show/S01E01.mkv", 6, audio=(), subtitles=[
        ("eng", [(1, 2.5, "Hello"), (4, 5, "Bye")]),
    ])
    (clip.parent / "S01E01.ro.srt").write_bytes(srt([(0.5, 1.5, "Bună, ţânţarule")]).encode("cp1250"))
    tracks = prepared(tools, config, clip, [
        {"file": "S01E01.ro.srt", "language": "ron", "forced": False, "sdh": False, "stamp": "1"},
    ])
    assert tracks["ron"].cues == [text.Cue(0.5, 1.5, "Bună, țânțarule")]
    # every text gives a "show" and a "clear" at exactly the right moments
    assert [e.time for e in tracks["ron"].events] == pytest.approx([0.5, 1.5], abs=0.002)
    assert [e.time for e in tracks["eng"].events] == pytest.approx([1, 2.5, 4, 5], abs=0.002)
    shown, cleared = (tracks["ron"].read(e) for e in tracks["ron"].events)
    assert shown[:3] == cleared[:3] == b"\x20\x00\x0f"
    assert len(shown) > 1000 > 100 > len(cleared)


def test_image_subtitles_are_kept_as_images(tools, tmp_path):
    config = make_config(tmp_path)
    renderer = render.Renderer(640, 360)
    sup = tmp_path / "x.sup"
    sup.write_bytes(render.clear_screen(640, 360) + b"".join(
        render.pgs([text.Cue(1, 2, "Unu"), text.Cue(3, 4, "Doi")], renderer)))
    from conftest import ffmpeg
    clip = tmp_path / "media/Show/S01E01.mkv"
    clip.parent.mkdir(parents=True)
    ffmpeg("-f", "lavfi", "-i", "color=c=gray:s=320x240:r=25:d=5", "-copyts", "-i", sup, "-map", 0,
           "-map", 1, "-c:v", "libx264", "-c:s", "copy", "-metadata:s:s:0", "language=ron", clip)
    _, media = asyncio.run(probe(tools, clip))
    assert media["subtitles"][0]["kind"] == "image"
    track = prepared(tools, config, clip)["ron"]
    assert track.source == "image" and track.cues == []
    times = [e.time for e in track.events if e.size > 200]
    assert times == pytest.approx([1, 3], abs=0.05)


def test_broken_subtitle_file_is_only_logged(tools, tmp_path, caplog):
    config = make_config(tmp_path)
    clip = make_clip(tmp_path / "media/Show/S01E01.mkv", 2, audio=())
    (clip.parent / "S01E01.srt").write_text("nothing useful")
    side = [{"file": "S01E01.srt", "language": None, "forced": False, "sdh": False, "stamp": "1"}]
    assert prepared(tools, config, clip, side) == {}
    assert "cannot be used" in caplog.text


def test_trimming_a_sup_file():
    renderer = render.Renderer(640, 360)
    clear = render.clear_screen(640, 360)
    data = b"".join(render.pgs([text.Cue(1, 5, "Unu"), text.Cue(8, 9, "Doi")], renderer))

    def times(blob):
        handle, result = io.BytesIO(blob), []
        while head := handle.read(13):
            if head[10] == 0x80:
                result.append(int.from_bytes(head[2:6], "big") / 90000)
            handle.read(int.from_bytes(head[11:13], "big"))
        return result

    assert times(prepare.trim_sup(data, 3, clear)) == [0, 0, 2, 5, 6]     # joins in the middle
    assert times(prepare.trim_sup(data, 6, clear)) == [0, 0, 2, 3]


def test_pes_round_trip():
    payload = bytes(range(256)) * 300                     # longer than one PES length field
    data, counter = ts.pes_packets(0x120, 123456, payload, 14)
    assert len(data) % ts.PACKET == 0 and data[3] & 15 == 14
    assert counter == (14 + len(data) // ts.PACKET) & 15
    assert list(ts.read_pes(data)) == [(123456, payload)]
    for size in (1, 169, 170, 171, 172, 173, 353, 354, 355):
        data, _ = ts.pes_packets(0x120, 5, payload[:size], 0)
        assert list(ts.read_pes(data)) == [(5, payload[:size])] and len(data) % ts.PACKET == 0
