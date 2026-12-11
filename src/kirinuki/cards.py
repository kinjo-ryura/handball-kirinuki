"""配信の画面に出る選手の札（背番号・名前・顔写真）を抜き出す（handball-project#903）。

配信は、得点の後などに選手の札を画面の隅に数秒出す。その札を抜き出して、その選手の得点の場面に重ねると、
誰の得点かが場面の頭で分かる。札は得点者のものとは限らない（キーパー・監督・直前に関わった別の選手の札も出る）ので、
「得点の後に出た札」を得点者の札とは決めない。次の順で、どの選手の札かを決めてから使う。

1. `scan`: 動画を頭から流し、札が出ているコマごとに、背番号・字の形（名前）・ロゴの形を読む
2. `players`: 字の形が同じコマをまとめる（1 まとまり = 1 人の札）
3. `assign_teams`: ロゴの形でチームを決める。背番号が片方のチームにしか無い札のロゴを手本にする
   （同じ背番号が両チームに居るので、背番号だけでは選手が決まらない）
4. `build`: その選手の札が出ているコマを集め、時間で動かない画素を札として抜く。札の後ろの映像は出番ごとに違うので、
   出番を多く集めるほど頭の輪郭が正しく出る。後ろが動かずに輪郭が決まらなかった札は使わない（`None` を返す）

誤った札を出すより、札を出さないほうを選ぶ（別の選手の札は、ガイドラインが禁じる「事実と異なる」表示になる）。
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")

import numpy as np  # noqa: E402

from .cut import ffmpeg_exe  # noqa: E402

SCAN_INTERVAL = 0.5      # 札を探して読む間隔(秒)。札は短くても 2 秒ほど出る
SAME_TEXT = 0.06         # 字の形がこの割合より違えば、別の人の札
APPEARANCE_GAP = 1.5     # 札の読みがこれより空いたら、別の出番
MAX_FRAMES = 60          # 1 枚の札を作るのに集めるコマの上限
PER_APPEARANCE = 8       # 1 回の出番から使うコマの上限（出番をまたいで集めるほうが効く）
MIN_FRAMES = 8           # これより少ないコマでは輪郭を決めない
DIGIT_MATCH = 0.86       # 数字の手本と合ったとみなす一致の割合
DIGIT_MARGIN = 0.04      # 2 番目に近い手本との差がこれより小さければ読まない
TEXT_SIG = (96, 24)      # 字の形の署名の大きさ（幅, 高さ）
LOGO_SIG = (16, 20)
DIGIT_SIZE = (16, 24)


@dataclass(frozen=True)
class CardStyle:
    """札の様式。位置は高さ `reference_height` の画面での px。`box` は画面の中の、札と頭が入る枠 `[x, y, 幅, 高さ]`。
    ほかは `box` の左上からの位置。様式の JSON（`styles/`）の `card` に書く。

    札は、白い帯（背番号・名前・チーム・ロゴ）と、その下の黒い帯（出身校）と、右の顔写真でできている。顔写真は帯の中では
    白い地の四角で、頭だけが帯の上にはみ出す。黒い帯は半透明で後ろの映像が少し透ける。
    """

    id: str
    reference_height: int
    box: tuple[int, int, int, int]
    bar: tuple[int, int, int, int]      # 白い帯と黒い帯を合わせた四角（ここは形が決まっている）
    mid: int                            # 白い帯と黒い帯の境の y
    number: tuple[int, int, int, int]   # 背番号
    text: tuple[int, int, int, int]     # 名前とチーム名（誰の札かを見分ける）
    logo: tuple[int, int, int, int]
    photo: tuple[int, int]              # 頭がはみ出す x の範囲
    sub_text_right: int                 # 黒い帯のうち、字のある範囲の右端（ここまでは「いちばん暗かった色」を使う）
    digits: tuple[tuple[int, float, np.ndarray], ...]  # 数字の手本（数字, 幅/高さ, 2 値の形）

    def scaled(self, frame_height: int) -> "CardStyle":
        k = frame_height / self.reference_height
        if k == 1:
            return self

        def s(r):
            return tuple(int(round(v * k)) for v in r)

        return CardStyle(self.id, frame_height, s(self.box), s(self.bar), int(round(self.mid * k)), s(self.number),
                         s(self.text), s(self.logo), s(self.photo), int(round(self.sub_text_right * k)), self.digits)


def card_styles() -> list[CardStyle]:
    out = []
    for p in sorted(resources.files("kirinuki.styles").iterdir(), key=lambda p: p.name):
        if not p.name.endswith(".json"):
            continue
        d = json.loads(p.read_text(encoding="utf-8")).get("card")
        if not d:
            continue
        digits = tuple((int(t["digit"]), float(t["aspect"]),
                        np.array([[ch == "#" for ch in row] for row in t["rows"]], dtype=bool))
                       for t in d.get("digits", []))
        out.append(CardStyle(
            id=p.name.removesuffix(".json"), reference_height=int(d["referenceHeight"]), box=tuple(d["box"]),
            bar=tuple(d["bar"]), mid=int(d["mid"]), number=tuple(d["number"]), text=tuple(d["text"]),
            logo=tuple(d["logo"]), photo=tuple(d["photo"]), sub_text_right=int(d["subTextRight"]), digits=digits))
    return out


def _cut(img, rect):
    x, y, w, h = rect
    return img[y:y + h, x:x + w]


def is_card(crop, cs: CardStyle) -> bool:
    """`box` で切り出した画像に札が出ているか。白い帯の上の縁が白く、黒い帯の下の縁が暗い。"""
    x, y, w, h = cs.bar
    k = cs.reference_height / 1080
    a, b = max(1, round(2 * k)), max(2, round(8 * k))
    x0, x1 = x + round(10 * k), x + round(520 * k)
    top = crop[y + a:y + b, x0:x1].astype(np.float32)
    bottom = crop[y + h - b:y + h - a, x0:x1].astype(np.float32)
    return bool(top.mean() > 225 and top.std() < 20 and bottom.mean() < 60)


def _ink(img):
    """字のある画素。白い帯は後ろが少し透けて明るさが揺れるので、暗い字と青い字だけを見る。"""
    b, r = img[..., 0].astype(np.int16), img[..., 2].astype(np.int16)
    return (img.max(axis=2) < 120) | ((b > 140) & (r < 110))


def _blue(img):
    b, r = img[..., 0].astype(np.int16), img[..., 2].astype(np.int16)
    return (b > 140) & (r < 110)


def _signature(mask, size: tuple[int, int]) -> np.ndarray:
    import cv2

    small = cv2.resize(mask.astype(np.uint8) * 255, size, interpolation=cv2.INTER_AREA)
    return small > 96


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


def digit_shapes(crop, cs: CardStyle) -> list[tuple[float, np.ndarray]]:
    """背番号の枠から、桁ごとの (幅/高さ, 正規化した 2 値の形) を左から返す。桁に割れなければ空。"""
    import cv2

    mask = _blue(_cut(crop, cs.number))
    h = mask.shape[0]
    out = []
    for a, b in _runs(mask.any(axis=0)):
        rows = np.where(mask[:, a:b].any(axis=1))[0]
        if len(rows) == 0 or rows.max() - rows.min() + 1 < h * 0.5:
            if b - a >= 3:
                return []   # 数字でないものが入っている（「総監督」などの字）
            continue
        glyph = mask[rows.min():rows.max() + 1, a:b]
        norm = cv2.resize(glyph.astype(np.uint8) * 255, DIGIT_SIZE, interpolation=cv2.INTER_AREA) > 127
        out.append((glyph.shape[1] / glyph.shape[0], norm))
    return out if 1 <= len(out) <= 2 else []


def read_number(crop, cs: CardStyle) -> int | None:
    """札の背番号を読む。手本とはっきり合わない桁があれば読まない（誤って読むより、読まずに捨てる）。"""
    vals = []
    for aspect, shape in digit_shapes(crop, cs):
        scored = sorted(((float((shape == t).mean()), d) for d, ta, t in cs.digits if abs(aspect - ta) <= 0.35 * ta),
                        reverse=True)
        if not scored or scored[0][0] < DIGIT_MATCH:
            return None
        other = next((s for s, d in scored[1:] if d != scored[0][1]), 0.0)
        if scored[0][0] - other < DIGIT_MARGIN:
            return None
        vals.append(scored[0][1])
    if not vals:
        return None
    return vals[0] * 10 + vals[1] if len(vals) == 2 else vals[0]


@dataclass(frozen=True)
class Sighting:
    """札が出ている 1 コマの読み。"""

    t: float
    number: int | None
    text: np.ndarray   # 名前とチーム名の字の形（2 値）
    logo: np.ndarray


def sight(crop, t: float, cs: CardStyle) -> Sighting | None:
    if not is_card(crop, cs):
        return None
    return Sighting(t, read_number(crop, cs), _signature(_ink(_cut(crop, cs.text)), TEXT_SIG),
                    _signature(_cut(crop, cs.logo).max(axis=2) < 120, LOGO_SIG))


def _video_height(video: Path) -> int:
    import cv2

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"動画を開けません: {video}")
    try:
        return int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    finally:
        cap.release()


def scan(video: Path, style: CardStyle, interval: float = SCAN_INTERVAL,
         progress: Callable[[float], None] | None = None) -> list[Sighting]:
    """動画を頭から流して `interval` 秒おきに札を探し、出ているコマの読みを返す（1080p の 2 時間で 5 分ほど）。"""
    cs = style.scaled(_video_height(video))
    x, y, w, h = cs.box
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", str(video), "-an", "-sn",
           "-vf", f"fps={1 / interval}:round=up,crop={w}:{h}:{x}:{y},format=bgr24",
           "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    size = w * h * 3
    out = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        n = 0
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            s = sight(np.frombuffer(buf, np.uint8).reshape(h, w, 3), n * interval, cs)
            if s is not None:
                out.append(s)
            n += 1
            if progress and n % 600 == 0:
                progress(n * interval)
    if proc.returncode != 0:
        raise SystemExit(f"ffmpeg で動画を読めませんでした（終了コード {proc.returncode}）: {video}")
    return out


# ---- 読みを残す・読み直す ------------------------------------------------------------------------

def _pack(bits: np.ndarray) -> str:
    return np.packbits(bits.ravel()).tobytes().hex()


def _unpack(text: str, size: tuple[int, int]) -> np.ndarray:
    w, h = size
    return np.unpackbits(np.frombuffer(bytes.fromhex(text), np.uint8))[:w * h].reshape(h, w).astype(bool)


def save_sightings(path: Path, style_id: str, sightings: list[Sighting]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"style": style_id, "interval": SCAN_INTERVAL, "sightings": [
        [s.t, s.number, _pack(s.text), _pack(s.logo)] for s in sightings]}), encoding="utf-8")


def load_sightings(path: Path, style_id: str) -> list[Sighting] | None:
    """残してある読み。無い・別の様式・別の間隔で読んだものなら None（読み直す）。"""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("style") != style_id or d.get("interval") != SCAN_INTERVAL:
        return None
    return [Sighting(float(t), n, _unpack(text, TEXT_SIG), _unpack(logo, LOGO_SIG)) for t, n, text, logo in d["sightings"]]


# ---- 誰の札かを決める（映像に触れない） -------------------------------------------------------------

@dataclass
class CardPlayer:
    """1 人ぶんの札の読みのまとまり。"""

    number: int | None
    text: np.ndarray
    logo: np.ndarray
    times: list[float]
    team: str | None = None   # "home" / "away"。決まらなければ None


def _majority(masks: list[np.ndarray]) -> np.ndarray:
    return np.mean(masks, axis=0) > 0.5


def players(sightings: list[Sighting]) -> list[CardPlayer]:
    """字の形が同じ読みをまとめる。背番号は、読めたもののうちいちばん多い値（割れていれば None）。

    背番号が読めた読みどうしは、背番号が違えば別の人にする（名前の字が似た選手が、字の形だけでは分かれないことがある。
    2026-12 の準々決勝で「34 植垣 健人」と「20 磯田 健太」が 1 つにまとまった）。
    """
    groups: list[list[Sighting]] = []
    for s in sightings:
        best, dist = None, 1.0
        for g in groups:
            if s.number is not None and g[0].number is not None and s.number != g[0].number:
                continue
            d = float((g[0].text ^ s.text).mean())
            if d < dist:
                best, dist = g, d
        # 背番号の無い札（監督・コーチ）と背番号のある札は、字の形がほぼ同じときだけ同じ人にする
        mixed = best is not None and (s.number is None) != (best[0].number is None)
        if best is not None and dist < (SAME_TEXT / 2 if mixed else SAME_TEXT):
            best.append(s)
        else:
            groups.append([s])
    out = []
    for g in groups:
        read = [s.number for s in g if s.number is not None]
        number = max(set(read), key=read.count) if read else None
        if number is not None and read.count(number) < 0.8 * len(read):
            number = None
        out.append(CardPlayer(number, _majority([s.text for s in g]), _majority([s.logo for s in g]),
                              [s.t for s in g]))
    return out


def assign_teams(found: list[CardPlayer], home_numbers: set[int], away_numbers: set[int]) -> None:
    """札のチームを、ロゴの形で決める（`team` を埋める）。

    背番号が片方のチームの名簿にしか無い札のロゴを、そのチームの手本にする。手本が両チームにそろい、
    どちらかにはっきり近い札だけチームを決める。
    """
    protos = {}
    for team, own, other in (("home", home_numbers, away_numbers), ("away", away_numbers, home_numbers)):
        logos = [p.logo for p in found if p.number in own and p.number not in other]
        if logos:
            protos[team] = _majority(logos)
    if len(protos) < 2:
        return
    for p in found:
        dh, da = float((p.logo ^ protos["home"]).mean()), float((p.logo ^ protos["away"]).mean())
        if abs(dh - da) >= 0.08:
            p.team = "home" if dh < da else "away"


def find_player(found: list[CardPlayer], team: str, number: int) -> CardPlayer | None:
    """その選手の札。同じチーム・同じ背番号の札が 2 つあれば（読み違い）決めない。"""
    hits = [p for p in found if p.team == team and p.number == number]
    return hits[0] if len(hits) == 1 else None


# ---- 札を抜く ---------------------------------------------------------------------------------

def appearances(times: list[float]) -> list[list[float]]:
    out: list[list[float]] = []
    for t in sorted(times):
        if out and t - out[-1][-1] <= APPEARANCE_GAP:
            out[-1].append(t)
        else:
            out.append([t])
    return out


def pick_times(times: list[float], limit: int = MAX_FRAMES, per: int = PER_APPEARANCE) -> list[float]:
    """札を作るのに使うコマの秒。出番の端（札が出入りしている途中）は外し、出番ごとにまんべんなく採る。"""
    picked: list[list[float]] = []
    for run in appearances(times):
        inner = run[1:-1] if len(run) >= 4 else []
        if not inner:
            continue
        step = max(1, len(inner) // per)
        picked.append(inner[::step][:per])
    out: list[float] = []
    i = 0
    while len(out) < limit and any(i < len(p) for p in picked):   # 出番を順に回して採る（どの出番も入るように）
        for p in picked:
            if i < len(p) and len(out) < limit:
                out.append(p[i])
        i += 1
    return sorted(out)


def read_crops(video: Path, times: list[float], cs: CardStyle) -> list[np.ndarray]:
    import cv2

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise SystemExit(f"動画を開けません: {video}")
    out = []
    try:
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if ok:
                out.append(_cut(frame, cs.box).copy())
    finally:
        cap.release()
    return out


def matte(crops: list[np.ndarray], cs: CardStyle) -> np.ndarray | None:
    """同じ札が出ているコマから、札だけを抜いた BGRA の画像を作る。輪郭が決まらなければ None。

    帯は形が決まっているので、そのまま不透明にする。帯の上にはみ出した頭は、コマをまたいで動かない画素として抜く
    （後ろの映像は出番ごとに違う）。後ろも動かなかったコマばかりだと、頭の周りに後ろが残る。残りは、頭の出る範囲
    （`photo`）の端や枠の上の端に届くので、届いていたら使わない。
    """
    import cv2

    if len(crops) < MIN_FRAMES:
        return None
    stack = np.stack(crops)
    med = np.median(stack, axis=0)
    bx, by, bw, bh = cs.bar
    # 帯の字のあたりが中央値と合わないコマ（出入りの途中・別の札）は捨てる
    tx, ty, tw, th = cs.text
    err = np.abs(stack[:, ty:ty + th, tx:tx + tw].astype(np.float32) - med[ty:ty + th, tx:tx + tw]).mean(axis=(1, 2, 3))
    stack = stack[err < 10]
    if len(stack) < MIN_FRAMES:
        return None
    med = np.median(stack, axis=0)
    low = stack.min(axis=0)
    near = (np.abs(stack.astype(np.float32) - med).max(axis=3) < 22).mean(axis=0)   # 中央値に近いコマの割合
    p0, p1 = cs.photo
    head = (near > 0.7).astype(np.uint8) * 255
    head[by:] = 0
    head[:, :p0] = 0
    head[:, p1:] = 0
    head = cv2.morphologyEx(head, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    head = cv2.morphologyEx(head, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    # 帯の上の辺につながっているものだけが頭
    seed = head.copy()
    seed[by - 2:by + 1, p0:p1] = 255
    _, labels = cv2.connectedComponents(seed)
    head = np.where(labels == labels[by - 1, (p0 + p1) // 2], head, 0).astype(np.uint8)
    contours, _ = cv2.findContours(head, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    head[:] = 0
    cv2.drawContours(head, contours, -1, 255, cv2.FILLED)
    margin = max(2, round(4 * cs.reference_height / 1080))
    if head[:margin].any() or head[:by - margin, p0:p0 + margin].any() or head[:by - margin, p1 - margin:p1].any():
        return None   # 後ろの映像が残っている
    if not head.any():
        return None
    soft = cv2.GaussianBlur(head, (9, 9), 0).astype(np.float32)
    alpha = (np.clip((soft - 96) / 64, 0, 1) * 255).astype(np.uint8)
    alpha[by:] = 0
    alpha[by:by + bh, bx:bx + bw] = 255
    img = med.copy()
    # 黒い帯は半透明で後ろが透ける。字のある範囲は、後ろがいちばん暗かったときの色を使う
    img[cs.mid:by + bh, bx:cs.sub_text_right] = low[cs.mid:by + bh, bx:cs.sub_text_right]
    return np.dstack([img.astype(np.uint8), alpha])


def build(video: Path, player: CardPlayer, style: CardStyle) -> np.ndarray | None:
    """その選手の札の画像（BGRA）。作れなければ None。"""
    cs = style.scaled(_video_height(video))
    crops = [c for c in read_crops(video, pick_times(player.times), cs) if is_card(c, cs)]
    return matte(crops, cs)


# ---- 切り抜きに使う札をそろえる --------------------------------------------------------------------

def roster_numbers(match: dict) -> dict[str, set[int]]:
    return {k: {p["jerseyNumber"] for p in match["teams"][k].get("players", []) if p.get("jerseyNumber") is not None}
            for k in ("home", "away")}


def team_key(match: dict, team_name: str) -> str | None:
    hits = [k for k in ("home", "away") if match["teams"][k]["name"] == team_name]
    return hits[0] if len(hits) == 1 else None


def has_sightings(cache_dir: Path, vid: str) -> bool:
    return any(load_sightings(cache_dir / f"{vid}.{cs.id}.json", cs.id) is not None for cs in card_styles())


def resolve(video: Path, vid: str, match: dict, wanted: set[tuple[str, int]], cache_dir: Path,
            progress: Callable[[float], None] | None = None) -> dict[tuple[str, int], Path]:
    """`wanted` の（"home" / "away", 背番号）の選手の札の画像を用意して、その場所を返す。札が無い・作れない選手は入らない。

    配信の読みは `cache_dir/<動画 ID>.<様式>.json`、札の画像は `cache_dir/<動画 ID>/` に残し、次からは読み直さない。
    """
    import cv2

    numbers = roster_numbers(match)
    for cs in card_styles():
        path = cache_dir / f"{vid}.{cs.id}.json"
        sightings = load_sightings(path, cs.id)
        if sightings is None:
            sightings = scan(video, cs, progress=progress)
            save_sightings(path, cs.id, sightings)
        if not sightings:
            continue
        found = players(sightings)
        assign_teams(found, numbers["home"], numbers["away"])
        out = {}
        folder = cache_dir / vid
        folder.mkdir(parents=True, exist_ok=True)
        for team, number in sorted(wanted):
            png, none = folder / f"{team}-{number:02d}.png", folder / f"{team}-{number:02d}.none"
            if png.is_file():
                out[(team, number)] = png
                continue
            if none.exists():
                continue
            player = find_player(found, team, number) if number in numbers[team] else None
            img = build(video, player, cs) if player else None
            if img is None:
                none.touch()   # 作れなかったことも残す（毎回作り直さない）
            elif cv2.imwrite(str(png), img):
                out[(team, number)] = png
        return out
    return {}


def geometry(image_style: CardStyle | None = None) -> tuple[float, float, float]:
    """重ねるときの形: 高さ 1080 の画面での枠の幅(px)、枠の中の帯の右端・下端の位置（幅・高さに対する割合）。"""
    cs = image_style or card_styles()[0]
    bx, by, bw, bh = cs.bar
    return cs.box[2] * 1080 / cs.reference_height, (bx + bw) / cs.box[2], (by + bh) / cs.box[3]
