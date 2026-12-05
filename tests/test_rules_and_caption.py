from datetime import date

import pytest

from kirinuki import caption, matchdata, rules
from kirinuki.cut import Segment
from kirinuki.scenes import Scene
from kirinuki.youtube import video_id, watch_url


def test_load_rules():
    r = rules.load("nihon-senshuken-2026")
    assert (r.max_clip_seconds, r.max_match_seconds) == (180, 600)
    assert "#ハンド日本選手権2026" in r.required_text
    assert "切り抜き元：日本ハンドボール協会公式配信" in r.required_text
    assert r.in_period(date(2026, 12, 8)) and r.in_period(date(2027, 1, 11))
    assert not r.in_period(date(2026, 12, 7)) and not r.in_period(date(2027, 1, 12))


def test_unknown_rules():
    with pytest.raises(SystemExit, match="nihon-senshuken-2026"):
        rules.load("nope")


def test_ledger(tmp_path):
    led = rules.Ledger(tmp_path / "l.json")
    led.record("vid", "/a.mp4", 100)
    led.record("vid", "/b.mp4", 50)
    led.record("vid", "/a.mp4", 120)  # 同じ名前は置き換え
    assert led.total("vid") == 170
    assert led.total("vid", except_output="/a.mp4") == 50
    assert rules.Ledger(tmp_path / "l.json").total("vid") == 170  # ファイルに残る
    assert led.forget("vid", "/b.mp4") and not led.forget("vid", "/b.mp4")
    assert led.total("vid") == 120 and led.total("other") == 0


@pytest.mark.parametrize("text", [
    "abcdefghijk",
    "https://www.youtube.com/watch?v=abcdefghijk",
    "https://www.youtube.com/watch?v=abcdefghijk&t=120s",
    "https://youtu.be/abcdefghijk?t=3",
    "https://www.youtube.com/live/abcdefghijk",
    "https://m.youtube.com/watch?v=abcdefghijk",
])
def test_video_id(text):
    assert video_id(text) == "abcdefghijk"


def test_video_id_rejects_others():
    with pytest.raises(ValueError):
        video_id("https://example.com/watch?v=abcdefghijk")


def test_watch_url():
    assert watch_url("abcdefghijk") == "https://www.youtube.com/watch?v=abcdefghijk"
    assert watch_url("abcdefghijk", 1820.7) == "https://www.youtube.com/watch?v=abcdefghijk&t=1820s"


def test_caption_has_required_text_and_url(match):
    r = rules.load("nihon-senshuken-2026")
    scenes = matchdata.scenes_from_match(match)[:2]
    text = caption.text(r, "abcdefghijk", "ホーム", "アウェイ", scenes, [Segment(192, 205), Segment(692, 705)])
    for line in r.required_text:
        assert line in text
    assert "https://www.youtube.com/watch?v=abcdefghijk&t=192s" in text
    assert "前半 01:40 7 山田 太郎（ホーム）1-0" in text
    assert "ホーム vs アウェイ" in text


def test_caption_line_without_scorer():
    s = Scene(no=1, video_seconds=10, team="左", score="3-2", source="score-display")
    assert caption.describe(s) == "左 3-2"


def test_tournament_dates():
    r = rules.load("nihon-senshuken-2026")
    assert r.covers_match(date(2026, 12, 8)) and r.covers_match(date(2026, 12, 20))
    assert not r.covers_match(date(2025, 12, 21))
