import subprocess

import pytest

from kirinuki import matchdata
from kirinuki.cut import FADE_SECONDS, Segment, command, fades, probe, render, segments, total_seconds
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
    assert total_seconds(segs, fade=0) == 10 + 19 + 11
    # 書き出す 1 本は、つなぎ目 2 か所で重ねた分だけ短い（handball-project#895）
    assert total_seconds(segs) == 10 + 19 + 11 - 2 * FADE_SECONDS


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


def _same(video, segs):
    return [(video, s) for s in segs]


def test_command_without_fade_concats(tmp_path):
    segs = _same(tmp_path / "in.mp4", [Segment(1, 3), Segment(10, 12)])
    with_audio = command(segs, tmp_path / "out.mp4", True, "ffmpeg", fade=0)
    assert with_audio.count("-ss") == 2
    assert "[0:v:0][0:a:0][1:v:0][1:a:0]concat=n=2:v=1:a=1[v][a]" in with_audio
    muted = command(segs, tmp_path / "out.mp4", False, "ffmpeg", fade=0)
    assert "[0:v:0][1:v:0]concat=n=2:v=1:a=0[v]" in muted
    assert "[a]" not in muted


def test_command_crossfades_at_each_join(tmp_path):
    # つなぎ目で前の場面が薄くなりながら次の場面に重なる。offset はそれまでにつないだ映像の頭から数える（handball-project#895）
    segs = _same(tmp_path / "in.mp4", [Segment(1, 3), Segment(10, 13), Segment(20, 22)])
    flt = command(segs, tmp_path / "out.mp4", True, "ffmpeg")
    flt = flt[flt.index("-filter_complex") + 1]
    assert flt == ";".join([
        "[0:v:0][1:v:0]xfade=transition=fade:duration=0.500:offset=1.500[x1]",
        "[0:a:0][1:a:0]acrossfade=d=0.500[y1]",
        "[x1][2:v:0]xfade=transition=fade:duration=0.500:offset=4.000[v]",  # 2 + 3 − 0.5 − 0.5
        "[y1][2:a:0]acrossfade=d=0.500[a]",
    ])
    muted = command(segs, tmp_path / "out.mp4", False, "ffmpeg")
    assert "acrossfade" not in " ".join(muted) and "[a]" not in muted
    # 場面が 1 つなら重ねるものが無いので、今までどおり
    one = command(segs[:1], tmp_path / "out.mp4", True, "ffmpeg")
    assert "[0:v:0][0:a:0]concat=n=1:v=1:a=1[v][a]" in one


def test_fades_never_swallow_a_short_segment():
    # 区間の半分より長くは重ねない。前後から重ねても、短い区間が消えない
    segs = [Segment(0, 7), Segment(10, 10.6), Segment(20, 27)]
    assert fades(segs) == pytest.approx([0.3, 0.3])
    assert fades(segs, fade=0.2) == [0.2, 0.2]
    assert fades(segs, fade=0) == [0, 0]
    assert fades(segs[:1]) == []


def test_command_fits_other_videos(tmp_path):
    # 区間ごとに別の動画をつなぐときは、大きさ（縦横比は保って枠を足す）とコマの速さをそろえる
    segs = [(tmp_path / "a.mp4", Segment(1, 3)), (tmp_path / "b.mp4", Segment(10, 12))]
    cmd = command(segs, tmp_path / "out.mp4", True, "ffmpeg", size=(1920, 1080), fps=29.97)
    assert cmd[cmd.index("-i") + 1].endswith("a.mp4") and cmd[cmd.index("-i", cmd.index("-i") + 1) + 1].endswith("b.mp4")
    flt = cmd[cmd.index("-filter_complex") + 1]
    fit = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=29.97"
    assert flt.startswith(f"[0:v:0]{fit}[f0];[1:v:0]{fit}[f1];[f0][f1]xfade=")


def test_render_joins_different_videos(tiny_video, tmp_path):
    # 大きさもコマの速さも違う動画を、最初の動画にそろえてつなぐ（xfade はそろっていないと止まる）
    import imageio_ffmpeg

    other = tmp_path / "other.mp4"
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=10:size=120x90:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=220:duration=10",
        "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(other),
    ], check=True)
    segs = [(tiny_video, Segment(1, 4)), (other, Segment(2, 5)), (tiny_video, Segment(20, 23))]
    render(segs, tmp_path / "out.mp4")
    info, first = probe(tmp_path / "out.mp4"), probe(tiny_video)
    assert info.size == first.size and info.fps == first.fps and info.has_audio
    assert info.seconds == pytest.approx(total_seconds([s for _, s in segs]), abs=0.15)  # 9 − 0.5 × 2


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
