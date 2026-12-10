from kirinuki import matchdata

from conftest import VIDEO_ID, make_match, set_whistle


def test_goal_whistle_is_read():
    # 笛の秒は、試合データに載っている得点だけに付く
    scenes = matchdata.scenes_from_match(set_whistle(make_match(), 700, 701.7))
    assert [s.whistle_seconds for s in scenes] == [None, 701.7, None, None]


def test_goals_are_sorted_and_scored(match):
    scenes = matchdata.scenes_from_match(match)
    assert [s.video_seconds for s in scenes] == [200, 700, 2600, 2610]
    assert [s.score for s in scenes] == ["1-0", "1-1", "2-1", "3-1"]
    assert [s.no for s in scenes] == [1, 2, 3, 4]
    assert [s.team for s in scenes] == ["ホーム", "アウェイ", "ホーム", "ホーム"]


def test_scorer_name_and_jersey(match):
    scenes = matchdata.scenes_from_match(match)
    assert (scenes[0].scorer, scenes[0].jersey) == ("山田 太郎", 7)
    assert (scenes[1].scorer, scenes[1].jersey) == ("鈴木 次郎", 9)
    # 得点者が分からない得点も場面には残す
    assert (scenes[3].scorer, scenes[3].jersey) == (None, None)


def test_match_clock_skips_stoppages(match):
    scenes = {s.video_seconds: s for s in matchdata.scenes_from_match(match)}
    assert (scenes[200].half, scenes[200].match_seconds) == (1, 100)
    # 600〜660 秒のタイムアウトの 60 秒は試合時計が止まっている
    assert (scenes[700].half, scenes[700].match_seconds) == (1, 600 - 60 + 0)
    # 後半は 30:00 から数える
    assert (scenes[2600].half, scenes[2600].match_seconds) == (2, 1800 + 100)
    assert scenes[2600].match_time == "31:40"


def test_goal_outside_phases_has_no_clock():
    m = make_match()
    m["facts"] = [f for f in m["facts"] if f["payload"]["kind"] == "play"]
    s = matchdata.scenes_from_match(m)[0]
    assert (s.half, s.match_seconds) == (None, None)


def test_find_by_videos_looks_in_index_and_competitions():
    other = make_match()
    other["match"]["configuration"]["video"]["source"]["externalID"] = "zzzzzzzzzzz"
    files = {
        "matches/index.json": {"matches": [{"slug": "a", "hasVideo": True}, {"slug": "t", "hasVideo": False},
                                           {"slug": "b", "hasVideo": True}]},
        "competitions/index.json": {"competitions": [{"id": "c", "divisions": [{"id": "c-men", "title": "男子"}]}]},
        "competitions/c-men.json": {"matches": [{"slug": "b", "hasVideo": True, "round": "2回戦"}]},
        "matches/a.json": other,
        "matches/b.json": make_match(),
    }
    seen = []

    def fetch(path):
        seen.append(path)
        return files[path]

    found = matchdata.find_by_videos([VIDEO_ID, "zzzzzzzzzzz", "nonexistent"], fetch)
    assert found[VIDEO_ID].slug == "b" and "nonexistent" not in found
    # 投稿に出す試合の名前。注目の試合にも載る試合も、大会の一覧の部門と回戦を付ける
    assert found[VIDEO_ID].label == "男子2回戦 ホームvsアウェイ"
    assert found["zzzzzzzzzzz"].label == "ホームvsアウェイ"  # 大会の一覧に無い試合は回戦が分からない
    assert "matches/t.json" not in seen  # 動画の無い試合は開かない
    assert seen.count("matches/b.json") == 1  # 試合のファイルは何試合探しても 1 回ずつ


def test_scenes_from_match_carry_the_video_id(match):
    assert {s.video_id for s in matchdata.scenes_from_match(match)} == {VIDEO_ID}


def test_load_match_from_file(match_file):
    assert matchdata.video_id_of(matchdata.load_match(str(match_file))) == VIDEO_ID


def test_timer_mode_match_has_no_video_id(match):
    match["match"]["configuration"] = {"kind": "timer"}
    assert matchdata.video_id_of(match) is None


def test_match_date_is_japan_time(match):
    from datetime import date
    assert matchdata.match_date(match) == date(2026, 12, 13)
    match["match"]["date"] = "2026-12-07T16:00:00Z"  # 日本時間 12-08 01:00
    assert matchdata.match_date(match) == date(2026, 12, 8)
