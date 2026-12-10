import json
from datetime import date

import pytest

from kirinuki import caption, rules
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
    led = rules.Ledger(tmp_path / "ledger")
    led.record("vid", "/a.mp4", 100)
    led.record("vid", "/b.mp4", 50)
    led.record("vid", "/a.mp4", 120)  # 同じ名前は置き換え
    assert led.total("vid") == 170
    assert led.total("vid", except_output="/a.mp4") == 50
    assert rules.Ledger(tmp_path / "ledger").total("vid") == 170  # ファイルに残る
    assert led.forget("vid", "/b.mp4") and not led.forget("vid", "/b.mp4")
    assert led.total("vid") == 120 and led.total("other") == 0
    assert [p.name for p in (tmp_path / "ledger").iterdir()] == ["vid.json"]  # 試合ごとのファイル


def test_ledger_keeps_what_another_cut_added(tmp_path):
    # 2 つの cut が同じ試合の記録を同時に開き、それぞれ書き出した後に足しても、両方残る（handball-project#889）
    first, second = rules.Ledger(tmp_path / "ledger"), rules.Ledger(tmp_path / "ledger")
    assert first.total("vid") == second.total("vid") == 0
    first.record("vid", "/a.mp4", 100)
    second.record("vid", "/b.mp4", 50)
    assert rules.Ledger(tmp_path / "ledger").clips("vid") == {"/a.mp4": 100, "/b.mp4": 50}
    first.forget("vid", "/a.mp4")
    assert second.clips("vid") == {"/b.mp4": 50}


def test_ledger_ids_differing_only_in_case_stay_apart(tmp_path):
    # 文字の大小を区別しないファイルシステムでは同じファイルになるが、記録は混ざらない
    led = rules.Ledger(tmp_path / "ledger")
    led.record("abcdefghijk", "/a.mp4", 100)
    led.record("ABCDEFGHIJK", "/b.mp4", 50)
    assert led.clips("abcdefghijk") == {"/a.mp4": 100}
    assert led.clips("ABCDEFGHIJK") == {"/b.mp4": 50}


def test_ledger_moves_the_old_single_file(tmp_path):
    # 全試合で 1 ファイルだった前の記録を、試合ごとのファイルへ 1 度だけ移す
    old = tmp_path / "ledger.json"
    old.write_text(json.dumps({"vid": {"/a.mp4": 100}, "other": {"/b.mp4": 50}}), encoding="utf-8")
    rules.Ledger(tmp_path / "ledger").record("vid", "/c.mp4", 10)
    assert not old.exists()
    led = rules.Ledger(tmp_path / "ledger")
    assert led.clips("vid") == {"/a.mp4": 100, "/c.mp4": 10}
    assert led.clips("other") == {"/b.mp4": 50}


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
    # 投稿の文は作らず、決まりが求めるものだけを出す
    r = rules.load("nihon-senshuken-2026")
    got = caption.post_lines(r, [caption.Source("abcdefghijk", 192, "男子1回戦 AvsB")])
    assert got == [*r.required_text, "https://www.youtube.com/watch?v=abcdefghijk&t=192s"]


def test_post_lines_name_each_match():
    # 試合をまたぐときは、どの URL がどの試合かを URL の前に書く（試合データに無い試合は URL だけ）
    r = rules.load("nihon-senshuken-2026")
    got = caption.post_lines(r, [caption.Source("abcdefghijk", 192, "男子1回戦 AvsB"),
                                 caption.Source("zzzzzzzzzzz", 30.5, None)])
    assert got == [*r.required_text, "男子1回戦 AvsB", "https://www.youtube.com/watch?v=abcdefghijk&t=192s",
                   "https://www.youtube.com/watch?v=zzzzzzzzzzz&t=30s"]


def test_post_block_says_x_may_take_the_url_in_a_reply():
    r = rules.load("nihon-senshuken-2026")
    head = caption.post_block(r, [caption.Source("abcdefghijk", 0)]).splitlines()[0]
    assert head == "投稿に入れる（配信の URL が要るのは YouTube・X。X は投稿への返信に入れてもよい。ほかは省いてよい）:"


def test_tournament_dates():
    r = rules.load("nihon-senshuken-2026")
    assert r.covers_match(date(2026, 12, 8)) and r.covers_match(date(2026, 12, 20))
    assert not r.covers_match(date(2025, 12, 21))
