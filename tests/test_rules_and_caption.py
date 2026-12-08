from datetime import date

import pytest

from kirinuki import caption, rules
from kirinuki.cut import Segment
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


def test_post_lines_are_required_text_and_url():
    # 投稿の文は作らず、決まりが求めるものだけを出す（handball-project#882）
    r = rules.load("nihon-senshuken-2026")
    got = caption.post_lines(r, "abcdefghijk", [Segment(192, 205), Segment(692, 705)])
    assert got == [*r.required_text, "https://www.youtube.com/watch?v=abcdefghijk&t=192s"]


def test_tournament_dates():
    r = rules.load("nihon-senshuken-2026")
    assert r.covers_match(date(2026, 12, 8)) and r.covers_match(date(2026, 12, 20))
    assert not r.covers_match(date(2025, 12, 21))
