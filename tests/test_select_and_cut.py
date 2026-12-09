import pytest

from kirinuki import matchdata
from kirinuki.cut import Segment, command, segments, total_seconds
from kirinuki.scenes import Scene, read_scenes, write_scenes
from kirinuki.select import Filter, apply, parse_pick

from conftest import set_whistle


def _scenes(match):
    return matchdata.scenes_from_match(match)


def test_parse_pick():
    assert parse_pick("1,3,5-7") == {1, 3, 5, 6, 7}
    with pytest.raises(ValueError):
        parse_pick("5-3")


def test_filters(match):
    s = _scenes(match)
    assert [x.no for x in apply(s, Filter(pick="1,4"))] == [1, 4]
    assert [x.no for x in apply(s, Filter(team="アウェイ"))] == [2]
    # 名前の空白の有無は問わない
    assert [x.no for x in apply(s, Filter(player="古屋一郎"))] == [3]
    assert [x.no for x in apply(s, Filter(jersey=7))] == [1]
    assert [x.no for x in apply(s, Filter(half=2))] == [3, 4]
    assert [x.no for x in apply(s, Filter(from_time="30:00"))] == [3, 4]
    assert [x.no for x in apply(s, Filter(to_time="05:00"))] == [1]
    assert Filter().is_empty() and not Filter(half=1).is_empty()


def test_segments_merge_overlaps_and_clamp():
    sc = [Scene(no=i, video_seconds=t, team="x", score="0-0") for i, t in enumerate([5, 30, 36, 100], 1)]
    segs = segments(sc, before=8, after=5, video_seconds=103)
    # 5 秒の得点は 0 秒で頭打ち・30 と 36 は重なるので 1 区間・100 は動画の終わりで止まる
    assert segs == [Segment(0, 10), Segment(22, 41), Segment(92, 103)]
    assert total_seconds(segs) == 10 + 19 + 11


def test_segments_reach_the_whistle():
    # 笛の秒が分かる場面は、得点 + after より笛 + after_whistle が遅ければそこまで流す
    late = Scene(no=1, video_seconds=30, team="x", score="1-0", whistle_seconds=31.5)
    early = Scene(no=2, video_seconds=60, team="x", score="2-0", whistle_seconds=60.25)
    none = Scene(no=3, video_seconds=90, team="x", score="3-0")
    sc = [late, early, none]
    assert segments(sc, before=6, after=1, after_whistle=1) == [
        Segment(24, 32.5), Segment(54, 61.25), Segment(84, 91)]
    # 笛の鳴り始めで切る。笛が得点 + after より前なら得点 + after のまま
    assert segments(sc, before=6, after=1, after_whistle=0) == [
        Segment(24, 31.5), Segment(54, 61), Segment(84, 91)]
    # 動画の終わりは越えない
    assert segments([late], before=6, after=1, video_seconds=32, after_whistle=1) == [Segment(24, 32)]


def test_command_with_and_without_audio(tmp_path):
    segs = [Segment(1, 3), Segment(10, 12)]
    with_audio = command(tmp_path / "in.mp4", segs, tmp_path / "out.mp4", True, "ffmpeg")
    assert with_audio.count("-ss") == 2
    assert "[0:v:0][0:a:0][1:v:0][1:a:0]concat=n=2:v=1:a=1[v][a]" in with_audio
    muted = command(tmp_path / "in.mp4", segs, tmp_path / "out.mp4", False, "ffmpeg")
    assert "[0:v:0][1:v:0]concat=n=2:v=1:a=0[v]" in muted
    assert "[a]" not in muted


def test_scenes_csv_round_trip(tmp_path, match):
    s = _scenes(set_whistle(match, 200, 201.2))
    assert s[0].whistle_seconds == 201.2
    p = tmp_path / "scenes.csv"
    write_scenes(p, s)
    back = read_scenes(p)
    assert [(x.no, x.video_seconds, x.team, x.score, x.scorer, x.jersey, x.half) for x in back] == \
        [(x.no, x.video_seconds, x.team, x.score, x.scorer, x.jersey, x.half) for x in s]
    assert [x.match_seconds for x in back] == [int(x.match_seconds) for x in s]
    # 一覧から切っても笛まで流せるよう、笛の秒も書いて読む
    assert [x.whistle_seconds for x in back] == [x.whistle_seconds for x in s]
