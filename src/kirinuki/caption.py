"""投稿に入れる決まった文と配信の URL。

投稿の文そのものは作らない。何を書くかは投稿する人が決めるので、道具が出すのは決まりが求めるものだけ
（前は得点の一覧まで入れた下書きを .txt に書き、X の無料のアカウントの字数を超えていた。handball-project#882）。
"""

from __future__ import annotations

from .cut import Segment
from .rules import Rules
from .youtube import watch_url


def post_lines(rules: Rules, video_id: str, segs: list[Segment]) -> list[str]:
    """必須の表記と、切り抜いた最初の場面の位置を指す配信の URL。"""
    first = segs[0].start if segs else None
    return [*rules.required_text, watch_url(video_id, first)]


def post_block(rules: Rules, video_id: str, segs: list[Segment]) -> str:
    """コマンドの出力の最後に出す、投稿に入れるもの。エージェントはこれを書き換えずに利用者へ伝える。"""
    head = f"投稿に入れる（配信の URL が要るのは {'・'.join(rules.url_required_on)}。ほかは省いてよい）:"
    return "\n".join([head, *post_lines(rules, video_id, segs)])
