"""The last seconds of the stream, shared by all MPEG-TS viewers.

Every viewer reads at its own pace. Nobody waits for a slow one: whoever falls
behind the oldest stored piece is disconnected.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Chunk:
    data: bytes
    key: bool        # starts with the tables and a key frame
    wall: float      # schedule time


class Lagging(Exception):
    """The viewer is too slow."""


class Ring:
    def __init__(self, seconds: float):
        self.seconds = seconds
        self.chunks: deque[Chunk] = deque()
        self.first = 0                         # sequence number of chunks[0]
        self._news = asyncio.Event()

    @property
    def end(self) -> int:
        return self.first + len(self.chunks)

    def append(self, chunk: Chunk) -> None:
        self.chunks.append(chunk)
        while chunk.wall - self.chunks[0].wall > self.seconds:
            self.chunks.popleft()
            self.first += 1
        self._wake()

    def clear(self) -> None:
        self.first = self.end
        self.chunks.clear()

    def _wake(self) -> None:
        news, self._news = self._news, asyncio.Event()
        news.set()

    def entry_point(self, now: float) -> int | None:
        """The key frame that belongs to the present moment, or the closest to it."""
        best = None
        for index, chunk in enumerate(self.chunks):
            if chunk.key and (best is None or chunk.wall <= now):
                best = self.first + index
        return best

    async def wait_entry(self, now) -> int:
        while (entry := self.entry_point(now())) is None:
            await self._news.wait()
        return entry

    async def read(self, position: int) -> tuple[bytes, int]:
        """Everything from ``position`` on (up to 256 KB) and the next position."""
        while position >= self.end:
            await self._news.wait()
        if position < self.first:
            raise Lagging
        parts, size, index = [], 0, position - self.first
        while index < len(self.chunks) and size < 262_144:
            parts.append(self.chunks[index].data)
            size += len(parts[-1])
            index += 1
        return b"".join(parts), self.first + index
