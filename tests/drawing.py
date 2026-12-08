"""テストのためのスコア表示を描く。暗い箱に明るい 7 セグの数字（配信の表示と同じ向き）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from kirinuki.scoreboard import Style

SEGMENTS = {
    0: "abcdef", 1: "bc", 2: "abdeg", 3: "abcdg", 4: "bcfg",
    5: "acdfg", 6: "acdefg", 7: "abc", 8: "abcdefg", 9: "abcdfg",
}
DIGIT_W, DIGIT_H, STROKE, GAP = 14, 26, 3, 4
BOX = (30, 30, 30)
INK = (235, 235, 235)

# 試験の様式（高さ 360 の画面）。左右別の箱と、ハイフンでつながる一体表示
SPLIT = Style("test-split", "試験の左右別の箱", 360, True, left=(40, 20, 50, 40), right=(110, 20, 50, 40))
COMBINED = Style("test-combined", "試験の一体表示", 360, True, rect=(40, 20, 120, 40))


def _fill(img, x, y, w, h):
    img[y:y + h, x:x + w] = INK


def draw_digit(img, x: int, y: int, d: int) -> None:
    w, h, t = DIGIT_W, DIGIT_H, STROKE
    half = h // 2
    seg = {
        "a": (x, y, w, t), "b": (x + w - t, y, t, half), "c": (x + w - t, y + half, t, h - half),
        "d": (x, y + h - t, w, t), "e": (x, y + half, t, h - half), "f": (x, y, t, half),
        "g": (x, y + half - t // 2, w, t),
    }
    for s in SEGMENTS[d]:
        _fill(img, *seg[s])


def draw_number(img, right_edge: int, y: int, n: int) -> None:
    """右端をそろえて 1〜2 桁を描く。"""
    for i, ch in enumerate(reversed(str(n))):
        draw_digit(img, right_edge - (i + 1) * DIGIT_W - i * GAP, y, int(ch))


def draw_score(img, style: Style, left: int, right: int) -> None:
    if style.rect is not None:
        x, y, w, h = style.rect
        img[y:y + h, x:x + w] = BOX
        cx, top = x + w // 2, y + (h - DIGIT_H) // 2
        draw_number(img, cx - 10, top, left)
        _fill(img, cx - 5, y + h // 2 - 1, 10, STROKE)  # ハイフン
        n = str(right)
        draw_number(img, cx + 10 + len(n) * DIGIT_W + (len(n) - 1) * GAP, top, right)
        return
    for rect, v in ((style.left, left), (style.right, right)):
        x, y, w, h = rect
        img[y:y + h, x:x + w] = BOX
        draw_number(img, x + w - 6, y + (h - DIGIT_H) // 2, v)


def slant_boxes(img, style: Style, k: float) -> None:
    """描いた表示の箱を斜体にする（上を右へ、高さあたり `k`）。"""
    import cv2

    for rect in (style.rect, style.left, style.right):
        if rect is None:
            continue
        x, y, w, h = rect
        m = np.float32([[1, -k, k * h / 2], [0, 1, 0]])
        img[y:y + h, x:x + w] = cv2.warpAffine(img[y:y + h, x:x + w].copy(), m, (w, h),
                                               flags=cv2.INTER_LINEAR, borderValue=BOX)


def blank_frame() -> np.ndarray:
    img = np.zeros((360, 640, 3), np.uint8)
    img[:] = (60, 120, 60)  # コートっぽい緑
    return img


def write_video(path: Path, frames: list[np.ndarray], fps: int) -> Path:
    import imageio_ffmpeg

    h, w = frames[0].shape[:2]
    proc = subprocess.Popen([
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
    ], stdin=subprocess.PIPE)
    for f in frames:
        proc.stdin.write(f.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0
    return path


def score_video(path: Path, style: Style, timeline: list[tuple[float, int, int] | tuple[float, None, None]],
                seconds: int, fps: int = 2) -> Path:
    """`timeline` = [(この秒から, 左, 右)]。左右が None の区間は表示を消す（リプレイの代わり）。"""
    frames = []
    for i in range(seconds * fps):
        t = i / fps
        state = [s for s in timeline if s[0] <= t][-1]
        img = blank_frame()
        if state[1] is not None:
            draw_score(img, style, state[1], state[2])
        frames.append(img)
    return write_video(path, frames, fps)
