"""大会ごとの切り抜きの決まり（長さ・必須の表記・期間・対象外の試合）と、書き出した長さの記録。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from importlib import resources
from pathlib import Path

JST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class Rules:
    id: str
    title: str
    guideline_url: str
    max_clip_seconds: float
    max_match_seconds: float
    required_text: list[str]
    url_required_on: list[str]
    period_start: date
    period_end: date
    match_start: date
    match_end: date
    excluded_videos: dict[str, str] = field(default_factory=dict)  # 動画 ID → 理由
    url_in_reply_on: list[str] = field(default_factory=list)  # 配信の URL を、投稿の本文でなく返信に入れてもよい先

    def in_period(self, today: date) -> bool:
        """切り抜きを投稿できる期間か。"""
        return self.period_start <= today <= self.period_end

    def covers_match(self, played: date) -> bool:
        """この大会の試合の日か（前の年の大会など、同じ配信元のほかの試合を切らないため）。"""
        return self.match_start <= played <= self.match_end


def available() -> list[str]:
    return sorted(p.name.removesuffix(".json") for p in resources.files("kirinuki.guidelines").iterdir() if p.name.endswith(".json"))


def load(rule_id: str) -> Rules:
    path = resources.files("kirinuki.guidelines") / f"{rule_id}.json"
    if not path.is_file():
        raise SystemExit(f"決まり「{rule_id}」がありません。使えるもの: {', '.join(available())}")
    d = json.loads(path.read_text(encoding="utf-8"))
    return Rules(
        id=rule_id,
        title=d["title"],
        guideline_url=d["guidelineURL"],
        max_clip_seconds=float(d["maxClipSeconds"]),
        max_match_seconds=float(d["maxMatchSeconds"]),
        required_text=list(d["requiredText"]),
        url_required_on=list(d["urlRequiredOn"]),
        period_start=date.fromisoformat(d["period"]["start"]),
        period_end=date.fromisoformat(d["period"]["end"]),
        match_start=date.fromisoformat(d["matchDates"]["start"]),
        match_end=date.fromisoformat(d["matchDates"]["end"]),
        excluded_videos=dict(d.get("excludedVideos", {})),
        url_in_reply_on=list(d.get("urlInReplyOn", [])),
    )


def today_jst() -> date:
    return datetime.now(JST).date()


class Ledger:
    """同じ試合から書き出した長さの合計を数える（1 人あたりの上限を守るため）。

    書き出したファイルの名前ごとに長さを持つ。同じ名前で書き直すと置き換わる。
    投稿しなかった切り抜きは `forget` で外す。

    試合（動画 ID）ごとに `<folder>/<動画 ID>.json` の 1 ファイル。足す・外すは、そのたびにファイルを読み直して書く。
    全試合で 1 ファイルを持ち、読んでから書き出し（1 本約 1 分）の後に書き戻していたときは、
    その間にほかの cut が足した記録が消えた（handball-project#889）。
    """

    def __init__(self, folder: Path):
        self.folder = folder
        self._migrate(folder.with_suffix(".json"))

    def total(self, video_id: str, except_output: str | None = None) -> float:
        return sum(sec for name, sec in self.clips(video_id).items() if name != except_output)

    def record(self, video_id: str, output: str, seconds: float) -> None:
        clips = self.clips(video_id)
        clips[output] = round(seconds, 1)
        self._write(video_id, clips)

    def forget(self, video_id: str, output: str) -> bool:
        clips = self.clips(video_id)
        if output not in clips:
            return False
        del clips[output]
        self._write(video_id, clips)
        return True

    def clips(self, video_id: str) -> dict[str, float]:
        path = self._path(video_id)
        if not path.exists():
            return {}
        return dict(json.loads(path.read_text(encoding="utf-8")).get(video_id, {}))

    def _path(self, video_id: str) -> Path:
        return self.folder / f"{video_id}.json"

    def _write(self, video_id: str, clips: dict[str, float]) -> None:
        # 中身も動画 ID で引く。文字の大小を区別しないファイルシステム（macOS・Windows の既定）では、
        # 大小だけ違う 2 つの動画 ID が同じファイルになるので、ほかの ID の記録を残したまま書く
        path = self._path(video_id)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data[video_id] = clips
        self.folder.mkdir(parents=True, exist_ok=True)
        # 書きかけのファイルをほかの cut に読ませない（別の名前に書いてから置き換える）
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=f".{video_id}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.replace(tmp, path)

    def _migrate(self, old: Path) -> None:
        """全試合で 1 ファイルだった前の記録（`ledger.json`）を、試合ごとのファイルへ 1 度だけ移す。"""
        try:
            data: dict[str, dict[str, float]] = json.loads(old.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        for video_id, clips in data.items():
            self._write(video_id, {**clips, **self.clips(video_id)})
        old.unlink(missing_ok=True)  # 同時に動いたほかの cut が先に移していてもよい
