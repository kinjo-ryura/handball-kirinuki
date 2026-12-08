"""画面のスコア表示から得点を拾う。数字の読み・得点の組み立て・動画からの通し。"""

import json
from dataclasses import replace

import pytest

from kirinuki import digits, scoreboard
from kirinuki.scoreboard import Plateau, best_chain, changes, fit, plateaus, scenes_from_reads

from drawing import COMBINED, SPLIT, blank_frame, draw_score, score_video, slant_boxes


SCORES = [(0, 0), (1, 7), (11, 9), (23, 18), (30, 21), (16, 38)]


@pytest.mark.parametrize("left,right", SCORES + [(40, 31), (14, 24)])
def test_reads_split_boxes(left, right):
    img = blank_frame()
    draw_score(img, SPLIT, left, right)
    assert SPLIT.read(img) == (left, right)


# 一体表示の試験に 4 を使わないのは、試験で描く 4 の中棒だけの列がハイフンと同じ形になるから（読まずに捨てる）。
# 配信の 4 はこの形にならず、第77回日本選手権の決勝は 41-31 まで全部の状態を読めた
@pytest.mark.parametrize("left,right", SCORES)
def test_reads_combined_display(left, right):
    img = blank_frame()
    draw_score(img, COMBINED, left, right)
    assert COMBINED.read(img) == (left, right)


def test_reads_after_scaling_to_720p():
    import cv2

    img = blank_frame()
    draw_score(img, SPLIT, 12, 10)
    big = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_LINEAR)
    assert SPLIT.scaled(720).read(big) == (12, 10)


ITALIC = 0.3


@pytest.mark.parametrize("left,right", SCORES)
def test_reads_italic_split_boxes_after_standing_them_up(left, right):
    img = blank_frame()
    draw_score(img, SPLIT, left, right)
    slant_boxes(img, SPLIT, ITALIC)
    assert replace(SPLIT, slant=ITALIC).read(img) == (left, right)


def test_italic_digits_are_not_read_without_the_slant():
    # 斜体では 2 桁の列が重なり、インクの無い列で桁に割れない
    img = blank_frame()
    draw_score(img, SPLIT, 23, 18)
    slant_boxes(img, SPLIT, ITALIC)
    assert SPLIT.read(img) != (23, 18)


def test_slant_survives_scaling_to_720p():
    import cv2

    img = blank_frame()
    draw_score(img, SPLIT, 30, 21)
    slant_boxes(img, SPLIT, ITALIC)
    big = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_LINEAR)
    assert replace(SPLIT, slant=ITALIC).scaled(720).shifted(0, 0).read(big) == (30, 21)


def test_blank_screen_reads_nothing():
    assert SPLIT.read(blank_frame()) is None and COMBINED.read(blank_frame()) is None


def test_registered_styles_are_well_formed():
    found = scoreboard.styles()
    assert found, "様式が 1 つも登録されていない"
    for s in found:
        rects = [r for r in (s.rect, s.left, s.right) if r is not None]
        assert (s.rect is None) != (s.left is None), s.id  # 一体か左右別かのどちらか
        assert (s.left is None) == (s.right is None), s.id
        for x, y, w, h in rects:
            assert 0 <= x and 0 <= y and x + w <= s.reference_height * 16 / 9 and y + h <= s.reference_height, s.id
        assert 0 <= s.slant < 0.5, s.id


def _reads(*runs):
    """(値の左, 右, 回数) を 5/3 秒おきの読みに並べる。左が None の run は読めなかった秒。"""
    out, t = [], 0.0
    for left, right, n in runs:
        for _ in range(n):
            if left is not None:
                out.append((int(round(t)), left, right))
            t += 5 / 3
    return out


def test_chain_drops_a_misread_plateau():
    # 17-13 の末尾が欠けて 17-1 と 3 回続いても、スコアは減らないので並びに乗らない
    reads = _reads((0, 0, 6), (1, 0, 6), (17, 1, 3), (1, 1, 6), (2, 1, 6))
    chain = best_chain([Plateau(-1, -1, 0, 0, scoreboard.ANCHOR_WEIGHT)] + plateaus(reads))
    assert [(p.left, p.right) for p in chain] == [(0, 0), (0, 0), (1, 0), (1, 1), (2, 1)]
    assert fit(reads) == pytest.approx(24 / 27)


def test_single_and_double_misreads_are_ignored():
    reads = _reads((0, 0, 6), (8, 8, 1), (0, 0, 3), (9, 9, 2), (1, 0, 6))
    assert [(c.left, c.right) for c in changes(reads)] == [(1, 0)]


def test_scenes_lead_the_display_change():
    reads = _reads((0, 0, 12), (1, 0, 12))  # 表示は 20 秒で 1-0 に
    [scene] = scenes_from_reads(reads, "左", "右")
    assert scene.video_seconds == pytest.approx(20 - scoreboard.LEAD_SECONDS)
    assert (scene.team, scene.score, scene.source, scene.scorer, scene.half) == ("左", "1-0", "score-display", None, None)


def test_skipped_state_gives_one_scene_per_goal():
    # 1-0 を読み落として 0-0 → 1-1。2 本とも同じ秒に並べ、どちらのチームにも 1 点ずつ
    reads = _reads((0, 0, 6), (1, 1, 6))
    sc = scenes_from_reads(reads, "左", "右")
    assert [(s.no, s.team, s.score) for s in sc] == [(1, "左", "1-0"), (2, "右", "1-1")]
    assert sc[0].video_seconds == sc[1].video_seconds


def test_change_hidden_by_a_replay_moves_to_the_gap_start():
    # 0-0 を 10 秒まで読み、12 秒ぶん表示が消え（リプレイ）、明けたら 1-0
    reads = _reads((0, 0, 7), (None, None, 7), (1, 0, 6))
    [ch] = changes(reads)
    assert ch.wall == reads[6][0]  # 0-0 を最後に読んだ秒 = 途切れの始まり


def test_scan_and_read_video(tmp_path, monkeypatch):
    video = score_video(tmp_path / "s.mp4", SPLIT, [(0, 0, 0), (20, 1, 0), (40, None, None), (48, 1, 1), (70, 2, 1)], 90)
    monkeypatch.setattr(scoreboard, "styles", lambda: [COMBINED, SPLIT])
    sc, style = scoreboard.read_video(video, "abcdefghijk", "A", "B", cache_dir=tmp_path / "reads")
    assert style.id == "test-split"
    assert [(s.team, s.score) for s in sc] == [("A", "1-0"), ("B", "1-1"), ("A", "2-1")]
    assert sc[0].video_seconds == pytest.approx(17, abs=2)
    assert sc[1].video_seconds == pytest.approx(40 - scoreboard.LEAD_SECONDS, abs=2)  # 表示が消えた秒へ寄せる
    assert sc[2].video_seconds == pytest.approx(67, abs=2)
    cached = tmp_path / "reads" / "abcdefghijk.test-split.csv"
    assert cached.exists()

    # 2 回目は残した読みを使い、動画を読み直さない
    monkeypatch.setattr(scoreboard, "scan", lambda *a, **k: pytest.fail("読み直した"))
    again, _ = scoreboard.read_video(video, "abcdefghijk", "A", "B", cache_dir=tmp_path / "reads")
    assert again == sc


def test_read_video_stops_on_an_unknown_display(tiny_video, tmp_path, monkeypatch):
    monkeypatch.setattr(scoreboard, "styles", lambda: [SPLIT])
    with pytest.raises(scoreboard.Unreadable) as e:
        scoreboard.read_video(tiny_video, "abcdefghijk", "A", "B", cache_dir=tmp_path)
    assert e.value.reason == "read-rate"


def test_read_video_stops_when_reads_do_not_fit(tmp_path, monkeypatch):
    # 表示は読めるが、値が行ったり来たりする（違う様式を読んでいるときの形）
    timeline = [(t, (t // 6) % 2 * 9, (t // 6) % 2 * 9) for t in range(0, 90, 6)]
    video = score_video(tmp_path / "s.mp4", SPLIT, timeline, 90)
    monkeypatch.setattr(scoreboard, "styles", lambda: [SPLIT])
    with pytest.raises(scoreboard.Unreadable) as e:
        scoreboard.read_video(video, "abcdefghijk", "A", "B", cache_dir=tmp_path / "reads")
    assert e.value.reason == "fit"


def test_prepare_returns_none_outside_the_frame():
    assert digits.prepare(blank_frame(), (700, 400, 10, 10), True) is None
