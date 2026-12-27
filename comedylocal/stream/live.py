"""A stream that is produced only while somebody watches, and its viewers."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable

from . import ts
from .hls import Packager
from .ring import Chunk, Lagging, Ring
from .splicer import Run, Splicer

log = logging.getLogger(__name__)

RING_SECONDS = 30          # how far behind a slow viewer may fall
HLS_TIMEOUT = 30           # an HLS viewer is gone after this long without a segment request
MAX_HLS_VIEWERS = 500


@dataclass(eq=False)
class Viewer:
    """Somebody reading the MPEG-TS stream."""
    address: str
    position: int | None = None
    gone: asyncio.Event = field(default_factory=asyncio.Event)
    reason: str = "closed"


class Live:
    """One stream for any number of viewers, as MPEG-TS and as HLS."""

    def __init__(
        self, id: str, name: str, layout: ts.Layout, fps: int, buffer_seconds: float, idle_timeout: float,
        clock: Callable[[], float] = time.time,
    ):
        self.id, self.name, self.layout, self.clock = id, name, layout, clock
        self.idle_timeout = idle_timeout
        self.ring = Ring(RING_SECONDS + buffer_seconds)
        self.hls = Packager(layout)
        self.splicer = Splicer(layout, fps, self)
        self.state = "stopped"
        self.viewers: set[Viewer] = set()
        self._hls_viewers: dict[str, float] = {}             # token -> last segment request
        self._hls_expired: OrderedDict[str, None] = OrderedDict()
        self._last_viewer = 0.0                              # monotonic: when somebody last watched
        self._last_viewer_wall = 0.0
        self._task: asyncio.Task | None = None
        self._watcher: asyncio.Task | None = None
        self._closing = self._stopping = False

    # --- what every kind of stream does in its own way ---

    async def _produce(self) -> None:
        """Feed the splicer for ever; cancelled when nobody watches."""
        raise NotImplementedError

    def _starting(self) -> None:
        """The first viewer has come."""

    def _still_watched(self, now: float) -> None:
        """Called several times a second between start and end."""

    def _ending(self) -> None:
        """The last viewer has been gone for a while."""

    # --- viewers ---

    @property
    def viewer_count(self) -> int:
        return len(self.viewers) + len(self._hls_viewers)

    async def watch(self, viewer: Viewer) -> AsyncIterator[bytes]:
        """The endless MPEG-TS stream for one viewer; starts FFmpeg if needed."""
        self.viewers.add(viewer)
        log.info("%s: %s started watching (viewers: %d)", self.id, viewer.address, self.viewer_count)
        self._somebody_watches()
        gone = asyncio.create_task(viewer.gone.wait())
        try:
            viewer.position = await unless(gone, self.ring.wait_entry(self.clock))
            while viewer.position is not None:
                result = await unless(gone, self.ring.read(viewer.position))
                if result is None:
                    break
                data, viewer.position = result
                yield data
        except Lagging:
            viewer.reason = "too slow"
        finally:
            gone.cancel()
            self.viewers.discard(viewer)
            self._note_viewers()
            log.info("%s: %s stopped watching, %s (viewers: %d)",
                     self.id, viewer.address, viewer.reason, self.viewer_count)

    def new_token(self) -> str:
        return secrets.token_urlsafe(9)

    def hls_open(self, token: str) -> bool:
        """An HLS playlist was requested. False if this viewer was already given up
        on: a paused player keeps refreshing playlists and must not count for ever."""
        if token in self._hls_expired:
            return False
        if token not in self._hls_viewers:
            if len(self._hls_viewers) >= MAX_HLS_VIEWERS:    # invented by somebody; real ones come back
                del self._hls_viewers[min(self._hls_viewers, key=self._hls_viewers.__getitem__)]
            self._hls_viewers[token] = time.monotonic()
            log.info("%s: an HLS viewer started watching (viewers: %d)", self.id, self.viewer_count)
        self._somebody_watches()
        return True

    async def hls_ready(self, token: str, timeout: float) -> bool:
        """Wait for the first segments; that time is not held against the viewer."""
        started = time.monotonic()
        waiting = asyncio.create_task(self.hls.wait_ready(3, timeout))
        try:
            while not (await asyncio.wait([waiting], timeout=1))[0]:
                self.hls_segment(token)
        finally:
            waiting.cancel()
        if time.monotonic() - started > 0.5:
            self.hls_segment(token)
        return waiting.result()

    def hls_segment(self, token: str) -> None:
        if token in self._hls_viewers:
            self._hls_viewers[token] = time.monotonic()

    def _somebody_watches(self) -> None:
        if self._task is None and not self._closing and not self._stopping:
            self._note_viewers()
            self._starting()
            self.state = "starting"
            self._task = asyncio.create_task(self._produce())
            self._watcher = asyncio.create_task(self._watch_viewers())

    def _note_viewers(self) -> None:
        self._last_viewer, self._last_viewer_wall = time.monotonic(), self.clock()

    async def _watch_viewers(self) -> None:
        """Runs only together with FFmpeg: ends it when nobody has watched for a while."""
        while True:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            for viewer in list(self.viewers):
                if viewer.position is not None and viewer.position < self.ring.first:
                    viewer.reason = "too slow"
                    viewer.gone.set()
            for token, seen in list(self._hls_viewers.items()):
                if now - seen > HLS_TIMEOUT:
                    del self._hls_viewers[token]
                    self._hls_expired[token] = None
                    while len(self._hls_expired) > 1000:
                        self._hls_expired.popitem(last=False)
                    log.info("%s: an HLS viewer left (viewers: %d)", self.id, self.viewer_count)
            if self.viewers:
                self._note_viewers()
            elif self._hls_viewers:
                # Counted from what they last fetched, not from when they were given up on.
                seen = max(self._hls_viewers.values())
                if seen > self._last_viewer:
                    self._last_viewer, self._last_viewer_wall = seen, self.clock() - (now - seen)
            self._still_watched(now)
            if not self.viewer_count and now - self._last_viewer >= self.idle_timeout:
                log.info("%s: nobody is watching, stopping FFmpeg", self.id)
                self._watcher = None                 # do not cancel ourselves
                await self._stop()
                return

    # --- the end ---

    async def _stop(self) -> None:
        task, self._task = self._task, None
        watcher, self._watcher = self._watcher, None
        if watcher:
            watcher.cancel()
        if task is None:
            return
        self._ending()
        self.state = "stopping"
        self._stopping = True
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.ring.clear()
        self.hls.reset()
        self._stopping, self.state = False, "stopped"
        # Somebody who arrived during those moments still waits for a picture.
        if self.viewer_count:
            self._somebody_watches()

    async def close(self) -> None:
        self._closing = True
        for viewer in self.viewers:
            viewer.reason = "server is stopping"
            viewer.gone.set()
        if self.viewer_count:
            self._note_viewers()
        await self._stop()

    # --- called by the splicer ---

    def data(self, packets: bytes, key: bool, wall: float) -> None:
        self.ring.append(Chunk(packets, key, wall))

    def video(self, packets: bytes, pts: int | None, key: bool, run: Run) -> None:
        self.hls.video(packets, pts, key, run)

    def audio(self, index: int, pts: int, frame: bytes) -> None:
        self.hls.audio(index, pts, frame)


async def unless(stop: asyncio.Task, work):
    """Await ``work``, or return None as soon as ``stop`` finishes."""
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait([stop, task], return_when=asyncio.FIRST_COMPLETED)
        return task.result() if task.done() else None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
