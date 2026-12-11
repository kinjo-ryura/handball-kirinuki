import subprocess

import pytest

from kirinuki import matchdata
from kirinuki.cut import (FADE_SECONDS, FONT, Comment, Segment, command, comment_filters, comment_is_rushed,
                          COMMENT_MAX_WIDTH_WITH_CARD, comment_problem, fades, place_comments, wrap, probe, render, seconds_by_video, segments, text_width,
                          total_seconds)
from kirinuki.scenes import Scene, read_scenes, write_scenes
from kirinuki.select import Filter, apply, parse_pick

from conftest import VIDEO_ID, set_whistle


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
    # どの配信の場面かも書いて読む（試合ごとの一覧の行を集めて、試合をまたいでつなぐ）
    assert {x.video_id for x in back} == {VIDEO_ID}


def test_scenes_csv_takes_hand_written_rows(tmp_path):
    # 得点でない場面も行を書き足せる。要るのは秒だけで、配信は URL で書いてもよい
    p = tmp_path / "scenes.csv"
    p.write_text("video_seconds,video_id\n30.5,https://youtu.be/abcdefghijk?t=3\n40,\n", encoding="utf-8")
    back = read_scenes(p)
    assert [(x.no, x.video_seconds, x.video_id, x.team) for x in back] == [(1, 30.5, VIDEO_ID, ""), (2, 40, None, "")]
    p.write_text("no,team\n1,赤\n", encoding="utf-8")
    with pytest.raises(ValueError, match="1 行目.*video_seconds"):
        read_scenes(p)


def test_seconds_by_video():
    # 同じ配信どうしのつなぎ目は重ねた分を引き、別の配信とのつなぎ目で重ねた秒は両方の試合に数える
    plan = [("a", Segment(8, 11)), ("a", Segment(12, 15)), ("b", Segment(28, 31))]
    assert seconds_by_video(plan, 0.5) == {"a": 5.5, "b": 3}
    assert total_seconds([seg for _, seg in plan], 0.5) == 8


# ---- 場面ごとの一言（一覧の comment の列・handball-project#903） ----------------------------------------------


def _scene(no, seconds, comment=None, vid="a", whistle=None):
    return Scene(no=no, video_seconds=seconds, team="", score="", video_id=vid, comment=comment, whistle_seconds=whistle)


def test_scenes_csv_keeps_comments(tmp_path):
    p = tmp_path / "scenes.csv"
    write_scenes(p, [_scene(1, 10, "左利きの速攻, 止められない", vid=VIDEO_ID), _scene(2, 20, vid=VIDEO_ID)])
    assert [x.comment for x in read_scenes(p)] == ["左利きの速攻, 止められない", None]
    # comment の列の無い一覧（前に書き出したもの）も読める
    p.write_text("video_seconds\n30\n", encoding="utf-8")
    assert read_scenes(p)[0].comment is None


def test_comments_show_during_their_scene():
    scenes = [_scene(1, 10, "一つ目"), _scene(2, 30), _scene(3, 50, "三つ目")]
    segs = segments(scenes, 6, 1)  # 4〜11・24〜31・44〜51。書き出す 1 本では 0〜7・6.5〜13.5・13〜20
    got = place_comments([("a", seg) for seg in segs], scenes, 6, 1)
    # つなぎ目で前後の場面が重なっている 0.5 秒は出さない。最初の頭と最後の終わりは重ならないので、端まで出す
    assert [(c.no, c.text, c.start, c.end) for c in got] == [(1, "一つ目", 0, 6.5), (3, "三つ目", 13.5, 20)]
    # 重ねないなら、区間の端から端まで
    assert [(c.start, c.end) for c in place_comments([("a", seg) for seg in segs], scenes, 6, 1, fade=0)] == \
        [(0, 7), (14, 21)]


def test_comments_in_a_merged_segment_take_turns():
    # 区間がつながった場面（10 秒と 13 秒の得点）は、前の一言を得点の後まで出してから、次の一言を出す
    scenes = [_scene(1, 10, "一つ目"), _scene(2, 13, "二つ目")]
    segs = segments(scenes, 6, 1)
    assert segs == [Segment(4, 14)]
    got = place_comments([("a", segs[0])], scenes, 6, 1)
    assert [(c.no, c.start, c.end) for c in got] == [(1, 0, 7), (2, 7, 10)]
    # 笛の秒がある得点は、笛の後まで出す
    late = [_scene(1, 10, "一つ目", whistle=11.5), _scene(2, 13, "二つ目")]
    got = place_comments([("a", segments(late, 6, 1)[0])], late, 6, 1)
    assert [(c.start, c.end) for c in got] == [(0, 8.5), (8.5, 10)]


def test_comments_follow_the_match_of_each_segment():
    # 試合をまたぐ一覧では、同じ秒の場面が別の試合にもある。一言は自分の試合の区間に出す
    scenes = [_scene(1, 10, "試合 a", vid="a"), _scene(1, 10, "試合 b", vid="b")]
    plan = [("b", Segment(4, 11)), ("a", Segment(4, 11))]
    assert [(c.text, c.start, c.end) for c in place_comments(plan, scenes, 6, 1)] == \
        [("試合 b", 0, 6.5), ("試合 a", 7, 13.5)]


def test_long_comments_wrap_into_two_lines():
    assert wrap("キーパーの逆を突く", 20) == ["キーパーの逆を突く"]
    # 読点の後で折る（長さが近い所より優先）
    assert wrap("左45度から、ノーステップで打ち抜く", 16) == ["左45度から、", "ノーステップで打ち抜く"]
    # 切れ目が無ければ、2 行の長さが近い所
    assert wrap("あ" * 21, 20) == ["あ" * 10, "あ" * 11] or wrap("あ" * 21, 20) == ["あ" * 11, "あ" * 10]
    assert wrap("速攻 3 本目", 3) == ["速攻", "3 本目"]
    assert wrap("あ" * 41, 20) is None


def test_comments_are_narrow_only_where_a_card_shows():
    scenes = [_scene(1, 10, "一言"), _scene(2, 30, "一言")]
    plan = [("a", Segment(4, 11)), ("a", Segment(24, 31))]
    got = place_comments(plan, scenes, 6, 1, narrow={2})
    assert [c.width for c in got] == [20, 16]


def test_command_writes_two_line_comments(tiny_video, tmp_path):
    render([(tiny_video, Segment(1, 4))], tmp_path / "one.mp4", comments=[Comment("あ" * 10, 0, 2, 1)])
    render([(tiny_video, Segment(1, 4))], tmp_path / "two.mp4", comments=[Comment("あ" * 10, 0, 2, 1, 6.0)])
    plain = tmp_path / "plain.mp4"
    render([(tiny_video, Segment(1, 4))], plain)

    def rows(name):   # 帯のある行
        return (abs(_frame(tmp_path / name, 1) - _frame(plain, 1)).max(axis=2) > 60).any(axis=1).nonzero()[0]

    one, two = rows("one.mp4"), rows("two.mp4")
    assert abs(int(one.max()) - int(two.max())) <= 1          # 下端はそろう
    assert len(two) > len(one) * 1.4                           # 2 行ぶん上へ伸びる


def test_comment_problems():
    assert text_width("ナイスシュート") == 7 and text_width("7m") == 1 and text_width("左45度") == 3
    assert comment_problem(Comment("あ" * 20, 0, 7, 1)) is None
    assert comment_problem(Comment("あ" * 40, 0, 7, 1)) is None   # 2 行に折る
    assert "長すぎます" in comment_problem(Comment("あ" * 41, 0, 7, 1))
    # 選手の札が出る場面は、札を避けて 1 行が短い
    assert comment_problem(Comment("あ" * 32, 0, 7, 1, COMMENT_MAX_WIDTH_WITH_CARD)) is None
    assert "選手の札が出る場面では、1 行 16 字・2 行まで" in comment_problem(Comment("あ" * 33, 0, 7, 1, COMMENT_MAX_WIDTH_WITH_CARD))
    assert "改行" in comment_problem(Comment("一行目\n二行目", 0, 7, 1))
    assert "出す間が 0.5 秒" in comment_problem(Comment("短い", 3, 3.5, 1))
    # 1 秒 4 字より速く読ませる一言は、止めずに注意だけ
    assert comment_is_rushed(Comment("あ" * 20, 0, 4, 1)) and not comment_is_rushed(Comment("あ" * 20, 0, 5, 1))


def test_command_draws_comments_after_joining(tmp_path):
    # 一言は、つないだ後の映像に載せる。filter にはパスも一言も書かない（ファイルで渡す）
    text = comment_filters([Comment("一つ目: 100%", 0, 1.5, 1), Comment("二つ目", 2, 4.5, 2)], 1080, "font.otf")
    common = "drawtext=fontfile=font.otf:expansion=none:fontsize=58:fontcolor=white:box=1:y='950-(text_h-line_h)':y_align=font"
    # 左下の半透明の帯と、その左端の色の線。0.2 秒で薄く出て、薄く消える
    show = [":alpha='if(lt(t,0.200),(t-0.000)/0.200,if(gt(t,1.300),(1.500-t)/0.200,1))':enable='between(t,0.000,1.500)'",
            ":alpha='if(lt(t,2.200),(t-2.000)/0.200,if(gt(t,4.300),(4.500-t)/0.200,1))':enable='between(t,2.000,4.500)'"]
    assert text.split(",drawtext=") == [x.removeprefix("drawtext=") if n else x for n, x in enumerate([
        f"{common}:textfile=comment0.txt:boxcolor=black@0.8:boxborderw=22|44:x=94{show[0]}",
        f"{common}:textfile=accent1.txt:boxcolor=0xFFD400:boxborderw=22|0:boxw=10:x=40{show[0]}",
        f"{common}:textfile=comment1.txt:boxcolor=black@0.8:boxborderw=22|44:x=94{show[1]}",
        f"{common}:textfile=accent1.txt:boxcolor=0xFFD400:boxborderw=22|0:boxw=10:x=40{show[1]}",
    ])]
    # 映像の高さに合わせて、字と帯の大きさを変える
    assert ":fontsize=39:" in comment_filters([Comment("一言", 0, 2, 1)], 720, "font.otf")
    segs = _same(tmp_path / "in.mp4", [Segment(1, 3), Segment(10, 13)])
    flt = command(segs, tmp_path / "out.mp4", False, "ffmpeg", text=text)
    flt = flt[flt.index("-filter_complex") + 1]
    assert flt == f"[0:v:0][1:v:0]xfade=transition=fade:duration=0.500:offset=1.500[j];[j]{text}[v]"
    one = command(segs[:1], tmp_path / "out.mp4", False, "ffmpeg", text=text)
    assert f"[0:v:0]concat=n=1:v=1:a=0[j];[j]{text}[v]" in one


def test_font_ships_with_its_license():
    # 同梱のフォントは SIL OFL 1.1。ライセンス文を一緒に配る決まり
    assert FONT.is_file()
    assert "SIL Open Font License" in (FONT.parent / "OFL.txt").read_text(encoding="utf-8")


def _frame(video, seconds):
    import cv2

    cap = cv2.VideoCapture(str(video))
    cap.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000)
    ok, frame = cap.read()
    cap.release()
    assert ok
    return frame.astype(int)


def test_render_draws_the_comment_only_in_its_time(tiny_video, tmp_path):
    # 置き場に空白や ' : が入っていても書き出せる（filter にパスを書かない）
    out = tmp_path / "it's a: dir"
    segs = [(tiny_video, Segment(1, 5))]
    render(segs, out / "plain.mp4")
    render(segs, out / "said.mp4", comments=[Comment("ナイス: 100%'", 0, 2, 1)])
    assert probe(out / "said.mp4").seconds == pytest.approx(probe(out / "plain.mp4").seconds, abs=0.05)

    def changed(seconds):
        a, b = _frame(out / "plain.mp4", seconds), _frame(out / "said.mp4", seconds)
        return abs(a - b).max(axis=2) > 60

    during, after = changed(1), changed(3)
    assert after.sum() == 0
    # 帯は画面の左下にだけ出る
    h, w = during.shape
    assert during[int(h * 0.8):, : w // 2].sum() > 20
    assert during[: int(h * 0.75)].sum() == 0


def test_render_stops_without_the_font(tiny_video, tmp_path):
    with pytest.raises(SystemExit, match="フォントのファイルを開けません"):
        render([(tiny_video, Segment(1, 3))], tmp_path / "out.mp4", comments=[Comment("一言", 0, 2, 1)],
               font=tmp_path / "none.otf")
