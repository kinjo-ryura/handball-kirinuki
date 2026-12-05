"""得点の場面（Scene）と、その一覧のファイル（scenes.csv）。"""

from __future__ import annotations

import csv
from dataclasses import dataclass, asdict
from pathlib import Path

HALF_SECONDS = 30 * 60

# 一覧のファイルの列。人が表計算ソフトで開いて読める順にする。
COLUMNS = ["no", "video_seconds", "video_time", "half", "match_time", "team", "score", "scorer", "jersey", "source"]


@dataclass(frozen=True)
class Scene:
    """1 本の得点。`video_seconds` は配信の動画の何秒目にシュートが入ったか。"""

    no: int
    video_seconds: float
    team: str
    score: str  # 得点が入った後のスコア（左がホーム）。例 "12-11"
    half: int | None = None  # 1 = 前半, 2 = 後半。分からなければ None
    match_seconds: float | None = None  # 試合時計（試合の頭からの通算秒）
    scorer: str | None = None
    jersey: int | None = None
    source: str = "match-data"  # match-data / score-display

    @property
    def video_time(self) -> str:
        return format_clock(self.video_seconds)

    @property
    def match_time(self) -> str:
        return "" if self.match_seconds is None else format_minutes(self.match_seconds)


def format_clock(seconds: float) -> str:
    """動画の位置を h:mm:ss で。"""
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}"


def format_minutes(seconds: float) -> str:
    """試合時計を mm:ss で（後半は 30:00 から数える）。"""
    s = int(seconds)
    m, sec = divmod(s, 60)
    return f"{m:02d}:{sec:02d}"


def write_scenes(path: Path, scenes: list[Scene]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for s in scenes:
            w.writerow({
                "no": s.no,
                "video_seconds": f"{s.video_seconds:.1f}",
                "video_time": s.video_time,
                "half": "" if s.half is None else s.half,
                "match_time": s.match_time,
                "team": s.team,
                "score": s.score,
                "scorer": s.scorer or "",
                "jersey": "" if s.jersey is None else s.jersey,
                "source": s.source,
            })


def read_scenes(path: Path) -> list[Scene]:
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        out.append(Scene(
            no=int(r["no"]),
            video_seconds=float(r["video_seconds"]),
            team=r["team"],
            score=r["score"],
            half=int(r["half"]) if r.get("half") else None,
            match_seconds=_parse_minutes(r.get("match_time") or ""),
            scorer=r.get("scorer") or None,
            jersey=int(r["jersey"]) if r.get("jersey") else None,
            source=r.get("source") or "match-data",
        ))
    return out


def _parse_minutes(text: str) -> float | None:
    if not text:
        return None
    m, s = text.split(":")
    return int(m) * 60 + int(s)


def as_dict(scene: Scene) -> dict:
    d = asdict(scene)
    d["video_time"] = scene.video_time
    d["match_time"] = scene.match_time
    return d
