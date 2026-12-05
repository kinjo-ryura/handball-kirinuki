"""切り抜きに使う場面を選ぶ。"""

from __future__ import annotations

from dataclasses import dataclass

from .scenes import Scene


@dataclass(frozen=True)
class Filter:
    pick: str | None = None  # "1,3,5-9"（一覧の番号）
    team: str | None = None  # チーム名の一部
    player: str | None = None  # 得点者の名前の一部（空白は無視）
    jersey: int | None = None
    half: int | None = None
    from_time: str | None = None  # 試合時計 mm:ss から
    to_time: str | None = None  # 試合時計 mm:ss まで

    def is_empty(self) -> bool:
        return all(v is None for v in vars(self).values())


def parse_pick(text: str) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            if lo > hi:
                raise ValueError(f"番号の範囲が逆です: {part}")
            out.update(range(lo, hi + 1))
        else:
            out.add(int(part))
    return out


def parse_minutes(text: str) -> float:
    m, s = text.split(":")
    return int(m) * 60 + int(s)


def _squash(text: str) -> str:
    return "".join(text.split())


def apply(scenes: list[Scene], f: Filter) -> list[Scene]:
    out = scenes
    if f.pick:
        wanted = parse_pick(f.pick)
        out = [s for s in out if s.no in wanted]
    if f.team:
        out = [s for s in out if f.team in s.team]
    if f.player:
        key = _squash(f.player)
        out = [s for s in out if s.scorer and key in _squash(s.scorer)]
    if f.jersey is not None:
        out = [s for s in out if s.jersey == f.jersey]
    if f.half is not None:
        out = [s for s in out if s.half == f.half]
    if f.from_time or f.to_time:
        lo = parse_minutes(f.from_time) if f.from_time else float("-inf")
        hi = parse_minutes(f.to_time) if f.to_time else float("inf")
        out = [s for s in out if s.match_seconds is not None and lo <= s.match_seconds <= hi]
    return out
