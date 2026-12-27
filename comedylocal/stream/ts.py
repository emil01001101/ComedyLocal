"""The small part of MPEG-TS (ISO 13818-1, EN 300 468) that the channel needs."""

from __future__ import annotations

import zlib
from dataclasses import dataclass
from typing import Iterator

PACKET = 188
CLOCK = 90_000
AUDIO_FRAME = 1024 * CLOCK // 48_000
WRAP = 1 << 33            # PTS/DTS are 33-bit counters: they wrap every 26.5 hours

PID_PAT, PID_SDT, PID_EIT, PID_TDT, PID_PMT = 0x0000, 0x0011, 0x0012, 0x0014, 0x0100
SERVICE, STREAM, NETWORK = 1, 1, 0xFF01      # numbers of our only programme
PID_VIDEO, PID_AUDIO, PID_SUBTITLE = 0x0101, 0x0110, 0x0120

# What FFmpeg is told to use for its own output (see command.py).
FFMPEG_VIDEO, FFMPEG_AUDIO = 0x100, 0x101


_MIRRORED = bytes(int(f"{value:08b}"[::-1], 2) for value in range(256))


def crc32(data: bytes) -> int:
    """The MPEG-2 variant: that of zlib, with the bits in the opposite order."""
    crc = zlib.crc32(data.translate(_MIRRORED)) ^ 0xFFFFFFFF
    return int.from_bytes(crc.to_bytes(4, "little").translate(_MIRRORED), "big")


def section(
    table_id: int, extension: int, body: bytes, private: bool = False,
    version: int = 0, number: int = 0, last: int = 0,
) -> bytes:
    length = len(body) + 9
    head = bytes((table_id, (0xF0 if private else 0xB0) | length >> 8, length & 255))
    data = head + extension.to_bytes(2, "big") + bytes((0xC1 | version << 1, number, last)) + body
    return data + crc32(data).to_bytes(4, "big")


def section_packets(pid: int, table: bytes) -> bytes:
    data, out = b"\0" + table, b""      # a pointer field, then the table
    for index, at in enumerate(range(0, len(data), PACKET - 4)):
        head = bytes((0x47, (0 if index else 0x40) | pid >> 8, pid & 255, 0x10 | index))
        out += (head + data[at:at + PACKET - 4]).ljust(PACKET, b"\xff")
    return out


@dataclass(frozen=True)
class Layout:
    """The tracks of the channel: fixed for as long as the server runs."""
    name: str
    audio: tuple[str, ...]
    subtitles: tuple[str, ...]   # in PMT order: the default one comes first
    guide: bool = False          # announce that the stream carries its programme guide (eit.py)

    def audio_pid(self, index: int) -> int:
        return PID_AUDIO + index

    def subtitle_pid(self, language: str) -> int:
        return PID_SUBTITLE + self.subtitles.index(language)

    def tables(self) -> bytes:
        """PAT, SDT and PMT packets, with continuity counters starting at 0."""
        streams = _stream(0x1B, PID_VIDEO, b"")
        for index, language in enumerate(self.audio):
            streams += _stream(0x0F, self.audio_pid(index), b"\x0a\x04" + language.encode() + b"\0")
        for language in self.subtitles:
            # subtitling_descriptor: type 0x14 = DVB subtitles for HD, pages 1 and 1
            descriptor = b"\x59\x08" + language.encode() + b"\x14\x00\x01\x00\x01"
            streams += _stream(0x06, self.subtitle_pid(language), descriptor)
        return self._psi(streams, PID_VIDEO, self.guide)

    def video_tables(self) -> bytes:
        """Tables for HLS video segments, which carry the picture only."""
        return self._psi(_stream(0x1B, PID_VIDEO, b""), PID_VIDEO)

    def _psi(self, streams: bytes, pcr_pid: int, guide: bool = False) -> bytes:
        pat = section(0x00, STREAM, SERVICE.to_bytes(2, "big") + (0xE000 | PID_PMT).to_bytes(2, "big"))
        pmt = section(0x02, SERVICE, (0xE000 | pcr_pid).to_bytes(2, "big") + b"\xf0\x00" + streams)
        provider, name = b"ComedyLocal", b"\x15" + self.name.encode()[:60]  # 0x15 = UTF-8
        service = b"\x01" + bytes((len(provider),)) + provider + bytes((len(name),)) + name
        descriptor = b"\x48" + bytes((len(service),)) + service
        sdt = section(
            0x42, STREAM,
            NETWORK.to_bytes(2, "big") + b"\xff" + SERVICE.to_bytes(2, "big") + (b"\xff" if guide else b"\xfc")
            + (0x8000 | len(descriptor)).to_bytes(2, "big") + descriptor,
            private=True,
        )
        return (
            section_packets(PID_PAT, pat) + section_packets(PID_SDT, sdt)
            + section_packets(PID_PMT, pmt)
        )


def _stream(kind: int, pid: int, descriptors: bytes) -> bytes:
    return (
        bytes((kind,)) + (0xE000 | pid).to_bytes(2, "big")
        + (0xF000 | len(descriptors)).to_bytes(2, "big") + descriptors
    )


# --- timestamps --------------------------------------------------------------------------------

def read_timestamp(data: bytes, at: int) -> int:
    return (
        (data[at] & 0x0E) << 29 | data[at + 1] << 22 | (data[at + 2] & 0xFE) << 14
        | data[at + 3] << 7 | data[at + 4] >> 1
    )


def write_timestamp(value: int, prefix: int) -> bytes:
    value %= WRAP
    return bytes((
        prefix << 4 | (value >> 29 & 0x0E) | 1, value >> 22 & 255, (value >> 14 & 0xFE) | 1,
        value >> 7 & 255, (value << 1 & 0xFE) | 1,
    ))


def nearest(value: int, reference: int) -> int:
    """Undo the 33-bit wrap: the candidate for ``value`` closest to ``reference``."""
    return reference + (value - reference + WRAP // 2) % WRAP - WRAP // 2


def payload_offset(packet: bytes) -> int:
    """Where the payload starts, or PACKET if there is none."""
    control = packet[3]
    if not control & 0x10:
        return PACKET
    return 5 + packet[4] if control & 0x20 else 4


# --- H.264 ---------------------------------------------------------------------------------------

def video_headers(data: bytes) -> bytes:
    """The parameter sets (SPS, PPS) at the start of an H.264 picture, with start codes."""
    found, at = b"", data.find(b"\x00\x00\x01")
    while at >= 0 and at + 3 < len(data):
        end = data.find(b"\x00\x00\x01", at + 3)
        if data[at + 3] & 31 in (7, 8):
            if end < 0:
                return b""                           # cut off: not safe to repeat
            found += b"\0" + data[at:end].rstrip(b"\0")
        elif data[at + 3] & 31 in (1, 5):
            break
        at = end
    return found


def has_headers(data: bytes) -> bool:
    return any(piece[:1] and piece[0] & 31 == 7 for piece in data.split(b"\x00\x00\x01")[1:])


def insert_payload(packet: bytes, at: int, extra: bytes) -> list[bytes]:
    """Put ``extra`` (under 160 bytes) before byte ``at`` of a packet, moving the rest along."""
    data, room = extra + packet[at:], PACKET - at
    first, rest = packet[:at] + data[:room], data[room:]
    missing = PACKET - 4 - len(rest)
    stuffing = bytes((missing - 1,)) + (b"\0" + b"\xff" * (missing - 2) if missing > 1 else b"")
    return [first, bytes((0x47, packet[1] & 0x1F, packet[2], 0x30)) + stuffing + rest]


# --- packetising ----------------------------------------------------------------------------------

def pes_packets(
    pid: int, pts: int, payload: bytes, counter: int, kind: int = 0xBD
) -> tuple[bytes, int]:
    """Wrap data (subtitles by default) in PES and TS packets; returns them and the next counter."""
    length = len(payload) + 8
    head = b"\x00\x00\x01" + bytes((kind,)) + (length if length <= 0xFFFF else 0).to_bytes(2, "big")
    data = head + b"\x84\x80\x05" + write_timestamp(pts, 2) + payload
    out, position, first = bytearray(), 0, True
    while position < len(data):
        piece = data[position:position + PACKET - 4]
        position += len(piece)
        out += bytes((0x47, (0x40 if first else 0) | pid >> 8, pid & 255))
        missing = PACKET - 4 - len(piece)
        if missing:
            out.append(0x30 | counter)
            out.append(missing - 1)
            if missing > 1:
                out += b"\x00" + b"\xff" * (missing - 2)
        else:
            out.append(0x10 | counter)
        out += piece
        counter = (counter + 1) & 15
        first = False
    return bytes(out), counter


def audio_packets(packets: list[bytes]) -> list[bytes] | None:
    """The packets of one PES with exactly one AAC frame per PES, or None if some are missing.

    FFmpeg packs the tiny frames of complete silence together, up to 13 in one PES.
    """
    first, at = packets[0], payload_offset(packets[0])
    data = b"".join(packet[payload_offset(packet):] for packet in packets)
    if len(data) < 9 or len(data) < 6 + int.from_bytes(data[4:6], "big"):
        return None
    frames, position = [], 9 + data[8]
    while position + 7 <= len(data) and data[position] == 0xFF and data[position + 1] >> 4 == 15:
        size = (data[position + 3] & 3) << 11 | data[position + 4] << 3 | data[position + 5] >> 5
        if size < 7:
            break
        frames.append(data[position:position + size])
        position += size
    if len(frames) < 2 or position != len(data):
        return packets
    pid, pts = (first[1] & 0x1F) << 8 | first[2], read_timestamp(first, at + 9)
    return [
        pes_packets(pid, (pts + number * AUDIO_FRAME) % WRAP, frame, 0, data[3])[0]
        for number, frame in enumerate(frames)
    ]


def read_pes(data: bytes, pid: int | None = None) -> Iterator[tuple[int, bytes]]:
    """(PTS, payload) of every PES packet of one PID (default: the first PES found)."""
    pts, parts = 0, None
    for offset in range(0, len(data) - PACKET + 1, PACKET):
        packet = data[offset:offset + PACKET]
        this = (packet[1] & 0x1F) << 8 | packet[2]
        start = payload_offset(packet)
        begins = packet[1] & 0x40
        if pid is None and begins and packet[start:start + 3] == b"\x00\x00\x01":
            pid = this
        if this != pid or start >= PACKET:
            continue
        if begins:
            if parts is not None:
                yield pts, b"".join(parts)
            pts = read_timestamp(packet, start + 9) if packet[start + 7] & 0x80 else pts
            parts = [packet[start + 9 + packet[start + 8]:]]
        elif parts is not None:
            parts.append(packet[start:])
    if parts is not None:
        yield pts, b"".join(parts)
