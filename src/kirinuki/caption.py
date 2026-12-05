"""投稿に貼る文（必須の表記・配信の URL・場面の一覧）。"""

from __future__ import annotations

from .cut import Segment
from .rules import Rules
from .scenes import Scene
from .youtube import watch_url


def describe(scene: Scene) -> str:
    """1 本の得点を 1 行で。得点者が分からなければチームだけ（例「前半 01:40 7 山田 太郎（ホーム）1-0」「左 3-2」）。"""
    when = ""
    if scene.match_seconds is not None:
        when = ("前半 " if scene.half == 1 else "後半 " if scene.half == 2 else "") + scene.match_time + " "
    if not scene.scorer:
        return f"{when}{scene.team} {scene.score}"
    who = f"{scene.jersey} {scene.scorer}" if scene.jersey is not None else scene.scorer
    return f"{when}{who}（{scene.team}）{scene.score}"


def text(rules: Rules, video_id: str, home: str | None, away: str | None,
         scenes: list[Scene], segs: list[Segment]) -> str:
    """投稿の説明文の下書き。必須の表記は全部入れ、URL は切り抜いた最初の場面の位置を指す。"""
    first = segs[0].start if segs else None
    lines = []
    if home and away:
        lines.append(f"{rules.title} {home} vs {away}")
        lines.append("")
    lines += [describe(s) for s in sorted(scenes, key=lambda s: s.video_seconds)]
    lines.append("")
    lines += rules.required_text
    lines.append(watch_url(video_id, first))
    return "\n".join(lines) + "\n"


def notes(rules: Rules, total: float, match_total: float) -> str:
    """書き出したファイルの横に置く、守ることの確認。"""
    return "\n".join([
        f"この切り抜き: {total:.0f} 秒（上限 {rules.max_clip_seconds:.0f} 秒）",
        f"同じ試合から書き出した合計: {match_total:.0f} 秒（上限 {rules.max_match_seconds:.0f} 秒）",
        f"URL が要る投稿先: {'・'.join(rules.url_required_on)}（ほかは省いてよい）",
        "収益化はしない（動画ごとに止められるサービスでは止めてから投稿する）",
        f"決まりの全文: {rules.guideline_url}",
    ]) + "\n"
