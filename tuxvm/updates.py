# SPDX-License-Identifier: GPL-3.0-or-later
"""Looks for a newer Tux VM once a day. Adds nothing about the user or machines."""
import json
import os
import re
import time
import urllib.request

from . import __version__, core

PAGE = "https://sclarady.github.io/Tux-VM/"
FEED = PAGE + "version.json"
DAY = 24 * 60 * 60


def load():
    """Saved choices: whether to check, when we last did, and a version to ignore."""
    saved = {"check": True, "last": 0, "skip": ""}
    try:
        stored = json.loads((core.data_dir() / "updates.json").read_text())
        saved.update({k: stored[k] for k in saved if type(stored.get(k)) is type(saved[k])})
    except (OSError, ValueError, AttributeError):
        pass
    return saved


def save(choices):
    folder = core.data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    new = folder / "updates.json.new"
    new.write_text(json.dumps(choices))
    os.replace(new, folder / "updates.json")


def due(choices):
    # A clock set back must not stop the checks for good.
    return choices["check"] and not 0 <= time.time() - choices["last"] < DAY


def number(version):
    return tuple(int(part) for part in version.split("."))


def read_feed(data):
    """(version, summary) from the feed. Raises ValueError if it isn't one."""
    feed = json.loads(data)
    version = feed.get("version") if isinstance(feed, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,4}){2}", version):
        raise ValueError("no version number")
    summary = feed.get("summary")
    summary = " ".join(summary.split())[:200] if isinstance(summary, str) else ""
    return version, summary


def look():
    """(version, summary) of a newer Tux VM, or None if this is the newest."""
    request = urllib.request.Request(FEED, headers={"User-Agent": "TuxVM",
                                                    "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=15) as reply:
        version, summary = read_feed(reply.read(10000))
    return (version, summary) if number(version) > number(__version__) else None
