# -*- coding: utf-8 -*-
"""ComedyLocal: keeps the guide of an Enigma2 receiver filled (Python 2.7 and 3).

It only asks the ComedyLocal server for the programme and hands it to the receiver.
"""
from __future__ import print_function

import json
import os
import threading
import time

try:
    from urllib.request import urlopen
except ImportError:
    from urllib2 import urlopen

EVERY, RETRY = 1800, 120


def text(value):
    return value if isinstance(value, str) else value.encode("utf-8")     # Python 2


def refresh(cache):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server")) as source:
        server = source.read().strip()
    answer = urlopen(server + "/enigma2/epg.json", timeout=20)
    try:
        channels = json.loads(answer.read().decode("utf-8"))["channels"]
    finally:
        answer.close()
    for channel in channels:
        events = [(int(start), int(seconds), text(title), text(short), text(details), 0)
                  for start, seconds, title, short, details in channel["events"]]
        if not events:
            continue
        try:
            cache.flushEPG(*channel["key"])      # so that a changed programme leaves nothing behind
        except Exception:
            pass                                 # older images cannot clear a single channel
        cache.importEvents(text(channel["service"]), events)


def work():
    from enigma import eEPGCache
    time.sleep(30)                               # the receiver first loads its own saved guide
    while True:
        pause = RETRY
        try:
            if time.time() > 1700000000:         # its clock is not set right after power on
                refresh(eEPGCache.getInstance())
                pause = EVERY
        except Exception as error:
            print("[ComedyLocal] no guide for now:", error)
        time.sleep(pause)


def autostart(reason, **kwargs):
    if reason == 0:
        thread = threading.Thread(target=work, name="ComedyLocal")
        thread.daemon = True
        thread.start()


def Plugins(**kwargs):
    from Plugins.Plugin import PluginDescriptor
    return PluginDescriptor(name="ComedyLocal", description="ComedyLocal guide",
                            where=PluginDescriptor.WHERE_AUTOSTART, fnc=autostart)
