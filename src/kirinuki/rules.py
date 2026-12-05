"""大会ごとの切り抜きの決まり（長さ・必須の表記・期間・対象外の試合）と、書き出した長さの記録。"""

from __future__ import annotations

import json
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
    )


def today_jst() -> date:
    return datetime.now(JST).date()


class Ledger:
    """同じ試合から書き出した長さの合計を数える（1 人あたりの上限を守るため）。

    書き出したファイルの名前ごとに長さを持つ。同じ名前で書き直すと置き換わる。
    投稿しなかった切り抜きは `forget` で外す。
    """

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, dict[str, float]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def total(self, video_id: str, except_output: str | None = None) -> float:
        clips = self.data.get(video_id, {})
        return sum(sec for name, sec in clips.items() if name != except_output)

    def record(self, video_id: str, output: str, seconds: float) -> None:
        self.data.setdefault(video_id, {})[output] = round(seconds, 1)
        self._save()

    def forget(self, video_id: str, output: str) -> bool:
        clips = self.data.get(video_id, {})
        if output not in clips:
            return False
        del clips[output]
        self._save()
        return True

    def clips(self, video_id: str) -> dict[str, float]:
        return dict(self.data.get(video_id, {}))

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
