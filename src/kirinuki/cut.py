"""場面の前後を切り出し、1 本の動画につなぐ（ffmpeg）。つなぎ目は前の場面が薄くなりながら次の場面に重なる（クロスフェード）。"""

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
# つなぎ目で前後の場面を重ねる秒。パッと切り替わると、複数の場面をつないだ切り抜きで見ている人が置いていかれる。
# 既定では区間の終わりが得点の 1 秒後（笛の秒が分かれば笛の 1 秒後）より前にならないので、0.5 秒ならゴールの瞬間には重ならない（handball-project#895）
FADE_SECONDS = 0.5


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


def fades(segs: list[Segment], fade: float = FADE_SECONDS) -> list[float]:
    """つなぎ目ごとに前後の場面を重ねる秒。短い区間が前後の重なりで消えないよう、区間の半分より長くは重ねない。"""
    return [max(0.0, min(fade, a.seconds / 2, b.seconds / 2)) for a, b in zip(segs, segs[1:])]


def total_seconds(segs: list[Segment], fade: float = FADE_SECONDS) -> float:
    """書き出す 1 本の長さ。つなぎ目で重ねた分だけ、区間の合計より短い。"""
    return sum(s.seconds for s in segs) - sum(fades(segs, fade))


def seconds_by_video(plan: list[tuple[str, Segment]], fade: float = FADE_SECONDS) -> dict[str, float]:
    """試合をまたいでつないだ 1 本のうち、配信（動画 ID）ごとの長さ。同じ試合から書き出した合計に足す分。

    同じ配信の区間どうしのつなぎ目は、1 試合だけの切り抜きと同じく重ねた分を引く。別の配信とのつなぎ目で重ねた秒は、
    どちらの試合の映像も映っているので、両方の試合に数える（多めに数える側に倒す・handball-project#897）。
    """
    out: dict[str, float] = {}
    for vid, seg in plan:
        out[vid] = out.get(vid, 0.0) + seg.seconds
    for (a, _), (b, _), d in zip(plan, plan[1:], fades([seg for _, seg in plan], fade)):
        if a == b:
            out[a] -= d
    return out


def ffmpeg_exe() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


@dataclass(frozen=True)
class Probe:
    seconds: float | None
    has_audio: bool
    size: tuple[int, int] | None = None  # 映像の幅・高さ
    fps: float | None = None  # 映像の 1 秒あたりのコマ数


_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
# 例 `Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(…), 1920x1080 [SAR 1:1 DAR 16:9], …`
_SIZE = re.compile(r"Stream #\S+.*: Video:.*?[\s,](\d{2,5})x(\d{2,5})[\s,]")
_FPS = re.compile(r"Stream #\S+.*: Video:.*?, (\d+(?:\.\d+)?) fps")


def probe(video: Path, exe: str | None = None) -> Probe:
    """動画の長さ・音声の有無・映像の大きさを ffmpeg の表示から読む（ffprobe は imageio-ffmpeg に入っていない）。"""
    res = subprocess.run([exe or ffmpeg_exe(), "-hide_banner", "-i", str(video)], capture_output=True, text=True)
    err = res.stderr
    if "No such file" in err or "Invalid data" in err:
        raise SystemExit(f"動画を開けません: {video}")
    m = _DURATION.search(err)
    seconds = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    s = _SIZE.search(err)
    f = _FPS.search(err)
    return Probe(seconds=seconds, has_audio=bool(re.search(r"Stream #\S+.*: Audio:", err)),
                 size=(int(s.group(1)), int(s.group(2))) if s else None, fps=float(f.group(1)) if f else None)


def command(inputs: list[tuple[Path, Segment]], out: Path, audio: bool, exe: str, fade: float = FADE_SECONDS,
            size: tuple[int, int] | None = None, fps: float | None = None) -> list[str]:
    """区間ごとに入力を開き（-ss で頭出し）、1 本にして H.264 / AAC で書き出す。

    区間ごとに別の動画を渡せる（試合をまたいでつなぐとき）。そのときは `size` と `fps` で大きさとコマの速さをそろえる
    （xfade はそろっていない映像を重ねられない）。つなぎ目は映像を xfade・音を acrossfade で `fade` 秒重ねる。
    `fade` が 0 か区間が 1 つなら、concat でそのままつなぐ。
    """
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y"]
    for video, seg in inputs:
        cmd += ["-ss", f"{seg.start:.3f}", "-t", f"{seg.seconds:.3f}", "-i", str(video)]
    n = len(inputs)
    fit = []
    if size:
        w, h = size
        fit += [f"scale={w}:{h}:force_original_aspect_ratio=decrease", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    if fps:
        fit.append(f"fps={fps:g}")
    flt = "".join(f"[{i}:v:0]{','.join(fit)}[f{i}];" for i in range(n)) if fit else ""
    vin = [f"[f{i}]" if fit else f"[{i}:v:0]" for i in range(n)]
    segs = [seg for _, seg in inputs]
    overlaps = fades(segs, fade)
    if n == 1 or not any(overlaps):
        streams = "".join(vin[i] + (f"[{i}:a:0]" if audio else "") for i in range(n))
        flt += f"{streams}concat=n={n}:v=1:a={1 if audio else 0}[v]" + ("[a]" if audio else "")
    else:
        # xfade の offset は、それまでにつないだ映像の頭から数える。重ねた分だけ次のつなぎ目が前に寄る
        length, v, a, parts = segs[0].seconds, vin[0], "[0:a:0]", []
        for k in range(1, n):
            d, last = overlaps[k - 1], k == n - 1
            vo, ao = ("[v]", "[a]") if last else (f"[x{k}]", f"[y{k}]")
            parts.append(f"{v}{vin[k]}xfade=transition=fade:duration={d:.3f}:offset={length - d:.3f}{vo}")
            if audio:
                parts.append(f"{a}[{k}:a:0]acrossfade=d={d:.3f}{ao}")
            length += segs[k].seconds - d
            v, a = vo, ao
        flt += ";".join(parts)
    cmd += ["-filter_complex", flt, "-map", "[v]"]
    if audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    return cmd


def render(inputs: list[tuple[Path, Segment]], out: Path, mute: bool = False, fade: float = FADE_SECONDS,
           exe: str | None = None) -> None:
    """区間ごとの動画を 1 本にして書き出す。別の動画をつなぐときは、最初の動画の大きさとコマの速さにそろえる。
    音声の無い動画が 1 本でも混じると、切り抜き全体を無音にする。"""
    exe = exe or ffmpeg_exe()
    videos = list(dict.fromkeys(video for video, _ in inputs))
    infos = [probe(video, exe) for video in videos]
    audio = all(info.has_audio for info in infos) and not mute
    size = fps = None
    if len(videos) > 1:
        size, fps = infos[0].size, infos[0].fps
    out.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(command(inputs, out, audio, exe, fade, size=size, fps=fps), capture_output=True, text=True)
    if res.returncode != 0:
        raise SystemExit(f"ffmpeg が失敗しました:\n{res.stderr.strip()}")
