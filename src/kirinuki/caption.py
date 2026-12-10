"""投稿に入れる決まった文と配信の URL。

投稿の文そのものは作らない。何を書くかは投稿する人が決めるので、道具が出すのは決まりが求めるものだけ
（前は得点の一覧まで入れた下書きを .txt に書き、X の無料のアカウントの字数を超えていた）。
"""

from __future__ import annotations

from dataclasses import dataclass

from .rules import Rules
from .youtube import watch_url


@dataclass(frozen=True)
class Source:
    """切り抜きに使った配信 1 本。"""

    video_id: str
    start: float | None  # その配信から切り抜いた最初の場面の秒
    label: str | None = None  # 試合の名前（「男子1回戦 AvsB」）。試合データに無い試合は None


def post_lines(rules: Rules, sources: list[Source]) -> list[str]:
    """必須の表記と、配信ごとに切り抜いた最初の場面の位置を指す URL。

    配信が 2 本以上なら、どの URL がどの試合かを URL の前の行に書く（handball-project#897）。
    """
    if len(sources) == 1:
        return [*rules.required_text, watch_url(sources[0].video_id, sources[0].start)]
    lines = list(rules.required_text)
    for s in sources:
        if s.label:
            lines.append(s.label)
        lines.append(watch_url(s.video_id, s.start))
    return lines


def post_block(rules: Rules, sources: list[Source]) -> str:
    """コマンドの出力の最後に出す、投稿に入れるもの。エージェントはこれを書き換えずに利用者へ伝える。"""
    where = [f"配信の URL が要るのは {'・'.join(rules.url_required_on)}"]
    if rules.url_in_reply_on:
        where.append(f"{'・'.join(rules.url_in_reply_on)} は投稿への返信に入れてもよい")
    where.append("ほかは省いてよい")
    return "\n".join([f"投稿に入れる（{'。'.join(where)}）:", *post_lines(rules, sources)])
