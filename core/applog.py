"""In-memory log buffer so admins can read recent processing logs inside the app."""
from __future__ import annotations

import collections
import logging
import re

_buffer: collections.deque[str] = collections.deque(maxlen=500)
_SECRET = re.compile(r"(sk-ant-[A-Za-z0-9_\-]{4})[A-Za-z0-9_\-]+|(postgres(?:ql)?(?:\+\w+)?://[^:]+:)[^@]+@")


class _BufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            _buffer.append(_SECRET.sub(lambda m: (m.group(1) or m.group(2)) + "***" + ("@" if m.group(2) else ""), msg))
        except Exception:
            pass


def install() -> None:
    root = logging.getLogger()
    if any(isinstance(h, _BufferHandler) for h in root.handlers):
        return
    h = _BufferHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%d-%m %H:%M:%S"))
    h.setLevel(logging.INFO)
    root.addHandler(h)
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "botocore", "urllib3", "watchdog"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def lines() -> list[str]:
    return list(_buffer)
