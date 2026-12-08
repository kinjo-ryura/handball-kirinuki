"""スコア表示の数字を読む（LCD 風の固定字形を、7 セグメントの点灯で復号する）。

入力は `prepare` で切り出した灰色の画像（白地に暗い数字・高さ 40px）。

- 一体表示（`11- 6` のようにハイフンでつながる）は `decode_score`。ハイフンを列の帯占有で見つけ、
  その左右を連結成分で桁に割る
- 分離表示（左右が別の箱）は `decode_field`。桁はインクの無い列で割る（`1` が上下 2 つに割れて
  描かれる字形でも 1 桁にまとまる）

読めないときは None を返す。誤って読むより、読まずに捨てるほうを選ぶ（変化点の検出が、
3 回以上続いた値しか信じないので、捨てた読みは結果を壊さない）。
"""

from __future__ import annotations

import cv2
import numpy as np

TARGET_HEIGHT = 40

# 7 セグの真理値表: (a 上, b 右上, c 右下, d 下, e 左下, f 左上, g 中) の点灯 → 数字。
# 標準の字形に、この種の表示で見た 7（下のセグメント付き）・6（上が無い）・9（下が無い）を足してある。
# 足した 3 つはどれも標準の表で使っていないビット列なので、ほかの数字と取り違えない。
_TRUTH = {
    (1, 1, 1, 1, 1, 1, 0): 0, (0, 1, 1, 0, 0, 0, 0): 1,
    (1, 1, 0, 1, 1, 0, 1): 2, (1, 1, 1, 1, 0, 0, 1): 3,
    (0, 1, 1, 0, 0, 1, 1): 4, (1, 0, 1, 1, 0, 1, 1): 5,
    (1, 0, 1, 1, 1, 1, 1): 6, (1, 1, 1, 0, 0, 0, 0): 7,
    (1, 1, 1, 1, 1, 1, 1): 8, (1, 1, 1, 1, 0, 1, 1): 9,
    (1, 1, 1, 1, 0, 0, 0): 7, (0, 0, 1, 1, 1, 1, 1): 6, (1, 1, 1, 0, 0, 1, 1): 9,
}
_SEG = {"a": (0.50, 0.08), "b": (0.82, 0.28), "c": (0.82, 0.72), "d": (0.50, 0.92),
        "e": (0.15, 0.70), "f": (0.15, 0.28), "g": (0.50, 0.48)}
_ORDER = "abcdefg"
_NORM = (18, 26)   # 1 桁を正規化する大きさ（幅, 高さ）
_SEG_ON = 0.35     # セグメントが点いているとみなす点灯率
_MIN_LIT = 12      # 桁とみなす最小の点灯 px

MIN_AREA = 8              # これ未満の成分はノイズ
DIGIT_MIN_H = 0.50        # 桁とみなす最小の高さ（画像の高さ比）
HYPHEN_BAND = (0.25, 0.75)  # この帯の外（上・下）にインクが無い列がハイフン
EDGE_BAR_W = 6            # 右端に張り付く枠線とみなす最大の幅(px)


def prepare(frame, rect: tuple[int, int, int, int], invert: bool):
    """フレームから矩形を切り出し、灰色・高さ 40px（・白地に暗い数字）にする。"""
    x, y, w, h = rect
    crop = frame[y:y + h, x:x + w]
    if crop.size == 0:
        return None
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    scale = TARGET_HEIGHT / g.shape[0]
    interp = cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA
    g = cv2.resize(g, None, fx=scale, fy=scale, interpolation=interp)
    return cv2.bitwise_not(g) if invert else g


def unslant(gray, k: float):
    """斜体の数字を立てる（上を左へ、下を右へ。高さあたり `k` ずらす）。`prepare` の後の白地の画像に使う。

    斜体では隣り合う桁の列が重なり、インクの無い列で桁に割れなくなる（2026 年 12 月の日本選手権の表示）。
    """
    h, w = gray.shape
    m = np.float32([[1, k, -k * h / 2], [0, 1, 0]])
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)


def _sample(dig, fx, fy, rx=0.18, ry=0.11) -> float:
    h, w = dig.shape
    cx, cy = int(fx * w), int(fy * h)
    x0, x1 = max(0, cx - max(1, int(rx * w))), min(w, cx + max(1, int(rx * w)) + 1)
    y0, y1 = max(0, cy - max(1, int(ry * h))), min(h, cy + max(1, int(ry * h)) + 1)
    r = dig[y0:y1, x0:x1]
    return float((r > 0).mean()) if r.size else 0.0


def decode_digit(sub) -> int | None:
    """1 桁ぶんの 2 値画像を数字にする。細いものは 1。"""
    ys, xs = np.where(sub > 0)
    if len(xs) < _MIN_LIT:
        return None
    dig = sub[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h0, w0 = dig.shape
    if h0 < 10:
        return None
    if w0 / h0 < 0.40:
        return 1
    dg = (cv2.resize(dig, _NORM, interpolation=cv2.INTER_AREA) > 0).astype(np.uint8)
    bits = tuple(1 if _sample(dg, *_SEG[s]) > _SEG_ON else 0 for s in _ORDER)
    return _TRUTH.get(bits)


def _binarize(gray):
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    mask[:4, :] = 0  # 箱の上の枠の写り込み
    return mask


def _components(mask):
    n, _, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
    out = []
    for k in range(1, n):
        x, y, w, h, area = stats[k]
        if area >= MIN_AREA:
            out.append((x, y, w, h, area, cents[k][0], cents[k][1]))
    return out


def _runs(flags) -> list[tuple[int, int]]:
    runs, start = [], None
    for i, v in enumerate(flags):
        if v and start is None:
            start = i
        elif not v and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(flags)))
    return runs


def _hyphen_span(mask) -> tuple[int, int] | None:
    """ハイフンの列の範囲。上の帯にも下の帯にもインクが無い列の塊で、縦に薄いもの。

    連結成分で探すと、桁が太い字形でハイフンが隣の桁とくっついて見つからなくなる。
    """
    H = mask.shape[0]
    ink = mask > 0
    top = ink[:int(H * HYPHEN_BAND[0])].any(axis=0)
    bot = ink[int(H * HYPHEN_BAND[1]):].any(axis=0)
    hyph = ink.any(axis=0) & ~top & ~bot

    def ink_height(a: int, b: int) -> int:
        rows = np.where(ink[:, a:b].any(axis=1))[0]
        return int(rows.max() - rows.min() + 1) if len(rows) else 0

    # 小さい字形の 4 の左半分も上下の帯に届かないので、縦の厚みでも絞る
    runs = [(a, b) for a, b in _runs(hyph) if b - a >= 3 and ink_height(a, b) <= H * 0.2]
    return runs[0] if len(runs) == 1 else None


def decode_score(gray) -> tuple[int, int] | None:
    """一体表示（`11- 6`）から (左, 右) を読む。"""
    mask = _binarize(gray)
    H, W = mask.shape
    span = _hyphen_span(mask)
    if span is None:
        return None
    hx = (span[0] + span[1]) / 2
    mask[:, span[0]:span[1]] = 0  # ハイフンを消してから桁に割る
    digits = [c for c in _components(mask)
              if c[3] >= H * DIGIT_MIN_H and not (c[0] >= W - EDGE_BAR_W and c[2] <= EDGE_BAR_W)]
    left = sorted((c for c in digits if c[5] < hx), key=lambda c: c[5])
    right = sorted((c for c in digits if c[5] > hx), key=lambda c: c[5])
    if not (1 <= len(left) <= 2) or not (1 <= len(right) <= 2):
        return None

    def field(cs) -> int | None:
        vals = []
        for x, y, w, h, *_ in cs:
            d = decode_digit(mask[y:y + h, x:x + w])
            if d is None:
                return None
            vals.append(d)
        return vals[0] * 10 + vals[1] if len(vals) == 2 else vals[0]

    lv, rv = field(left), field(right)
    return None if lv is None or rv is None else (lv, rv)


def decode_field(gray) -> int | None:
    """分離表示の片側（1〜2 桁）を読む。画像の端に接する列の塊は箱の枠とみなして捨てる。"""
    mask = _binarize(gray)
    H, W = mask.shape
    runs = [(a, b) for a, b in _runs((mask > 0).any(axis=0)) if a > 0 and b < W]
    digits = []
    for a, b in runs:
        rows = np.where(mask[:, a:b].any(axis=1))[0]
        if len(rows) and rows.max() - rows.min() + 1 >= H * DIGIT_MIN_H:
            digits.append((a, b, int(rows.min()), int(rows.max())))
    if not (1 <= len(digits) <= 2):
        return None
    vals = []
    for a, b, y0, y1 in digits:
        d = decode_digit(mask[y0:y1 + 1, a:b])
        if d is None:
            return None
        vals.append(d)
    return vals[0] * 10 + vals[1] if len(vals) == 2 else vals[0]
