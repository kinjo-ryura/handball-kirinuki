"""配信の画面のスコア表示から、得点の場面を拾う（試合データが無い試合のため）。

1. 様式（スコア表示の位置と形）を選ぶ。登録した様式で動画の数か所を読み、いちばん読めたものを採る
2. 動画全体を一定の間隔で読み、(秒, 左, 右) の列にする
3. 同じ値が 3 回以上続いた塊（プラトー）だけを信じ、左右ともスコアが減らない、読み数のいちばん多い
   プラトーの並びを採る。並びに乗らないプラトーは読み違いとして捨てる
4. 並びの変わり目が得点。得点の秒は、スコア表示が変わった秒の 3 秒前とする
   （表示はシュートより遅れて変わる。この種の配信で、投げた秒の ±2 秒に 9 割以上が入った値）

得点者は分からない。チームは表示の左右で示す。
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from importlib import resources
from pathlib import Path

# 配信の動画は h264 の参照の欠けを毎フレームのように警告する（読みには効かない）。OpenCV が動画を開く前に黙らせる
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")

import numpy as np  # noqa: E402

from . import digits  # noqa: E402
from .cut import ffmpeg_exe  # noqa: E402
from .scenes import Scene  # noqa: E402

SCAN_INTERVAL = 5 / 3        # 読む間隔(秒)。下の閾値はこの間隔で確かめた
MIN_RUN = 3                  # プラトーとみなす最小の連続読み数
ANCHOR_WEIGHT = 10 ** 6      # 試合は 0-0 から始まる（規則なので、観測より強い重みで置く）
LEAD_SECONDS = 3.0           # スコア表示が変わった秒から、得点の秒へ戻す量
BLACKOUT_MIN_SECONDS = 5.0   # 表示が消えた（リプレイ）とみなす読みの途切れの幅
BLACKOUT_MAX_SECONDS = 30.0
# 様式が合っているかの 2 つの関門。登録した様式の配信 8 本では、読めた割合 65〜98%・鎖に乗った読み 92% 以上。
# 登録していない配信では、読めた割合 0〜20%（たまたま似た位置に数字がある配信で 62%）・鎖に乗った読み 45% 前後。
# 1 本に 2 試合が入った配信は、途中でスコアが 0 に戻るので鎖に乗った読みが 63% になる（これも止める）
MIN_READ_RATE = 0.5          # 様式を選ぶとき、これより読めなければ「登録していない表示」とする
MIN_FIT = 0.8                # 読みのうち、得点の並びに乗った割合がこれより低ければ「様式が合っていない」とする


@dataclass(frozen=True)
class Style:
    """スコア表示の様式。位置は高さ `reference_height` の画面での px の `[x, y, 幅, 高さ]`（手元の動画の大きさに合わせて伸ばす）。

    様式は `styles/` の JSON 1 つ。`invert` は明るい数字が暗い地に載る表示で true。数字は 7 セグメントの字形として読む。
    `slant` は斜体の傾き（高さあたりの横のずれ。省略は 0）で、読む前に数字を立てる。
    足したら、その配信の動画で `kirinuki scenes --video` を回し、最後のスコアが合うことを確かめる。
    """

    id: str
    title: str
    reference_height: int
    invert: bool
    rect: tuple[int, int, int, int] | None = None      # 一体表示
    left: tuple[int, int, int, int] | None = None      # 分離表示の左
    right: tuple[int, int, int, int] | None = None     # 分離表示の右
    slant: float = 0.0                                 # 斜体の傾き（0 は立った字）

    def scaled(self, frame_height: int) -> "Style":
        k = frame_height / self.reference_height

        def s(r):
            return None if r is None else tuple(int(round(v * k)) for v in r)

        return replace(self, reference_height=frame_height, rect=s(self.rect), left=s(self.left), right=s(self.right))

    def shifted(self, dx: int, dy: int) -> "Style":
        def m(r):
            return None if r is None else (r[0] + dx, r[1] + dy, r[2], r[3])

        return replace(self, rect=m(self.rect), left=m(self.left), right=m(self.right))

    def _prepare(self, frame, rect):
        g = digits.prepare(frame, rect, self.invert)
        return digits.unslant(g, self.slant) if g is not None and self.slant else g

    def read(self, frame) -> tuple[int, int] | None:
        """1 枚のフレームから (左, 右) を読む。"""
        if self.rect is not None:
            g = self._prepare(frame, self.rect)
            return None if g is None else digits.decode_score(g)
        gl = self._prepare(frame, self.left)
        gr = self._prepare(frame, self.right)
        if gl is None or gr is None:
            return None
        lv, rv = digits.decode_field(gl), digits.decode_field(gr)
        return None if lv is None or rv is None else (lv, rv)


def styles() -> list[Style]:
    out = []
    for p in sorted(resources.files("kirinuki.styles").iterdir(), key=lambda p: p.name):
        if not p.name.endswith(".json"):
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        out.append(Style(
            id=p.name.removesuffix(".json"),
            title=d["title"],
            reference_height=int(d["referenceHeight"]),
            invert=bool(d["invert"]),
            rect=tuple(d["rect"]) if "rect" in d else None,
            left=tuple(d["left"]) if "left" in d else None,
            right=tuple(d["right"]) if "right" in d else None,
            slant=float(d.get("slant", 0.0)),
        ))
    return out


# ---- 動画を読む -------------------------------------------------------------------------------

def _open(video: Path):
    import cv2

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"動画を開けません: {video}")
    return cap


def video_info(video: Path) -> tuple[float, int]:
    """(長さの秒, フレームの高さ)。"""
    import cv2

    cap = _open(video)
    try:
        n, fps = cap.get(cv2.CAP_PROP_FRAME_COUNT), cap.get(cv2.CAP_PROP_FPS) or 30.0
        return n / fps, int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()


def frames_at(video: Path, times: list[float]) -> Iterator[tuple[int, object]]:
    """指定の秒へ順に頭出しして (実際の秒, フレーム) を返す。同じ秒に着いたものは 1 回だけ。"""
    import cv2

    cap = _open(video)
    seen: set[int] = set()
    try:
        for t in sorted(times):
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if not ok:
                continue
            sec = int(round(cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0))
            if sec in seen:
                continue
            seen.add(sec)
            yield sec, frame
    finally:
        cap.release()


def choose_style(video: Path, candidates: list[Style], samples: int = 40) -> tuple[Style, float]:
    """動画の中ほど（2〜8 割）を `samples` か所読み、いちばん読めた様式と読めた割合を返す。"""
    duration, height = video_info(video)
    times = [duration * (0.2 + 0.6 * i / max(1, samples - 1)) for i in range(samples)]
    scaled = [s.scaled(height) for s in candidates]
    hits = [0] * len(scaled)
    n = 0
    for _, frame in frames_at(video, times):
        n += 1
        for i, s in enumerate(scaled):
            if s.read(frame) is not None:
                hits[i] += 1
    if n == 0:
        raise SystemExit(f"動画からフレームを読めません: {video}")
    best = max(range(len(scaled)), key=lambda i: hits[i])
    return candidates[best], hits[best] / n


def scan(video: Path, style: Style, interval: float = SCAN_INTERVAL,
         progress: Callable[[float, float], None] | None = None) -> list[tuple[int, int, int]]:
    """動画を頭から流して `interval` 秒おきに読み、(秒, 左, 右) の昇順の列を返す。

    頭出しを繰り返すより、ffmpeg で頭から流して表示のあたりだけを切り出すほうが速い
    （720p の 2 時間半で、頭出し 10 分に対して 3.5 分。360p なら 30 秒ほど）。
    """
    duration, height = video_info(video)
    s = style.scaled(height)
    rects = [r for r in (s.rect, s.left, s.right) if r is not None]
    x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
    x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
    w, h = x1 - x0, y1 - y0
    local = s.shifted(-x0, -y0)
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", str(video), "-an", "-sn",
           # round=up: n 枚目に「n × 間隔 秒より前で最後のフレーム」を採る。既定（near）だと間隔の半分だけ後ろの
           # フレームが来て、得点の秒が 1 秒ほど早い側へずれた（第77回の決勝で中央値 -1.0 秒）
           "-vf", f"fps={1 / interval}:round=up,format=bgr24,crop={w}:{h}:{x0}:{y0}",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    size = w * h * 3
    reads = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        n = 0
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            v = local.read(frame)
            if v is not None:
                reads.append((int(round(n * interval)), v[0], v[1]))
            n += 1
            if progress and n % 300 == 0:
                progress(n * interval, duration)
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg で動画を読めませんでした（終了コード {proc.returncode}）: {video}")
    return reads


# ---- 読みから得点を組む（映像に触れない） ----------------------------------------------------------

@dataclass(frozen=True)
class Plateau:
    first: int
    last: int
    left: int
    right: int
    weight: int


@dataclass(frozen=True)
class Change:
    wall: int        # スコア表示が変わったとみなす秒
    prev_wall: int   # 前の値を最後に読んだ秒（本当の変化はこの間にある）
    left: int
    right: int


def _anchor() -> Plateau:
    """鎖の起点の 0-0。どの読みよりも前（-1 秒）に置く（0 秒から読める動画で、最初の 0-0 を鎖に乗せるため）。"""
    return Plateau(-1, -1, 0, 0, ANCHOR_WEIGHT)


def plateaus(reads: list[tuple[int, int, int]], min_run: int = MIN_RUN) -> list[Plateau]:
    out, i = [], 0
    while i < len(reads):
        j = i
        while j < len(reads) and reads[j][1:] == reads[i][1:]:
            j += 1
        if j - i >= min_run:
            out.append(Plateau(reads[i][0], reads[j - 1][0], reads[i][1], reads[i][2], j - i))
        i = j
    return out


def best_chain(plats: list[Plateau]) -> list[Plateau]:
    """左右ともに減らない、読み数の合計がいちばん多いプラトーの並び。"""
    if not plats:
        return []
    best = [p.weight for p in plats]
    prev = [-1] * len(plats)
    for i, pi in enumerate(plats):
        for j in range(i):
            pj = plats[j]
            if (pj.last < pi.first and pi.left >= pj.left and pi.right >= pj.right
                    and best[j] + pi.weight > best[i]):
                best[i] = best[j] + pi.weight
                prev[i] = j
    i = max(range(len(plats)), key=lambda k: best[k])
    out = []
    while i != -1:
        out.append(plats[i])
        i = prev[i]
    return out[::-1]


def changes(reads: list[tuple[int, int, int]]) -> list[Change]:
    chain = best_chain([_anchor()] + plateaus(reads))
    out = []
    for p, q in zip(chain, chain[1:]):
        if (q.left, q.right) != (p.left, p.right):
            out.append(Change(q.first, p.last, q.left, q.right))
    return _refine(out, reads)


def _refine(chs: list[Change], reads: list[tuple[int, int, int]]) -> list[Change]:
    """変化の秒を前へ詰める。並びは変えず、秒だけを動かす。

    - 前の値の最後の読みと新しい値のプラトーの間に、新しい値の読みが既にあれば（3 回続かずに
      プラトーにならなかっただけ）、その最初の秒へ
    - 間に読みの途切れ（リプレイで表示が消えた）があれば、その途切れの始まりへ（得点はリプレイより前）
    """
    by_sec = {s: (a, b) for s, a, b in reads}
    secs = sorted(by_sec)
    gaps = sorted(b - a for a, b in zip(secs, secs[1:]))
    step = gaps[len(gaps) // 2] if gaps else 1
    floor = max(BLACKOUT_MIN_SECONDS, 3 * step)
    out = []
    for ch in chs:
        win = [s for s in secs if ch.prev_wall < s < ch.wall]
        state, old = (ch.left, ch.right), by_sec.get(ch.prev_wall)
        early = [s for s in win if by_sec[s] == state
                 and not any(t > s and by_sec[t] == old for t in win)]
        if early:
            out.append(Change(min(early), ch.prev_wall, ch.left, ch.right))
            continue
        last_old = max((s for s in win if by_sec[s] == old), default=ch.prev_wall)
        pts = [last_old] + [s for s in win if s > last_old] + [ch.wall]
        g0, g1 = max(zip(pts, pts[1:]), key=lambda p: p[1] - p[0])
        if floor <= g1 - g0 <= BLACKOUT_MAX_SECONDS:
            out.append(Change(g0, ch.prev_wall, ch.left, ch.right))
            continue
        out.append(ch)
    return out


def scenes_from_reads(reads: list[tuple[int, int, int]], left_name: str, right_name: str,
                      lead: float = LEAD_SECONDS) -> list[Scene]:
    """変化ごとに得点を並べる。1 回の変化で 2 点以上進んだとき（間の値を読み落とした）は、同じ秒に点数ぶん並べる。"""
    out: list[Scene] = []
    left = right = 0
    for ch in changes(reads):
        t = max(0.0, ch.wall - lead)
        while (left, right) != (ch.left, ch.right):
            if left < ch.left:
                left += 1
                team = left_name
            else:
                right += 1
                team = right_name
            out.append(Scene(no=len(out) + 1, video_seconds=t, team=team, score=f"{left}-{right}",
                             source="score-display"))
    return out


def fit(reads: list[tuple[int, int, int]]) -> float:
    """読みのうち、採ったプラトーの並びに乗った割合。様式が合っていれば 9 割を超える。"""
    if not reads:
        return 0.0
    chain = best_chain([_anchor()] + plateaus(reads))
    return sum(p.weight for p in chain[1:]) / len(reads)


# ---- 動画から場面まで ------------------------------------------------------------------------------

class Unreadable(Exception):
    """登録した様式では、この動画のスコア表示を読めない。"""

    def __init__(self, reason: str, style: Style | None, value: float):
        super().__init__(reason)
        self.reason, self.style, self.value = reason, style, value


def _cache_path(cache_dir: Path, vid: str, style: Style) -> Path:
    return cache_dir / f"{vid}.{style.id}.csv"


def _load_cache(path: Path) -> list[tuple[int, int, int]] | None:
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return [(int(r["seconds"]), int(r["left"]), int(r["right"])) for r in csv.DictReader(f)]


def _save_cache(path: Path, reads: list[tuple[int, int, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seconds", "left", "right"])
        w.writerows(reads)


def read_video(video: Path, vid: str, left_name: str, right_name: str, *,
               style_id: str | None = None, cache_dir: Path | None = None,
               progress: Callable[[int, int], None] | None = None) -> tuple[list[Scene], Style]:
    """動画のスコア表示を読んで得点の場面にする。読みは `cache_dir` に動画 ID ごとに残し、2 回目からは読み直さない。"""
    registered = styles()
    if style_id is not None:
        found = [s for s in registered if s.id == style_id]
        if not found:
            raise SystemExit(f"様式 {style_id} はありません。ある様式: {', '.join(s.id for s in registered)}")
        style, rate = choose_style(video, found)
    else:
        style, rate = choose_style(video, registered)
    if rate < MIN_READ_RATE:
        raise Unreadable("read-rate", style, rate)
    path = _cache_path(cache_dir, vid, style) if cache_dir else None
    reads = _load_cache(path) if path else None
    if reads is None:
        reads = scan(video, style, progress=progress)
        if path:
            _save_cache(path, reads)
    f = fit(reads)
    if f < MIN_FIT:
        raise Unreadable("fit", style, f)
    return scenes_from_reads(reads, left_name, right_name), style
