"""得点の場面（Scene）と、その一覧のファイル（scenes.csv）。

一覧の 1 行は 1 つの場面で、`video_id` の列でどの配信の場面かを持つ。試合ごとの一覧の行を集めた 1 つの一覧を
`kirinuki cut --scenes` に渡すと、試合をまたいで 1 本につなげる（handball-project#897）。
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, asdict
from pathlib import Path

from .youtube import video_id

HALF_SECONDS = 30 * 60

# 一覧のファイルの列。人が表計算ソフトで開いて読める順にする。
COLUMNS = ["no", "video_seconds", "video_time", "half", "match_time", "team", "score", "scorer", "jersey",
           "whistle_seconds", "source", "video_id", "comment"]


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
    # 審判が得点の笛を鳴らした動画の秒。試合データに載っている得点だけ。切り抜きを少なくとも笛まで流すのに使う
    whistle_seconds: float | None = None
    video_id: str | None = None  # どの配信の場面か（YouTube の動画 ID）
    comment: str | None = None  # その場面の間、画面に載せる一言（一覧に人が書く。handball-project#903）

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
                "whistle_seconds": "" if s.whistle_seconds is None else f"{s.whistle_seconds:.2f}",
                "video_id": s.video_id or "",
                "comment": s.comment or "",
            })


def read_scenes(path: Path) -> list[Scene]:
    """一覧を読む。要るのは `video_seconds` だけで、ほかの列は無くてもよい（得点でない場面の行を書き足せる）。

    `video_id` には配信の URL を書いてもよい（動画 ID に直す）。読めない行は ValueError。
    """
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    out = []
    for i, r in enumerate(rows, start=1):
        try:
            out.append(_row(r, i))
        except ValueError as e:
            raise ValueError(f"{path} の {i} 行目を読めません（{e}）") from None
    return out


def _row(r: dict, i: int) -> Scene:
    if not r.get("video_seconds"):
        raise ValueError("video_seconds の列がありません")
    vid = (r.get("video_id") or "").strip()
    return Scene(
        no=int(r["no"]) if r.get("no") else i,
        video_seconds=float(r["video_seconds"]),
        team=r.get("team") or "",
        score=r.get("score") or "",
        half=int(r["half"]) if r.get("half") else None,
        match_seconds=_parse_minutes(r.get("match_time") or ""),
        scorer=r.get("scorer") or None,
        jersey=int(r["jersey"]) if r.get("jersey") else None,
        source=r.get("source") or "match-data",
        whistle_seconds=float(r["whistle_seconds"]) if r.get("whistle_seconds") else None,
        video_id=video_id(vid) if vid else None,
        comment=(r.get("comment") or "").strip() or None,
    )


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
