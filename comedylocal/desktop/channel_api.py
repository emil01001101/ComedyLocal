"""What the running channel says about itself, over its own web address."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from ..config import Config

# Never through a proxy: the channel is on this computer.
_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def address(config: Config, host: str | None = None) -> str:
    chosen = config.server.host
    host = host or ("127.0.0.1" if chosen in ("0.0.0.0", "::", "") else chosen)
    return f"http://{f'[{host}]' if ':' in host else host}:{config.server.port}"


def ask(config: Config, path: str, timeout: float = 4) -> Any:
    """The answer, or None if the channel does not respond."""
    try:
        with _open(address(config) + path, timeout=timeout) as answer:
            return json.load(answer)
    except (OSError, ValueError):
        return None


def tell(config: Config, path: str, timeout: float = 10) -> str | None:
    request = urllib.request.Request(address(config) + path, data=b"", method="POST")
    try:
        with _open(request, timeout=timeout) as answer:
            return json.load(answer).get("message")
    except (OSError, ValueError, AttributeError):
        return None
