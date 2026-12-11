"""場面の前後を切り出し、1 本の動画につなぐ（ffmpeg）。つなぎ目は前の場面が薄くなりながら次の場面に重なる（クロスフェード）。
場面ごとの一言を、その場面の間だけ画面に載せる。"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass, replace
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


def span(scene: Scene, before: float, after: float, video_seconds: float | None = None,
         after_whistle: float = AFTER_WHISTLE_SECONDS) -> Segment:
    """1 つの場面の区間（ほかの場面とつなげる前）。"""
    end = scene.video_seconds + after
    if scene.whistle_seconds is not None:
        end = max(end, scene.whistle_seconds + after_whistle)
    if video_seconds is not None:
        end = min(end, video_seconds)
    return Segment(max(0.0, scene.video_seconds - before), end)


def segments(scenes: list[Scene], before: float, after: float, video_seconds: float | None = None,
             after_whistle: float = AFTER_WHISTLE_SECONDS) -> list[Segment]:
    """場面ごとに [得点 − before, 得点 + after] を取り、重なる区間はつなげる。

    審判の得点の笛の秒が分かる場面は、終わりを「笛 + after_whistle」までは延ばす。得点の秒は試合ごとに決めた
    補正で笛から引いた値なので、1 本ずつは前後にずれる。得点は必ず笛より前に起きるので、笛まで流せば
    得点の秒が早すぎても、ボールが入った直後で切れない。
    """
    raw = []
    for s in sorted(scenes, key=lambda s: s.video_seconds):
        seg = span(s, before, after, video_seconds, after_whistle)
        if seg.end > seg.start:
            raw.append(seg)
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


# ---- 場面ごとの一言（一覧の comment の列・handball-project#903） ----------------------------------------------

# 同梱のフォント（Noto Sans JP Bold・SIL OFL 1.1。ライセンス文は同じ場所の OFL.txt）。同梱の ffmpeg は日本語のフォントを
# 名前で探せないので、ファイルを直に渡す。OS のフォントに頼らないので、どこで書き出しても同じ見た目と字の幅になる
FONT = Path(__file__).parent / "fonts" / "NotoSansJP-Bold.otf"
# 1 行に収める長さ（全角 1 字を 1、半角を 0.5 と数える）。字の大きさは画面の高さの約 1/19 で、16:9 なら 20 字の帯が幅の 2/3
COMMENT_MAX_WIDTH = 20.0
# 選手の札が右下に出ている場面で、一言の 1 行に収まる字数（札の左端の手前まで）
COMMENT_MAX_WIDTH_WITH_CARD = 16.0
COMMENT_MAX_LINES = 2
# 読み切れる速さの目安（字幕の慣行の「1 秒 4 文字」）。出す間がこれより短い一言は注意を出す
COMMENT_CHARS_PER_SECOND = 4.0
# 出す間がこれより短い一言は読めないので、書き出す前に止める
COMMENT_MIN_SECONDS = 1.0
# 一言が薄く出て、薄く消えるのにかける秒（パッと出てパッと消えると、字幕の出入りが目に付く）
COMMENT_FADE_SECONDS = 0.2
# 帯の左端の線の色
COMMENT_ACCENT = "0xFFD400"


@dataclass(frozen=True)
class Comment:
    """画面に載せる一言。`start`・`end` は書き出す 1 本の頭からの秒。"""

    text: str
    start: float
    end: float
    no: int  # 一覧の番号（どの行の一言かを伝えるのに使う）
    width: float = COMMENT_MAX_WIDTH  # 1 行に収まる字数（全角で数える）。超える一言は 2 行に折る

    @property
    def seconds(self) -> float:
        return self.end - self.start


def text_width(text: str) -> float:
    """全角 1 字を 1、半角を 0.5 と数えた長さ。"""
    return sum(1.0 if unicodedata.east_asian_width(ch) in "FWA" else 0.5 for ch in text)


def wrap(text: str, width: float) -> list[str] | None:
    """一言を、1 行 `width` 字までの行に分ける（2 行まで）。収まらなければ None。

    1 行に収まればそのまま。収まらなければ 2 行に折る。折る所は、読点・句点・空白の後を優先し、
    その中で 2 行の長さがいちばん近い所（無ければ、長さがいちばん近い所）。
    """
    if text_width(text) <= width:
        return [text]
    best = None
    for i in range(1, len(text)):
        a, b = text[:i].rstrip(), text[i:].lstrip()
        if not a or not b or text_width(a) > width or text_width(b) > width:
            continue
        key = (text[i - 1] not in "、。,.!?！？ 　", abs(text_width(a) - text_width(b)))
        if best is None or key < best[0]:
            best = (key, [a, b])
    return best[1] if best else None


def scene_windows(plan: list[tuple[str | None, Segment]], scenes: list[Scene], before: float, after: float,
                  fade: float = FADE_SECONDS, after_whistle: float = AFTER_WHISTLE_SECONDS) -> list[tuple[Scene, float, float]]:
    """場面ごとに、画面に何か（一言・選手の札）を載せる間を、書き出す 1 本の頭からの秒で決める。`plan` は書き出す順の（動画 ID, 区間）。

    間は、その場面の区間の頭から終わり（得点の後）まで。つなぎ目で前後の場面が重なっている間は入れない
    （2 つの場面が映っていて、どちらのものか分からない）。区間がつながった場面どうしでは、前の場面の間が終わってから次が始まる。
    `scenes` には載せるものがある場面だけを渡す。
    """
    overlaps = fades([seg for _, seg in plan], fade)
    out: list[tuple[Scene, float, float]] = []
    offset = 0.0  # この区間の頭が、書き出す 1 本の何秒目か
    for k, (vid, seg) in enumerate(plan):
        lo = seg.start + (overlaps[k - 1] if k else 0.0)
        hi = seg.end - (overlaps[k] if k < len(overlaps) else 0.0)
        free = lo  # 前の場面の間が終わる秒
        for s in sorted(scenes, key=lambda s: s.video_seconds):
            own = span(s, before, after, seg.end, after_whistle)
            if s.video_id != vid or not seg.start <= own.start < seg.end:
                continue
            start, end = max(own.start, free), min(own.end, hi)
            out.append((s, offset + start - seg.start, offset + end - seg.start))
            free = max(free, end)
        offset += seg.seconds - (overlaps[k] if k < len(overlaps) else 0.0)
    return out


def place_comments(plan: list[tuple[str | None, Segment]], scenes: list[Scene], before: float, after: float,
                   fade: float = FADE_SECONDS, after_whistle: float = AFTER_WHISTLE_SECONDS,
                   narrow: set[int] | None = None) -> list[Comment]:
    """一言を出す間（`scene_windows`）。`narrow` は、選手の札が右下に出る場面の番号（その一言は 1 行を短くして札を避ける）。"""
    said = [s for s in scenes if s.comment]
    return [Comment(s.comment, start, end, s.no,
                    COMMENT_MAX_WIDTH_WITH_CARD if narrow and s.no in narrow else COMMENT_MAX_WIDTH)
            for s, start, end in scene_windows(plan, said, before, after, fade, after_whistle)]


def comment_problem(c: Comment) -> str | None:
    """この一言を載せられない理由。載せられるなら None。"""
    if "\n" in c.text or "\r" in c.text:
        return "改行が入っています。改行を入れずに書いてください（長い一言は 2 行に折って載せます）"
    if wrap(c.text, c.width) is None:
        card = "選手の札が出る場面では、" if c.width < COMMENT_MAX_WIDTH else ""
        return (f"長すぎます（全角で {text_width(c.text):g} 字。{card}1 行 {c.width:g} 字・{COMMENT_MAX_LINES} 行までで、"
                "切れ目によってはそれより短くても収まりません）")
    if c.seconds < COMMENT_MIN_SECONDS:
        return (f"出す間が {max(0.0, c.seconds):.1f} 秒しかありません（前後の場面と近すぎます）。"
                "一言を外すか、前の場面の一言とまとめてください")
    return None


def comment_is_rushed(c: Comment) -> bool:
    """出す間が、読み切れる速さの目安より短いか。"""
    return c.seconds < text_width(c.text) / COMMENT_CHARS_PER_SECOND


def comment_filters(comments: list[Comment], height: int, font_name: str) -> str:
    """一言を画面の左下に、半透明の黒い帯と白い字で出す filter。帯の左端に色の線を付け、薄く出て薄く消える。

    一言は `comment<番号>.txt` から、色の線は空白だけの `accent<行数>.txt` から読む（線も drawtext の帯で描く。字と同じ
    フォントの高さになるので、フォントを替えても帯と線の高さがそろう）。2 行の一言は、帯の下端を 1 行のときとそろえて
    上へ伸ばす（`text_h-line_h` が 2 行目のぶんの高さ）。場面の紹介の札として隅に置く（中央の下は
    手前の選手に重なる）。スコア表示が下にある配信（styles の bottom-bar）では、長い一言がスコア表示に重なる。
    """
    def px(n: float) -> int:  # 1080p での大きさを、書き出す映像の高さに合わせる
        return max(1, round(height * n / 1080))

    size, pad_v, pad_h, line, left, y = max(8, px(58)), px(22), px(44), max(2, px(10)), px(40), px(950)
    common = (f"fontfile={font_name}:expansion=none:fontsize={size}:fontcolor=white:box=1"
              f":y='{y}-(text_h-line_h)':y_align=font")
    out = []
    for i, c in enumerate(comments):
        f = min(COMMENT_FADE_SECONDS, c.seconds / 2)
        show = (f":alpha='if(lt(t,{c.start + f:.3f}),(t-{c.start:.3f})/{f:.3f},"
                f"if(gt(t,{c.end - f:.3f}),({c.end:.3f}-t)/{f:.3f},1))'" if f > 0 else "")
        show += f":enable='between(t,{c.start:.3f},{c.end:.3f})'"
        out.append(f"drawtext={common}:textfile=comment{i}.txt:boxcolor=black@0.8:boxborderw={pad_v}|{pad_h}"
                   f":x={left + line + pad_h}{show}")
        lines = len(wrap(c.text, c.width) or [c.text])
        out.append(f"drawtext={common}:textfile=accent{lines}.txt:boxcolor={COMMENT_ACCENT}:boxborderw={pad_v}|0:boxw={line}"
                   f":x={left}{show}")
    return ",".join(out)


# ---- 選手の札（配信の画面から抜いた画像を、その選手の場面に重ねる・handball-project#903） --------------------------

# 札の大きさ。配信に出ている大きさの何倍で重ねるか（配信と同じ大きさ。札が出る場面の一言は、札を避けて短い行に折る）
CARD_SCALE = 1.0
# 同じ札の間がこれ以下しか空いていなければ、出しっぱなしにする（選手の得点集で、つなぎ目ごとに札が消えて出直すとちらつく）
CARD_BRIDGE_SECONDS = 0.6


@dataclass(frozen=True)
class CardOverlay:
    """重ねる札。`start`・`end` は書き出す 1 本の頭からの秒。`image` は札と頭が入る枠の画像（BGRA の PNG）。

    `width` は、高さ 1080 の画面に配信が出しているときの枠の幅(px)。`right`・`bottom` は、枠の中の帯の右端・下端の位置
    （幅・高さに対する割合）。帯の右下の角を、画面の右下（一言の帯と同じ余白）に合わせて置く。
    """

    image: Path
    start: float
    end: float
    width: float
    right: float
    bottom: float

    @property
    def seconds(self) -> float:
        return self.end - self.start


def place_cards(windows: list[tuple[Path, float, float]]) -> list[tuple[Path, float, float]]:
    """札を出す間をまとめる。同じ札の間が続くとき（つなぎ目をはさんで同じ選手の場面が続く）は、1 つの間にする。"""
    out: list[tuple[Path, float, float]] = []
    for image, start, end in sorted(windows, key=lambda w: w[1]):
        if end - start <= 0:
            continue
        if out and out[-1][0] == image and start - out[-1][2] <= CARD_BRIDGE_SECONDS:
            out[-1] = (image, out[-1][1], max(out[-1][2], end))
        else:
            out.append((image, start, end))
    return out


def card_filters(cards: list[CardOverlay], size: tuple[int, int], first_input: int, source: str, out: str) -> str:
    """札を重ねる filter。`first_input` 番目からの入力が札の画像（1 枚ずつ）。`source` の映像に重ねて `out` に出す。"""
    w, h = size
    k = h / 1080
    margin, floor = 40 * k, 1056 * k   # 一言の帯と同じ、右の余白と下端
    parts, cur = [], source
    for i, c in enumerate(cards):
        cw = max(2, round(c.width * CARD_SCALE * k / 2) * 2)
        f = min(COMMENT_FADE_SECONDS, c.seconds / 2)
        show = (f",fade=in:st={c.start:.3f}:d={f:.3f}:alpha=1,fade=out:st={c.end - f:.3f}:d={f:.3f}:alpha=1"
                if f > 0 else "")
        nxt = out if i == len(cards) - 1 else f"[k{i}]"
        parts.append(f"[{first_input + i}:v]format=rgba,scale={cw}:-1{show}[c{i}]")
        parts.append(f"{cur}[c{i}]overlay=x={w - margin:.0f}-w*{c.right:.4f}:y={floor:.0f}-h*{c.bottom:.4f}"
                     f":shortest=1:enable='between(t,{c.start:.3f},{c.end:.3f})'{nxt}")
        cur = nxt
    return ";".join(parts)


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
            size: tuple[int, int] | None = None, fps: float | None = None, text: str | None = None,
            cards: list[CardOverlay] | None = None, frame: tuple[int, int] | None = None) -> list[str]:
    """区間ごとに入力を開き（-ss で頭出し）、1 本にして H.264 / AAC で書き出す。

    区間ごとに別の動画を渡せる（試合をまたいでつなぐとき）。そのときは `size` と `fps` で大きさとコマの速さをそろえる
    （xfade はそろっていない映像を重ねられない）。つなぎ目は映像を xfade・音を acrossfade で `fade` 秒重ねる。
    `fade` が 0 か区間が 1 つなら、concat でそのままつなぐ。`text` は、つないだ後の映像にかける filter（場面ごとの一言）。
    `cards` は重ねる選手の札（`frame` は書き出す映像の幅・高さ）。札は、つないだ後・一言の前に重ねる。
    """
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y"]
    for video, seg in inputs:
        cmd += ["-ss", f"{seg.start:.3f}", "-t", f"{seg.seconds:.3f}", "-i", str(video)]
    n = len(inputs)
    for c in cards or []:
        cmd += ["-loop", "1", "-i", str(c.image)]   # 止まった画像を流し続ける。長さは overlay の shortest で映像に合わせる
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
    joined = "[j]" if text or cards else "[v]"  # 札と一言は、つないだ後の映像に載せる（秒を書き出す 1 本の頭から数えられる）
    if n == 1 or not any(overlaps):
        streams = "".join(vin[i] + (f"[{i}:a:0]" if audio else "") for i in range(n))
        flt += f"{streams}concat=n={n}:v=1:a={1 if audio else 0}{joined}" + ("[a]" if audio else "")
    else:
        # xfade の offset は、それまでにつないだ映像の頭から数える。重ねた分だけ次のつなぎ目が前に寄る
        length, v, a, parts = segs[0].seconds, vin[0], "[0:a:0]", []
        for k in range(1, n):
            d, last = overlaps[k - 1], k == n - 1
            vo, ao = (joined, "[a]") if last else (f"[x{k}]", f"[y{k}]")
            parts.append(f"{v}{vin[k]}xfade=transition=fade:duration={d:.3f}:offset={length - d:.3f}{vo}")
            if audio:
                parts.append(f"{a}[{k}:a:0]acrossfade=d={d:.3f}{ao}")
            length += segs[k].seconds - d
            v, a = vo, ao
        flt += ";".join(parts)
    if cards:
        flt += ";" + card_filters(cards, frame, n, "[j]", "[c]" if text else "[v]")
    if text:
        flt += f";{'[c]' if cards else '[j]'}{text}[v]"
    cmd += ["-filter_complex", flt, "-map", "[v]"]
    if audio:
        cmd += ["-map", "[a]", "-c:a", "aac", "-b:a", "160k"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    return cmd


def render(inputs: list[tuple[Path, Segment]], out: Path, mute: bool = False, fade: float = FADE_SECONDS,
           exe: str | None = None, comments: list[Comment] | None = None, font: Path | None = None,
           cards: list[CardOverlay] | None = None) -> None:
    """区間ごとの動画を 1 本にして書き出す。別の動画をつなぐときは、最初の動画の大きさとコマの速さにそろえる。
    音声の無い動画が 1 本でも混じると、切り抜き全体を無音にする。`comments` は画面に載せる場面ごとの一言、
    `cards` は重ねる選手の札。"""
    exe = exe or ffmpeg_exe()
    videos = list(dict.fromkeys(video for video, _ in inputs))
    infos = [probe(video, exe) for video in videos]
    audio = all(info.has_audio for info in infos) and not mute
    size = fps = None
    if len(videos) > 1:
        size, fps = infos[0].size, infos[0].fps
    out.parent.mkdir(parents=True, exist_ok=True)
    frame = infos[0].size or (1920, 1080)
    cards = [replace(c, image=c.image.resolve()) for c in cards or []]
    if not comments:
        _run(command(inputs, out, audio, exe, fade, size=size, fps=fps, cards=cards, frame=frame))
        return
    # フォントと一言はファイルで渡し、その置き場で ffmpeg を動かす。filter の中にパスも一言も書かずに済み、
    # 空白・: ・' ・\\（Windows のパス）の入った値を filter の書き方に合わせて直さなくてよい
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = font or FONT
        font_name = "font" + source.suffix.lower()
        try:
            shutil.copyfile(source, work / font_name)
        except OSError:
            raise SystemExit(f"フォントのファイルを開けません: {source}") from None
        for i, c in enumerate(comments):
            (work / f"comment{i}.txt").write_text("\n".join(wrap(c.text, c.width) or [c.text]), encoding="utf-8")
        for n in range(1, COMMENT_MAX_LINES + 1):
            (work / f"accent{n}.txt").write_text("\n".join([" "] * n), encoding="utf-8")
        text = comment_filters(comments, frame[1], font_name)
        resolved = [(video.resolve(), seg) for video, seg in inputs]
        _run(command(resolved, out.resolve(), audio, exe, fade, size=size, fps=fps, text=text, cards=cards, frame=frame),
             cwd=work)


def _run(cmd: list[str], cwd: Path | None = None) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if res.returncode != 0:
        raise SystemExit(f"ffmpeg が失敗しました:\n{res.stderr.strip()}")
