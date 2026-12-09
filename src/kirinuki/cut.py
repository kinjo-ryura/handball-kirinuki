"""場面の前後を切り出し、1 本の動画につなぐ（ffmpeg）。"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .scenes import Scene


@dataclass(frozen=True)
class Segment:
    start: float
    end: float

    @property
    def seconds(self) -> float:
        return self.end - self.start


AFTER_WHISTLE_SECONDS = 1.0


def segments(scenes: list[Scene], before: float, after: float, video_seconds: float | None = None,
             after_whistle: float = AFTER_WHISTLE_SECONDS) -> list[Segment]:
    """場面ごとに [得点 − before, 得点 + after] を取り、重なる区間はつなげる。

    審判の得点の笛の秒が分かる場面は、終わりを「笛 + after_whistle」までは延ばす。得点の秒は試合ごとに決めた
    補正で笛から引いた値なので、1 本ずつは前後にずれる。得点は必ず笛より前に起きるので、笛まで流せば
    得点の秒が早すぎても、ボールが入った直後で切れない。
    """
    raw = []
    for s in sorted(scenes, key=lambda s: s.video_seconds):
        start = max(0.0, s.video_seconds - before)
        end = s.video_seconds + after
        if s.whistle_seconds is not None:
            end = max(end, s.whistle_seconds + after_whistle)
        if video_seconds is not None:
            end = min(end, video_seconds)
        if end > start:
            raw.append(Segment(start, end))
    merged: list[Segment] = []
    for seg in raw:
        if merged and seg.start <= merged[-1].end:
            merged[-1] = Segment(merged[-1].start, max(merged[-1].end, seg.end))
        else:
            merged.append(seg)
    return merged


def total_seconds(segs: list[Segment]) -> float:
    return sum(s.seconds for s in segs)


def ffmpeg_exe() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@dataclass(frozen=True)
class Probe:
    seconds: float | None
    has_audio: bool
    size: tuple[int, int] | None = None  # 映像の幅・高さ


_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
# 例 `Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(…), 1920x1080 [SAR 1:1 DAR 16:9], …`
_SIZE = re.compile(r"Stream #\S+.*: Video:.*?[\s,](\d{2,5})x(\d{2,5})[\s,]")


def probe(video: Path, exe: str | None = None) -> Probe:
    """動画の長さ・音声の有無・映像の大きさを ffmpeg の表示から読む（ffprobe は imageio-ffmpeg に入っていない）。"""
    res = subprocess.run([exe or ffmpeg_exe(), "-hide_banner", "-i", str(video)], capture_output=True, text=True)
    err = res.stderr
    if "No such file" in err or "Invalid data" in err:
        raise SystemExit(f"動画を開けません: {video}")
    m = _DURATION.search(err)
    seconds = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    s = _SIZE.search(err)
    return Probe(seconds=seconds, has_audio=bool(re.search(r"Stream #\S+.*: Audio:", err)),
                 size=(int(s.group(1)), int(s.group(2))) if s else None)


def command(video: Path, segs: list[Segment], out: Path, audio: bool, exe: str) -> list[str]:
    """区間ごとに入力を開き（-ss で頭出し）、concat フィルタで 1 本にして H.264 / AAC で書き出す。"""
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y"]
    for seg in segs:
        cmd += ["-ss", f"{seg.start:.3f}", "-t", f"{seg.seconds:.3f}", "-i", str(video)]
    streams = "".join(f"[{i}:v:0]" + (f"[{i}:a:0]" if audio else "") for i in range(len(segs)))
    outs = "[v]" + ("[a]" if audio else "")
    flt = f"{streams}concat=n={len(segs)}:v=1:a={1 if audio else 0}{outs}"
    cmd += ["-filter_complex", flt, "-map", "[v]"]
    if audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    return cmd


def render(video: Path, segs: list[Segment], out: Path, mute: bool = False) -> None:
    exe = ffmpeg_exe()
    info = probe(video, exe)
    audio = info.has_audio and not mute
    out.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(command(video, segs, out, audio, exe), capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"ffmpeg が失敗しました:\n{res.stderr.strip()}")
