"""配信されている試合データ（handball-match-data）から、得点の場面を取る。

試合データの形は https://github.com/kinjo-ryura/handball-match-data の SCHEMA.md。
使うのは動画モードの試合（`match.configuration.kind == "video"`）だけで、得点の秒は動画の秒（`videoClock`）。
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .scenes import HALF_SECONDS, Scene

BASE_URL = "https://raw.githubusercontent.com/kinjo-ryura/handball-match-data/main/"
USER_AGENT = "handball-kirinuki"

Fetch = Callable[[str], dict]


def fetch_json(path: str) -> dict:
    req = urllib.request.Request(BASE_URL + path, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.load(res)


def load_match(ref: str, fetch: Fetch = fetch_json) -> dict:
    """試合を 1 つ読む。手元のファイルのパスか、配信の slug（`2025-12-21-5c775e8b` など）。"""
    p = Path(ref)
    if p.suffix == ".json" and p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return fetch(f"matches/{ref}.json")


def video_id_of(match: dict) -> str | None:
    conf = match.get("match", {}).get("configuration") or {}
    if conf.get("kind") != "video":
        return None
    src = ((conf.get("video") or {}).get("source")) or {}
    return src.get("externalID") if src.get("provider") == "youtube" else None


@dataclass(frozen=True)
class Found:
    """配信の試合データで見つかった試合。"""

    slug: str
    match: dict
    label: str  # 投稿に出す試合の名前。例「男子1回戦 富山ドリームスvs順天堂大学」（回戦は大会の一覧にある試合だけ）


def candidates(fetch: Fetch = fetch_json) -> dict[str, str]:
    """動画つきの試合の slug → 部門と回戦（例「男子1回戦」。無ければ空）。注目の試合と大会の一覧から集める。"""
    out: dict[str, str] = {}
    for m in fetch("matches/index.json").get("matches", []):
        if m.get("hasVideo"):
            out.setdefault(m["slug"], "")
    for comp in fetch("competitions/index.json").get("competitions", []):
        for div in comp.get("divisions", []):
            for m in fetch(f"competitions/{div['id']}.json").get("matches", []):
                if m.get("hasVideo"):
                    # 注目の試合にも載る試合は、大会の一覧の回戦を使う
                    out[m["slug"]] = out.get(m["slug"]) or f"{div.get('title', '')}{m.get('round', '')}"
    return out


def find_by_videos(video_ids: list[str], fetch: Fetch = fetch_json) -> dict[str, Found]:
    """YouTube の動画 ID で試合を探す。見つかった ID だけを返す。試合のファイルは 1 回ずつしか開かない。"""
    wanted, out = set(video_ids), {}
    if not wanted:
        return out
    for slug, stage in candidates(fetch).items():
        match = fetch(f"matches/{slug}.json")
        vid = video_id_of(match)
        if vid in wanted and vid not in out:
            out[vid] = Found(slug, match, match_label(match, stage))
            if len(out) == len(wanted):
                break
    return out


def match_date(match: dict) -> date | None:
    """試合の日（日本時間）。日付だけの試合は `T00:00:00Z` で書かれている。"""
    text = match.get("match", {}).get("date")
    if not text:
        return None
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=9))).date()


def _video_seconds(anchor: dict) -> float | None:
    vc = anchor.get("videoClock")
    return None if vc is None else float(vc["elapsedSeconds"])


def _phases(match: dict) -> list[tuple[float, float]]:
    out = []
    for f in match.get("facts", []):
        p = f["payload"]
        if p["kind"] == "control" and p["control"]["kind"] == "phaseStart":
            a = p["control"]["anchor"]
            start, end = _video_seconds(a), a.get("endVideoElapsedSeconds")
            if start is not None and end is not None:
                out.append((start, float(end)))
    return sorted(out)


def _stoppages(match: dict) -> list[tuple[float, float]]:
    out = []
    for f in match.get("facts", []):
        p = f["payload"]
        if p["kind"] == "control" and p["control"]["kind"] == "stoppage":
            a = p["control"]["anchor"]
            start, end = _video_seconds(a), a.get("endVideoElapsedSeconds")
            if start is not None and end is not None:
                out.append((start, float(end)))
    return out


def match_clock(t: float, phases: list[tuple[float, float]], stoppages: list[tuple[float, float]]) -> tuple[int, float] | None:
    """動画の秒 → (ハーフ, 試合時計の通算秒)。ハーフの外なら None。"""
    for i, (start, end) in enumerate(phases):
        if start <= t <= end:
            stopped = sum(max(0.0, min(e, t) - max(s, start)) for s, e in stoppages)
            return i + 1, i * HALF_SECONDS + (t - start) - stopped
    return None


def scenes_from_match(match: dict) -> list[Scene]:
    """試合の得点を、動画の秒の順に Scene にする。スコアは得点を順に数えて付ける。"""
    teams = match["teams"]
    names = {k: teams[k]["name"] for k in ("home", "away")}
    players = {
        p["key"]: (p.get("name"), p.get("jerseyNumber"))
        for k in ("home", "away")
        for p in teams[k].get("players", [])
    }
    phases, stoppages = _phases(match), _stoppages(match)
    vid = video_id_of(match)

    goals = []
    for f in match.get("facts", []):
        p = f["payload"]
        if p["kind"] != "play" or p["play"]["kind"] != "goal":
            continue
        t = _video_seconds(p["play"]["anchor"])
        if t is None or p["play"].get("teamKey") not in names:
            continue
        whistle = p["play"].get("whistleVideoElapsedSeconds")
        goals.append((t, p["play"]["teamKey"], p["play"].get("playerKey"),
                      None if whistle is None else float(whistle)))
    goals.sort(key=lambda g: g[0])

    score = {"home": 0, "away": 0}
    out = []
    for no, (t, team, player, whistle) in enumerate(goals, start=1):
        score[team] += 1
        name, jersey = players.get(player, (None, None)) if player else (None, None)
        clock = match_clock(t, phases, stoppages)
        out.append(Scene(
            no=no,
            video_seconds=t,
            team=names[team],
            score=f"{score['home']}-{score['away']}",
            half=clock[0] if clock else None,
            match_seconds=clock[1] if clock else None,
            scorer=name,
            jersey=jersey,
            source="match-data",
            whistle_seconds=whistle,
            video_id=vid,
        ))
    return out


def team_names(match: dict) -> tuple[str, str]:
    return match["teams"]["home"]["name"], match["teams"]["away"]["name"]


def match_label(match: dict, stage: str = "") -> str:
    """投稿に出す試合の名前（「男子1回戦 AvsB」。`stage` が無ければ「AvsB」）。"""
    home, away = team_names(match)
    return f"{stage} {home}vs{away}" if stage else f"{home}vs{away}"
