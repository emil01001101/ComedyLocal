"""Enigma2 receivers: installer, channel list and guide, on a simulated receiver."""

import asyncio
import importlib.util
import os
import shutil
import subprocess
import sys
import time

import pytest

from comedylocal import enigma2
from test_web import serving, shows  # noqa: F401  (a fixture)

LINE = '#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.comedylocal.tv" ORDER BY bouquet'
SHELLS = [s for s in (["busybox", "sh"], ["dash"], ["sh"]) if shutil.which(s[0])]


class Cache:
    """What the plugin uses of the receiver's guide."""

    def __init__(self):
        self.guide, self.flushed = {}, []

    def flushEPG(self, sid, onid, tsid):
        self.flushed.append((sid, onid, tsid))

    def importEvents(self, service, events):
        self.guide[service] = events


@pytest.mark.skipif(sys.platform == "win32" or not SHELLS, reason="needs a Unix shell")
def test_installer_and_guide_on_a_simulated_receiver(tools, tmp_path, shows):  # noqa: F811
    async def go():
        async with serving(tools, tmp_path, shows, channel={"name": "Râs: $(touch x) `id`"}) as (http, _, channel):
            base = str(http.base_url).rstrip("/")
            script = (await http.get("/enigma2.sh")).text
            for number, shell in enumerate(SHELLS):
                await asyncio.to_thread(on_receiver, tmp_path / f"box{number}", shell, script, base)
            assert channel.starts == 0
            # a strange Host header cannot put commands into the script
            for host in ("x;reboot", "$(reboot)", "a b"):
                assert "reboot" not in (await http.get("/enigma2.sh", headers={"Host": host})).text
    asyncio.run(go())


def on_receiver(root, shell, script, base):
    lists, plugins = root / "etc/enigma2", root / "usr/lib/enigma2/python/Plugins/Extensions"
    commands = root / "sbin"
    commands.mkdir(parents=True)
    for name, body in (("init", f'echo "$1" >> "{root}/init"'), ("pidof", "exit 1"),
                       ("wget", f'cat "{root}/status" 2>/dev/null')):
        (commands / name).write_text(f"#!/bin/sh\n{body}\n")
        (commands / name).chmod(0o755)

    def run(*arguments, text=script):
        return subprocess.run([*shell, "-s", *arguments], input=text.encode(), capture_output=True, cwd=root,
                              env={"PATH": f"{commands}:{os.environ['PATH']}", "COMEDYLOCAL_ROOT": str(root)})

    assert run().returncode == 1 and not (root / "init").exists()          # not a receiver
    lists.mkdir(parents=True)
    plugins.mkdir(parents=True)
    before = '#NAME Bouquets (TV)\n#SERVICE 1:7:1:0:0:0:0:0:0:0:FROM BOUQUET "userbouquet.mine.tv" ORDER BY bouquet'
    (lists / "bouquets.tv").write_text(before)                             # no line end after the last line
    (root / "status").write_text('{"isRecording": "true"}')
    if shell[0] != "busybox":                                              # which may use its own wget
        assert run().returncode == 1 and not (root / "init").exists()
    (root / "status").write_text('{"isRecording": "false"}')
    run(text=script[:-20])                                                 # a download cut short
    assert not (root / "init").exists() and not list(plugins.iterdir())

    for _ in range(2):                                                     # again changes nothing
        done = run()
        assert done.returncode == 0 and not done.stderr, done.stderr
        assert (lists / "bouquets.tv").read_text() == f"{before}\n{LINE}\n"
    assert (root / "init").read_text().split() == ["4", "3"] * 2           # the screen always comes back
    assert not (root / "x").exists()
    rows = (lists / "userbouquet.comedylocal.tv").read_text().splitlines()
    assert rows[0] == "#NAME ComedyLocal" and rows[2] == "#DESCRIPTION Râs: $(touch x) `id`"
    services = [row.removeprefix("#SERVICE ") for row in rows if row.startswith("#SERVICE ")]
    assert len(services) == 2
    first = services[0].split(":")
    assert first[:10] == ["1", "0", "19", "1", "1", "FF01", "0", "0", "0", "0"] and len(first) == 12
    assert first[10].replace("%3a", ":") == f"{base}/live/comedylocal.ts"

    specification = importlib.util.spec_from_file_location("receiver_plugin", plugins / "ComedyLocal/plugin.py")
    plugin = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(plugin)
    cache = Cache()
    plugin.refresh(cache)
    assert list(cache.guide) == services and len(set(cache.flushed)) == 2
    for service, key in zip(services, cache.flushed):
        fields = [int(field, 16) for field in service.split(":")[3:6]]
        assert (fields[0], fields[2], fields[1]) == key                    # where the receiver looks for it
    events = cache.guide[services[0]]
    assert events[0][0] <= time.time() < events[0][0] + events[0][1]
    assert all(a[0] + a[1] == b[0] for a, b in zip(events, events[1:]))
    assert events[-1][0] + events[-1][1] > time.time() + 40 * 3600
    assert events[0][2] == "Țara & Râsul" and events[0][3] == "Ăla & 'ăsta'"

    assert run("remove").returncode == 0
    assert (lists / "bouquets.tv").read_text() == f"{before}\n"
    assert not (lists / "userbouquet.comedylocal.tv").exists() and not list(plugins.iterdir())


def test_the_receiver_gets_a_plain_stream(tools, tmp_path, shows):  # noqa: F811
    """Asked exactly as Enigma2 asks: raw HTTP/1.1, no port in Host; service 1 must be in the PAT."""
    async def go():
        async with serving(tools, tmp_path, shows) as (http, _, _channel):
            reader, writer = await asyncio.open_connection("127.0.0.1", http.base_url.port)
            writer.write(b"GET /live/comedylocal.ts HTTP/1.1\r\nHost: 127.0.0.1\r\nUser-Agent: Enigma2 HbbTV\r\n"
                         b"Accept: */*\r\nConnection: close\r\n\r\n")
            head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)).decode().lower()
            assert head.startswith("http/1.1 200 ok\r\n") and "transfer-encoding: chunked\r\n" in head
            stream = b""
            while len(stream) < 188 * 500:
                size = int(await asyncio.wait_for(reader.readline(), 30), 16)
                stream += (await reader.readexactly(size + 2))[:-2]
            writer.close()
            packets = [stream[i:i + 188] for i in range(0, 188 * 500, 188)]
            assert all(packet[0] == 0x47 for packet in packets)
            pids = [(packet[1] & 0x1F) << 8 | packet[2] for packet in packets]
            pat = packets[pids.index(0)]
            assert int.from_bytes(pat[13:15], "big") == enigma2.ts.SERVICE
            assert 0x12 in pids                                            # now and next
    asyncio.run(go())
