"""選手の札（handball-project#903）。札は作り物で、配信の映像は使わない。"""

from __future__ import annotations

import subprocess

import cv2
import numpy as np
import pytest

from kirinuki import cards
from kirinuki.cards import Sighting
from kirinuki.cut import CardOverlay, Segment, card_filters, command, place_cards, probe, render

from conftest import make_match

CS = cards.card_styles()[0]
W, H = CS.box[2], CS.box[3]
BLUE = (230, 80, 20)   # BGR


def draw_card(number: int | None, name: int, logo: int, background) -> np.ndarray:
    """札の枠の画像。`name`・`logo` は字とロゴの形を決める種。`background` は後ろの映像（枠と同じ大きさ）。"""
    img = background.copy()
    bx, by, bw, bh = CS.bar
    img[by:CS.mid, bx:bx + bw] = 250
    img[CS.mid:by + bh, bx:bx + bw] = 20
    if number is not None:
        nx, ny, nw, nh = CS.number
        x = nx + 6
        for ch in str(number):
            _, aspect, shape = next(t for t in CS.digits if t[0] == int(ch))
            h = 60
            w = round(h * aspect)
            glyph = cv2.resize(shape.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
            img[ny + 10:ny + 10 + h, x:x + w][glyph] = BLUE
            x += w + 6
    tx, ty, tw, th = CS.text
    rng = np.random.default_rng(name)
    for i in range(6):   # 名前の字の代わりの、人ごとに違う黒い四角
        x, y = tx + 10 + i * 50, ty + 10 + int(rng.integers(0, 30))
        img[y:y + int(rng.integers(20, 50)), x:x + int(rng.integers(15, 40))] = 10
    lx, ly, lw, lh = CS.logo
    if logo:
        img[ly + 10:ly + lh - 10, lx + 10:lx + 30] = 10
    else:
        img[ly + 10:ly + 40, lx + 10:lx + lw - 10] = 10
    p0, p1 = CS.photo
    cv2.ellipse(img, ((p0 + p1) // 2, by - 10), (60, 80), 0, 0, 360, (90, 130, 190), cv2.FILLED)   # 頭
    img[by:CS.mid, p0:p1] = 250
    cv2.ellipse(img, ((p0 + p1) // 2, by + bh), (95, 90), 0, 180, 360, (40, 40, 200), cv2.FILLED)   # 肩
    return img


def moving(seed: int) -> np.ndarray:
    """コマごとに違う後ろの映像。"""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 256, (H // 16 + 1, W // 16 + 1, 3), dtype=np.uint8)
    return cv2.resize(small, (W, H), interpolation=cv2.INTER_NEAREST)


def test_style_has_the_card_and_all_digits():
    assert CS.reference_height == 1080
    assert sorted(d for d, _, _ in CS.digits) == list(range(10))


def test_finds_and_reads_a_card():
    assert not cards.is_card(moving(1), CS)
    for number in (7, 16, 20, 34, 89, 5):
        crop = draw_card(number, 1, 0, moving(number))
        assert cards.is_card(crop, CS)
        assert cards.read_number(crop, CS) == number
    # 背番号の所に数字でないものがある札（監督・コーチ）は読まない
    staff = draw_card(None, 1, 0, moving(2))
    nx, ny, nw, nh = CS.number
    staff[ny + 20:ny + 40, nx + 5:nx + 90] = BLUE
    assert cards.read_number(staff, CS) is None
    assert cards.read_number(draw_card(None, 1, 0, moving(3)), CS) is None


def test_scaled_style_reads_a_smaller_frame():
    cs = CS.scaled(720)
    crop = cv2.resize(draw_card(24, 1, 0, moving(4)), (cs.box[2], cs.box[3]), interpolation=cv2.INTER_AREA)
    assert cards.is_card(crop, cs)
    assert cards.read_number(crop, cs) == 24


def _sightings(number, name, logo, times):
    return [cards.sight(draw_card(number, name, logo, moving(int(t * 10) + name)), t, CS) for t in times]


def test_groups_sightings_into_players_and_teams():
    seen = (_sightings(7, 1, 0, [10, 10.5, 11, 50, 50.5]) + _sightings(9, 2, 1, [20, 20.5, 21])
            + _sightings(17, 3, 0, [30, 30.5]) + _sightings(None, 4, 1, [40, 40.5]))
    assert all(s is not None for s in seen)
    found = cards.players(seen)
    assert sorted((p.number, len(p.times)) for p in found if p.number) == [(7, 5), (9, 3), (17, 2)]
    assert len(found) == 4
    cards.assign_teams(found, {7, 17}, {9})
    by_number = {p.number: p.team for p in found}
    assert by_number == {7: "home", 17: "home", 9: "away", None: "away"}   # 監督の札も、ロゴでチームが決まる
    assert cards.find_player(found, "home", 7).times == [10, 10.5, 11, 50, 50.5]
    assert cards.find_player(found, "away", 7) is None


def test_same_number_on_both_teams_is_told_apart_by_the_logo():
    seen = (_sightings(20, 1, 0, [10, 10.5]) + _sightings(20, 2, 1, [20, 20.5])
            + _sightings(7, 3, 0, [30, 30.5]) + _sightings(9, 4, 1, [40, 40.5]))
    found = cards.players(seen)
    cards.assign_teams(found, {7, 20}, {9, 20})
    assert cards.find_player(found, "home", 20).times == [10, 10.5]
    assert cards.find_player(found, "away", 20).times == [20, 20.5]


def test_similar_names_with_different_numbers_stay_apart():
    # 字の形がほとんど同じでも、背番号が違えば別の人
    text = np.zeros(cards.TEXT_SIG[::-1], bool)
    logo = np.zeros(cards.LOGO_SIG[::-1], bool)
    found = cards.players([Sighting(1, 34, text, logo), Sighting(2, 20, text, logo), Sighting(3, 34, text, logo)])
    assert sorted((p.number, p.times) for p in found) == [(20, [2]), (34, [1, 3])]


def test_teams_stay_unknown_without_a_number_unique_to_each_team():
    found = cards.players(_sightings(20, 1, 0, [10, 10.5]) + _sightings(20, 2, 1, [20, 20.5]))
    cards.assign_teams(found, {20}, {20})
    assert [p.team for p in found] == [None, None]


def test_pick_times_skips_the_edges_and_uses_every_appearance():
    first = [10 + i * 0.5 for i in range(30)]
    second = [100 + i * 0.5 for i in range(6)]
    picked = cards.pick_times(first + second + [200.0, 200.5], limit=10, per=8)
    assert 10 not in picked and 24.5 not in picked and 100 not in picked and 102.5 not in picked
    assert not any(t >= 200 for t in picked)   # 出番が短すぎて、出入りの途中しか無い
    assert sum(t >= 100 for t in picked) == 4
    assert len(picked) == 10


def test_matte_cuts_the_head_out_of_a_moving_background():
    img = cards.matte([draw_card(7, 1, 0, moving(i)) for i in range(12)], CS)
    assert img is not None and img.shape == (H, W, 4)
    alpha = img[..., 3]
    bx, by, bw, bh = CS.bar
    p0, p1 = CS.photo
    assert (alpha[by:by + bh, bx:bx + bw] == 255).all()          # 帯は不透明
    assert alpha[by + bh:].max() == 0 and alpha[:by, :p0].max() == 0   # 帯の外と、頭の出ない所は透明
    assert alpha[by - 40, (p0 + p1) // 2] == 255                 # 頭
    assert alpha[by - 40, p0 + 10] == 0                          # 頭の横（後ろの映像）
    assert alpha[10].max() == 0


def test_matte_gives_up_when_the_background_does_not_move():
    still = moving(1)
    assert cards.matte([draw_card(7, 1, 0, still) for _ in range(12)], CS) is None
    assert cards.matte([draw_card(7, 1, 0, moving(i)) for i in range(3)], CS) is None   # コマが少なすぎる


@pytest.fixture(scope="module")
def card_video(tmp_path_factory):
    """高さ 1080・20 秒。1〜9 秒にホームの 7 番、11〜19 秒にアウェイの 9 番の札が右下に出る。"""
    import imageio_ffmpeg

    out = tmp_path_factory.mktemp("cards") / "match.mp4"
    x, y, w, h = CS.box
    fps = 4
    proc = subprocess.Popen([
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo",
        "-pix_fmt", "bgr24", "-s", "1920x1080", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "ultrafast",
        "-crf", "12", "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    for n in range(20 * fps):
        t = n / fps
        frame = np.full((1080, 1920, 3), 90, np.uint8)
        frame[y:y + h, x:x + w] = moving(n)
        if 1 <= t < 9:
            frame[y:y + h, x:x + w] = draw_card(7, 1, 0, moving(n))
        elif 11 <= t < 19:
            frame[y:y + h, x:x + w] = draw_card(9, 2, 1, moving(n))
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    assert proc.wait() == 0
    return out


def test_resolve_reads_the_video_once_and_keeps_the_cards(card_video, tmp_path, monkeypatch):
    match = make_match()
    got = cards.resolve(card_video, "vid", match, {("home", 7), ("away", 9), ("home", 17), ("away", 7)}, tmp_path)
    assert sorted(got) == [("away", 9), ("home", 7)]   # 札が出ていない選手・名簿に居ない背番号は入らない
    img = cv2.imread(str(got[("home", 7)]), cv2.IMREAD_UNCHANGED)
    assert img.shape == (H, W, 4)
    assert cards.read_number(img[..., :3], CS) == 7
    assert cards.has_sightings(tmp_path, "vid") and not cards.has_sightings(tmp_path, "other")

    # 2 回目は動画に触れない（読みも札も残っている）
    def refuse(*args, **kwargs):
        raise AssertionError("読み直しました")

    monkeypatch.setattr(cards, "scan", refuse)
    monkeypatch.setattr(cards, "build", refuse)
    again = cards.resolve(card_video, "vid", match, {("home", 7), ("home", 17)}, tmp_path)
    assert again == {("home", 7): got[("home", 7)]}


def test_sightings_survive_saving(tmp_path):
    seen = _sightings(7, 1, 0, [10, 10.5]) + _sightings(None, 2, 1, [20])
    cards.save_sightings(tmp_path / "a" / "s.json", CS.id, seen)
    back = cards.load_sightings(tmp_path / "a" / "s.json", CS.id)
    assert [(s.t, s.number) for s in back] == [(10, 7), (10.5, 7), (20, None)]
    assert all((a.text == b.text).all() and (a.logo == b.logo).all() for a, b in zip(seen, back))
    assert cards.load_sightings(tmp_path / "a" / "s.json", "other-style") is None
    assert cards.load_sightings(tmp_path / "none.json", CS.id) is None


# ---- 重ねる ----------------------------------------------------------------------------------

def test_place_cards_keeps_the_same_card_up_across_a_join(tmp_path):
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    placed = place_cards([(a, 0, 7.5), (a, 8.0, 15.0), (b, 15.5, 20.0), (a, 20.5, 25.0), (a, 30.0, 30.0)])
    assert placed == [(a, 0, 15.0), (b, 15.5, 20.0), (a, 20.5, 25.0)]


def test_command_overlays_cards_after_joining_and_before_comments(tmp_path):
    card = CardOverlay(tmp_path / "c.png", 0.0, 3.0, 820, 0.95, 0.97)
    cmd = command([(tmp_path / "v.mp4", Segment(1, 4)), (tmp_path / "v.mp4", Segment(10, 14))], tmp_path / "o.mp4",
                  audio=True, exe="ffmpeg", cards=[card], frame=(1920, 1080), text="drawtext=x")
    at = cmd.index(str(tmp_path / "c.png"))
    assert cmd[at - 3:at] == ["-loop", "1", "-i"]
    flt = cmd[cmd.index("-filter_complex") + 1]
    assert "[2:v]format=rgba,scale=616:-1,fade=in:st=0.000:d=0.200:alpha=1,fade=out:st=2.800:d=0.200:alpha=1[c0]" in flt
    assert "[j][c0]overlay=x=1880-w*0.9500:y=1056-h*0.9700:shortest=1:enable='between(t,0.000,3.000)'[c]" in flt
    assert flt.endswith("[c]drawtext=x[v]")
    assert card_filters([card], (1280, 720), 1, "[j]", "[v]").startswith("[1:v]format=rgba,scale=410:-1")


def test_render_overlays_the_card_only_in_its_time(tiny_video, tmp_path):
    png = tmp_path / "card.png"
    img = np.zeros((306, 820, 4), np.uint8)
    img[120:296, 10:780] = (255, 0, 255, 255)
    cv2.imwrite(str(png), img)
    width, right, bottom = cards.geometry()
    segs = [(tiny_video, Segment(1, 5))]
    render(segs, tmp_path / "plain.mp4")
    render(segs, tmp_path / "card.mp4", cards=[CardOverlay(png, 0, 2, width, right, bottom)])
    assert probe(tmp_path / "card.mp4").seconds == pytest.approx(probe(tmp_path / "plain.mp4").seconds, abs=0.05)

    def changed(seconds):
        frames = []
        for name in ("plain.mp4", "card.mp4"):
            cap = cv2.VideoCapture(str(tmp_path / name))
            cap.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000)
            ok, frame = cap.read()
            cap.release()
            assert ok
            frames.append(frame.astype(int))
        return abs(frames[0] - frames[1]).max(axis=2) > 60

    during, after = changed(1), changed(3)
    assert after.sum() == 0
    h, w = during.shape
    assert during[int(h * 0.8):, w // 2:].sum() > 20     # 右下にだけ出る
    assert during[: int(h * 0.75)].sum() == 0 and during[:, : w // 2].sum() == 0
