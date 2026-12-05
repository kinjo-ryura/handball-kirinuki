"""YouTube の URL と動画 ID。"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def video_id(text: str) -> str:
    """URL（watch?v= / youtu.be / live / shorts）か 11 文字の ID から、動画 ID を取り出す。"""
    text = text.strip()
    if _ID.match(text):
        return text
    u = urlparse(text)
    host = (u.hostname or "").removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        cand = u.path.lstrip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com"):
        if u.path == "/watch":
            cand = (parse_qs(u.query).get("v") or [""])[0]
        else:
            parts = [p for p in u.path.split("/") if p]
            cand = parts[1] if len(parts) >= 2 and parts[0] in ("live", "shorts", "embed") else ""
    else:
        cand = ""
    if not _ID.match(cand):
        raise ValueError(f"YouTube の動画 ID を読み取れません: {text}")
    return cand


def watch_url(vid: str, seconds: float | None = None) -> str:
    url = f"https://www.youtube.com/watch?v={vid}"
    if seconds is not None and seconds > 0:
        url += f"&t={int(seconds)}s"
    return url
