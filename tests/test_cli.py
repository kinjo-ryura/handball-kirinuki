"""コマンドを通しで回す。動画は 40 秒の試験信号なので、得点を動画の頭に寄せた試合を使う。"""

import copy
import dataclasses
import json

import pytest

from kirinuki import cli
from kirinuki.cut import probe
from kirinuki.scenes import write_scenes

from conftest import VIDEO_ID, make_match, set_whistle


@pytest.fixture
def short_match(tmp_path):
    m = make_match()
    # 前半 0〜40 秒、得点を 10・14・30 秒へ
    times = iter([10, 14, 30, 32])
    for f in m["facts"]:
        p = f["payload"]
        if p["kind"] == "control" and p["control"]["kind"] == "phaseStart":
            p["control"]["anchor"]["videoClock"]["elapsedSeconds"] = 0
            p["control"]["anchor"]["endVideoElapsedSeconds"] = 40
        elif p["kind"] == "control":
            p["control"]["anchor"]["videoClock"]["elapsedSeconds"] = 50
            p["control"]["anchor"]["endVideoElapsedSeconds"] = 60
        elif p["play"]["kind"] == "goal":
            p["play"]["anchor"]["videoClock"]["elapsedSeconds"] = next(times)
    path = tmp_path / "match.json"
    path.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    return path


def _recorded(tmp_path, seconds):
    """同じ試合からほかの切り抜きを seconds 秒書き出した記録を置く。"""
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / f"{VIDEO_ID}.json").write_text(
        json.dumps({VIDEO_ID: {"/elsewhere.mp4": seconds}}), encoding="utf-8")


def _cut(tiny_video, short_match, tmp_path, *extra):
    return cli.main(["cut", str(tiny_video), "--youtube", VIDEO_ID, "--match", str(short_match),
                     "--ledger", str(tmp_path / "ledger"), "--out", str(tmp_path / "out.mp4"), *extra])


def test_scenes_prints_and_writes(short_match, tmp_path, capsys):
    out = tmp_path / "s.csv"
    assert cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match), "--out", str(out)]) == 0
    got = capsys.readouterr()
    assert "ホーム vs アウェイ" in got.out and "得点 4 本" in got.out
    assert "注意" not in got.err
    assert out.read_text(encoding="utf-8").count("\n") == 5


def test_cut_writes_video_and_shows_post_lines(tiny_video, short_match, tmp_path, capsys):
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1,3", "--before", "2", "--after", "1") == 0
    info = probe(tmp_path / "out.mp4")
    assert info.has_audio
    assert info.seconds == pytest.approx(5.5, abs=0.3)  # 3 秒 × 2 区間 − つなぎ目で重ねた 0.5 秒
    out = capsys.readouterr().out
    assert "つなぎ目 1 か所で前後の場面を 0.5 秒ずつ重ねます" in out
    assert "#ハンド日本選手権2026\n切り抜き元：日本ハンドボール協会公式配信\n" in out
    assert f"watch?v={VIDEO_ID}&t=8s" in out
    # 投稿の文のファイルは作らない
    assert not (tmp_path / "out.txt").exists()
    ledger = json.loads((tmp_path / "ledger" / f"{VIDEO_ID}.json").read_text(encoding="utf-8"))
    assert list(ledger[VIDEO_ID].values()) == [5.5]  # 記録するのも書き出した 1 本の長さ


def test_cut_without_fade(tiny_video, short_match, tmp_path, capsys):
    # --fade 0 なら重ねずに切り替える。長さは区間の合計のまま（handball-project#895）
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1,3", "--before", "2", "--after", "1", "--fade", "0") == 0
    assert probe(tmp_path / "out.mp4").seconds == pytest.approx(6, abs=0.3)
    assert "つなぎ目" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--fade", "-1")


def test_cut_mute(tiny_video, short_match, tmp_path):
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--mute") == 0
    assert not probe(tmp_path / "out.mp4").has_audio


def test_cut_dry_run_writes_nothing(tiny_video, short_match, tmp_path, capsys):
    assert _cut(tiny_video, short_match, tmp_path, "--half", "1", "--dry-run") == 0
    assert "4 場面" in capsys.readouterr().out
    assert not (tmp_path / "out.mp4").exists() and not (tmp_path / "ledger").exists()


def test_cut_dry_run_shows_match_total(tiny_video, short_match, tmp_path, capsys):
    # 書き出す前に、書き出し済みの分にこの 1 本を足した合計を見せる
    _recorded(tmp_path, 100)
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "同じ試合の合計: 書き出し済み 100 秒＋この 7 秒＝107 秒（上限 600 秒）" in out
    # 書き出す前にも、投稿に入れるものを見られる
    assert "#ハンド日本選手権2026" in out and f"watch?v={VIDEO_ID}&t=4s" in out


def test_cut_dry_run_without_video(short_match, tmp_path, capsys):
    # 試合データのある試合は、動画を用意する前に長さを確かめられる
    assert cli.main(["cut", "--youtube", VIDEO_ID, "--match", str(short_match), "--ledger", str(tmp_path / "ledger"),
                     "--out", str(tmp_path / "out.mp4"), "--pick", "1,3", "--before", "2.25", "--dry-run"]) == 0
    assert "2 場面・2 区間・6 秒" in capsys.readouterr().out  # 3.25 秒 × 2 区間 − つなぎ目で重ねた 0.5 秒


def test_cut_dry_run_reaches_the_whistle(short_match, tmp_path, capsys):
    # 笛の秒がある得点は、笛の後まで流す。どれだけ流すかは --after-whistle で選べる（handball-project#891）
    m = json.loads(short_match.read_text(encoding="utf-8"))
    short_match.write_text(json.dumps(set_whistle(m, 10, 11.5), ensure_ascii=False), encoding="utf-8")

    def dry(*extra):
        assert cli.main(["cut", "--youtube", VIDEO_ID, "--match", str(short_match), "--ledger", str(tmp_path / "ledger"),
                         "--out", str(tmp_path / "out.mp4"), "--pick", "1", "--before", "2", "--dry-run", *extra]) == 0
        return capsys.readouterr().out

    assert "8.0〜12.5 秒" in dry()  # 既定は笛の 1 秒後まで
    assert "8.0〜12.0 秒" in dry("--after-whistle", "0.5")
    assert "8.0〜11.5 秒" in dry("--after-whistle", "0")


def test_cut_needs_the_video_to_write(short_match, tmp_path):
    with pytest.raises(SystemExit, match="--dry-run なら省けます"):
        cli.main(["cut", "--youtube", VIDEO_ID, "--match", str(short_match), "--out", str(tmp_path / "out.mp4"),
                  "--pick", "1"])


def test_cut_needs_a_choice(tiny_video, short_match, tmp_path):
    with pytest.raises(SystemExit, match="場面を選んでください"):
        _cut(tiny_video, short_match, tmp_path)


def test_cut_stops_over_clip_limit(tiny_video, short_match, tmp_path, monkeypatch):
    # 試験の動画は 40 秒しかないので、上限のほうを 5 秒に下げて確かめる
    real = cli.rules_mod.load
    monkeypatch.setattr(cli.rules_mod, "load", lambda rid: dataclasses.replace(real(rid), max_clip_seconds=5))
    with pytest.raises(SystemExit, match="1 本の上限"):
        _cut(tiny_video, short_match, tmp_path, "--pick", "1")
    assert not (tmp_path / "out.mp4").exists()


def test_cut_stops_over_match_limit(tiny_video, short_match, tmp_path):
    _recorded(tmp_path, 598)
    with pytest.raises(SystemExit, match="同じ試合から書き出した合計"):
        _cut(tiny_video, short_match, tmp_path, "--pick", "1")


def test_cut_rejects_other_video(tiny_video, short_match, tmp_path):
    with pytest.raises(SystemExit, match="違います"):
        cli.main(["cut", str(tiny_video), "--youtube", "zzzzzzzzzzz", "--match", str(short_match),
                  "--pick", "1", "--out", str(tmp_path / "o.mp4")])


def test_video_reaches_the_last_goal(tiny_video, short_match, capsys):
    # 動画を確かめる口。前はエージェントが ffprobe（入っていない）で止まり、手で長さを測っていた（handball-project#889）
    assert cli.main(["video", str(tiny_video), "--youtube", VIDEO_ID, "--match", str(short_match)]) == 0
    out = capsys.readouterr().out
    assert "長さ 0:00:40・映像 160x90・音声あり" in out
    assert "最後の得点（配信の 0:00:32）まで入っています" in out


def test_video_stops_short_of_the_last_goal(tiny_video, short_match, capsys):
    m = json.loads(short_match.read_text(encoding="utf-8"))
    m["facts"][3]["payload"]["play"]["anchor"]["videoClock"]["elapsedSeconds"] = 45  # 40 秒の動画の外
    short_match.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit, match="最後の得点は配信の 0:00:45 ですが、この動画は 0:00:40 しかありません"):
        cli.main(["video", str(tiny_video), "--youtube", VIDEO_ID, "--match", str(short_match)])
    assert "長さ 0:00:40" in capsys.readouterr().out


def test_video_without_match_data(tiny_video, capsys, monkeypatch):
    monkeypatch.setattr(cli.matchdata, "find_by_videos", lambda vids: {})
    assert cli.main(["video", str(tiny_video), "--youtube", VIDEO_ID]) == 0
    got = capsys.readouterr()
    assert "長さ 0:00:40" in got.out and "確かめられません" in got.err


def test_ledger_forget(tiny_video, short_match, tmp_path, capsys):
    _cut(tiny_video, short_match, tmp_path, "--pick", "1")
    led = ["ledger", "--youtube", VIDEO_ID, "--ledger", str(tmp_path / "ledger")]
    assert cli.main([*led, "--forget", str(tmp_path / "out.mp4")]) == 0
    assert "合計 0 秒" in capsys.readouterr().out


def test_cut_refuses_other_tournament(tiny_video, tmp_path, short_match):
    # 前の年の同じ大会は同じ配信元・同じ見た目なので、日付で止める
    m = json.loads(short_match.read_text(encoding="utf-8"))
    m["match"]["date"] = "2025-12-21T00:00:00Z"
    short_match.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit, match="試合ではありません"):
        _cut(tiny_video, short_match, tmp_path, "--pick", "1")
    assert not (tmp_path / "out.mp4").exists()


def test_scenes_warns_other_tournament(short_match, capsys):
    # 場面を選び動画を用意してから切る段で止まらないよう、一覧の段で知らせる（一覧は出す）
    m = json.loads(short_match.read_text(encoding="utf-8"))
    m["match"]["date"] = "2025-12-21T00:00:00Z"
    short_match.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match)]) == 0
    got = capsys.readouterr()
    assert "得点 4 本" in got.out
    assert "試合ではありません" in got.err and "書き出す段で止まります" in got.err


def _exclude(monkeypatch):
    real = cli.rules_mod.load
    monkeypatch.setattr(cli.rules_mod, "load",
                        lambda rid: dataclasses.replace(real(rid), excluded_videos={VIDEO_ID: "テストの理由"}))


def test_scenes_warns_excluded_video(short_match, capsys, monkeypatch):
    _exclude(monkeypatch)
    assert cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match)]) == 0
    assert "対象外です（テストの理由）" in capsys.readouterr().err


def test_cut_refuses_excluded_video(tiny_video, short_match, tmp_path, monkeypatch):
    _exclude(monkeypatch)
    with pytest.raises(SystemExit, match="対象外です"):
        _cut(tiny_video, short_match, tmp_path, "--pick", "1")
    assert not (tmp_path / "out.mp4").exists()


def test_cut_from_scenes_file_warns(tiny_video, short_match, tmp_path, capsys, monkeypatch):
    scenes = tmp_path / "s.csv"
    cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match), "--out", str(scenes)])
    monkeypatch.setattr(cli.matchdata, "find_by_videos", lambda vids: {})
    assert cli.main(["cut", str(tiny_video), "--youtube", VIDEO_ID, "--scenes", str(scenes), "--pick", "1",
                     "--ledger", str(tmp_path / "ledger"), "--out", str(tmp_path / "out.mp4")]) == 0
    assert "確かめられません" in capsys.readouterr().err


# ---- 試合データの無い試合（画面のスコア表示から拾う） ------------------------------------------------

@pytest.fixture(scope="module")
def screen_video(tmp_path_factory):
    from drawing import SPLIT, score_video

    path = tmp_path_factory.mktemp("screen") / "s.mp4"
    return score_video(path, SPLIT, [(0, 0, 0), (20, 1, 0), (48, 1, 1), (70, 2, 1)], 90)


@pytest.fixture
def no_match_data(monkeypatch):
    from drawing import SPLIT

    monkeypatch.setattr(cli.matchdata, "find_by_videos", lambda vids: {})
    monkeypatch.setattr(cli.scoreboard, "styles", lambda: [SPLIT])


def _screen(args, tmp_path):
    return cli.main([*args, "--youtube", VIDEO_ID, "--reads", str(tmp_path / "reads")])


def test_scenes_without_match_data_asks_for_the_video(no_match_data, tmp_path):
    with pytest.raises(SystemExit, match="--video"):
        _screen(["scenes"], tmp_path)


def test_cut_dry_run_without_match_data_asks_for_the_video(no_match_data, tmp_path):
    # 画面から拾う試合は、--dry-run でも動画が要る
    with pytest.raises(SystemExit, match="--dry-run でも手元の配信の動画ファイルを渡して"):
        _screen(["cut", "--team", "青", "--out", str(tmp_path / "out.mp4"), "--dry-run"], tmp_path)


def test_scenes_from_the_screen(no_match_data, screen_video, tmp_path, capsys):
    out = tmp_path / "s.csv"
    assert _screen(["scenes", "--video", str(screen_video), "--left", "赤", "--right", "青", "--out", str(out)],
                   tmp_path) == 0
    got = capsys.readouterr()
    assert "得点者は分かりません" in got.err
    assert "1-0  赤" in got.out and "1-1  青" in got.out and "2-1  赤" in got.out
    rows = out.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 4 and all(r.endswith(f",score-display,{VIDEO_ID},") for r in rows[1:])  # 最後は空の comment の列


def test_cut_from_the_screen(no_match_data, screen_video, tmp_path, capsys):
    assert _screen(["cut", str(screen_video), "--team", "青", "--left", "赤", "--right", "青",
                    "--ledger", str(tmp_path / "ledger"), "--out", str(tmp_path / "out.mp4")], tmp_path) == 0
    got = capsys.readouterr()
    assert "確かめられません" in got.err
    # 右のチームの得点（1-1）だけを選べている
    assert "1 場面" in got.out and (tmp_path / "out.mp4").exists()


def test_cut_from_the_screen_has_no_scorer_or_clock(no_match_data, screen_video, tmp_path):
    with pytest.raises(SystemExit, match="得点者と試合時計がありません"):
        _screen(["cut", str(screen_video), "--half", "1", "--out", str(tmp_path / "out.mp4")], tmp_path)


def test_unknown_display_points_to_issues(no_match_data, tiny_video, tmp_path):
    with pytest.raises(SystemExit, match="handball-kirinuki/issues"):
        _screen(["scenes", "--video", str(tiny_video)], tmp_path)


# ---- 試合をまたいでつなぐ（--scenes の一覧の行ごとに試合を書く・handball-project#897） --------------------------

OTHER_ID = "-yxwvutsrqp"  # 動画 ID は - で始まることがある（--video=ID=ファイル で渡す）


@pytest.fixture
def two_matches(short_match, monkeypatch):
    """1 つ目は short_match、2 つ目は同じ形で配信とチームの違う試合。配信の試合データには両方がある。"""
    first = json.loads(short_match.read_text(encoding="utf-8"))
    second = copy.deepcopy(first)
    second["match"]["configuration"]["video"]["source"]["externalID"] = OTHER_ID
    second["teams"]["home"]["name"], second["teams"]["away"]["name"] = "北", "南"
    table = {VIDEO_ID: ("男子1回戦", first), OTHER_ID: ("男子2回戦", second)}

    def find(vids):
        return {v: cli.matchdata.Found(v, table[v][1], cli.matchdata.match_label(table[v][1], table[v][0]))
                for v in vids if v in table}

    monkeypatch.setattr(cli.matchdata, "find_by_videos", find)
    return first, second


def _list(tmp_path, *rows):
    """試合ごとの一覧から行を集めた 1 つの一覧。rows は (試合, 得点の番号)。"""
    path = tmp_path / "list.csv"
    write_scenes(path, [cli.matchdata.scenes_from_match(m)[no - 1] for m, no in rows])
    return path


def _cut_list(path, tmp_path, *extra):
    return cli.main(["cut", "--scenes", str(path), "--ledger", str(tmp_path / "ledger"),
                     "--out", str(tmp_path / "out.mp4"), "--before", "2", "--after", "1", *extra])


def test_cut_across_matches(two_matches, tiny_video, tmp_path, capsys):
    first, second = two_matches
    path = _list(tmp_path, (first, 1), (first, 2), (second, 3))  # 10・14 秒と、2 つ目の試合の 30 秒
    assert _cut_list(path, tmp_path, f"--video={VIDEO_ID}={tiny_video}", f"--video={OTHER_ID}={tiny_video}") == 0
    # 区間 3 秒 × 3 − つなぎ目 2 か所で重ねた 0.5 秒 × 2
    assert probe(tmp_path / "out.mp4").seconds == pytest.approx(8, abs=0.3)
    out = capsys.readouterr().out
    assert "2 試合・3 場面・3 区間・8 秒" in out
    # 投稿に入れるものは、試合ごとに名前と、その試合の最初の場面の URL
    assert out.endswith("#ハンド日本選手権2026\n切り抜き元：日本ハンドボール協会公式配信\n"
                        f"男子1回戦 ホームvsアウェイ\nhttps://www.youtube.com/watch?v={VIDEO_ID}&t=8s\n"
                        f"男子2回戦 北vs南\nhttps://www.youtube.com/watch?v={OTHER_ID}&t=28s\n")
    # 長さの記録は試合ごと。別の試合とのつなぎ目で重ねた 0.5 秒は、両方の試合に数える
    ledger = {vid: json.loads((tmp_path / "ledger" / f"{vid}.json").read_text(encoding="utf-8"))[vid]
              for vid in (VIDEO_ID, OTHER_ID)}
    assert [list(c.values()) for c in ledger.values()] == [[5.5], [3]]


def test_cut_across_matches_dry_run(two_matches, tmp_path, capsys):
    first, second = two_matches
    _recorded(tmp_path, 100)
    # 試合は一覧に出てくる順につなぐ
    assert _cut_list(_list(tmp_path, (second, 3), (first, 1)), tmp_path, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "  男子2回戦 北vs南（-yxwvutsrqp）: 書き出し済み 0 秒＋この 3 秒＝3 秒" in out
    assert "  男子1回戦 ホームvsアウェイ（abcdefghijk）: 書き出し済み 100 秒＋この 3 秒＝103 秒" in out
    assert out.index("北vs南（-yxwvutsrqp）  28.0〜31.0 秒") < out.index("ホームvsアウェイ（abcdefghijk）  8.0〜11.0 秒")


def test_cut_across_matches_checks_every_match(two_matches, tmp_path, monkeypatch):
    first, second = two_matches
    second["match"]["date"] = "2025-12-21T00:00:00Z"
    path = _list(tmp_path, (first, 1), (second, 3))
    with pytest.raises(SystemExit, match="男子2回戦 北vs南（-yxwvutsrqp）: この試合（2025-12-21）は"):
        _cut_list(path, tmp_path, "--dry-run")
    second["match"]["date"] = first["match"]["date"]
    real = cli.rules_mod.load
    monkeypatch.setattr(cli.rules_mod, "load",
                        lambda rid: dataclasses.replace(real(rid), excluded_videos={OTHER_ID: "テストの理由"}))
    with pytest.raises(SystemExit, match="北vs南（-yxwvutsrqp）: この試合は切り抜きの対象外です（テストの理由）"):
        _cut_list(path, tmp_path, "--dry-run")


def test_cut_across_matches_limits_each_match(two_matches, tmp_path):
    first, second = two_matches
    (tmp_path / "ledger").mkdir()
    (tmp_path / "ledger" / f"{OTHER_ID}.json").write_text(json.dumps({OTHER_ID: {"/elsewhere.mp4": 598}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="男子2回戦 北vs南（-yxwvutsrqp）から書き出した合計が 598 秒あり"):
        _cut_list(_list(tmp_path, (first, 1), (second, 3)), tmp_path, "--dry-run")


def test_cut_across_matches_needs_a_video_per_match(two_matches, tiny_video, tmp_path):
    first, second = two_matches
    path = _list(tmp_path, (first, 1), (second, 3))
    with pytest.raises(SystemExit, match=f"動画ファイルを渡していない試合があります（{OTHER_ID}）"):
        _cut_list(path, tmp_path, f"--video={VIDEO_ID}={tiny_video}")
    # どの試合の動画か分からないファイルは、試合をまたぐときは受けない
    with pytest.raises(SystemExit, match="試合ごとに渡してください"):
        _cut_list(path, tmp_path, str(tiny_video))
    with pytest.raises(SystemExit, match="場面がありません"):
        _cut_list(path, tmp_path, f"--video={VIDEO_ID}={tiny_video}", f"--video={OTHER_ID}={tiny_video}",
                  f"--video=aaaaaaaaaaa={tiny_video}")
    assert not (tmp_path / "out.mp4").exists()


def test_cut_across_matches_refuses_ambiguous_pick(two_matches, tmp_path, capsys):
    first, second = two_matches
    path = _list(tmp_path, (first, 1), (second, 1), (second, 3))
    with pytest.raises(SystemExit, match="番号 1 が 2 つ以上の試合にあり"):
        _cut_list(path, tmp_path, "--pick", "1", "--dry-run")
    assert _cut_list(path, tmp_path, "--pick", "3", "--dry-run") == 0  # 重ならない番号は選べる
    assert "1 場面" in capsys.readouterr().out


def test_cut_list_needs_the_match_of_each_row(two_matches, tmp_path):
    path = tmp_path / "list.csv"
    path.write_text("video_seconds\n10\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="どの配信の場面かが書かれていない行があります（番号 1）"):
        _cut_list(path, tmp_path, "--dry-run")
    # 動画 ID の無い行は --youtube の試合にする
    assert _cut_list(path, tmp_path, "--youtube", VIDEO_ID, "--dry-run") == 0
    first, second = two_matches
    with pytest.raises(SystemExit, match="--youtube（abcdefghijk）と違う配信の行があります（-yxwvutsrqp）"):
        _cut_list(_list(tmp_path, (first, 1), (second, 3)), tmp_path, "--youtube", VIDEO_ID, "--dry-run")


# ---- 場面ごとの一言（一覧の comment の列・handball-project#903） ----------------------------------------------


def _said(tmp_path, match, *rows):
    """rows は (得点の番号, 一言)。"""
    path = tmp_path / "list.csv"
    scenes = cli.matchdata.scenes_from_match(match)
    write_scenes(path, [dataclasses.replace(scenes[no - 1], comment=text) for no, text in rows])
    return path


def test_cut_shows_and_draws_comments(two_matches, tiny_video, tmp_path, capsys):
    first, _ = two_matches
    path = _said(tmp_path, first, (1, "左利きの速攻"), (3, None))
    assert _cut_list(path, tmp_path, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "一言 1 か所を、その場面の間だけ画面の左下に載せます" in out
    assert "  0.0〜2.5 秒: 左利きの速攻" in out  # 区間 8〜11 秒のうち、次の場面と重なる 0.5 秒の手前まで
    assert _cut_list(path, tmp_path, f"--video={VIDEO_ID}={tiny_video}") == 0
    assert probe(tmp_path / "out.mp4").seconds == pytest.approx(5.5, abs=0.3)


def test_cut_without_comments_says_nothing_about_them(two_matches, tmp_path, capsys):
    first, _ = two_matches
    assert _cut_list(_said(tmp_path, first, (1, None)), tmp_path, "--dry-run") == 0
    assert "一言" not in capsys.readouterr().out


def test_cut_stops_on_a_comment_that_does_not_fit(two_matches, tmp_path, capsys):
    first, _ = two_matches
    with pytest.raises(SystemExit, match="番号 1「" + "あ" * 21 + "」: 長すぎます"):
        _cut_list(_said(tmp_path, first, (1, "あ" * 21)), tmp_path, "--dry-run")
    # 読み切れる目安より長い一言は、止めずに注意だけ出す
    assert _cut_list(_said(tmp_path, first, (1, "あ" * 20)), tmp_path, "--dry-run") == 0
    assert "注意: 番号 1 の一言は、出す間 3.0 秒に対して長め" in capsys.readouterr().err


def test_cut_stops_without_the_font_file(two_matches, tmp_path):
    first, _ = two_matches
    with pytest.raises(SystemExit, match="フォントのファイルがありません"):
        _cut_list(_said(tmp_path, first, (1, "一言")), tmp_path, "--dry-run", "--font", str(tmp_path / "none.otf"))


# ---- 選手の札（--cards） ------------------------------------------------------------------------

def _card_png(tmp_path):
    import cv2
    import numpy as np

    img = np.zeros((306, 820, 4), np.uint8)
    img[120:296, 10:780] = (255, 0, 255, 255)
    cv2.imwrite(str(tmp_path / "card.png"), img)
    return tmp_path / "card.png"


def test_cut_overlays_the_card_of_the_scorer(tiny_video, short_match, tmp_path, capsys, monkeypatch):
    png = _card_png(tmp_path)
    asked = []

    def resolve(video, vid, match, wanted, cache_dir, progress=None):
        asked.append((vid, wanted, cache_dir))
        return {("home", 7): png}   # アウェイの 9 番の札は配信に出ていない

    monkeypatch.setattr(cli.cards_mod, "has_sightings", lambda cache_dir, vid: True)
    monkeypatch.setattr(cli.cards_mod, "resolve", resolve)
    # 得点 1（アウェイ 9 番）・2（ホーム 7 番）・4（得点者なし）
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1,2,4", "--cards", "--card-cache", str(tmp_path / "c")) == 0
    out = capsys.readouterr().out
    assert asked == [(VIDEO_ID, {("home", 7), ("away", 9)}, tmp_path / "c")]
    assert "選手の札 1 か所を、その選手の場面の間だけ画面の右下に重ねます（--cards）" in out
    assert "番号 1（9 鈴木 次郎）: 配信からこの選手の札を作れませんでした（札なし）" in out
    assert "番号 4（得点者が分からない）: 配信からこの選手の札を作れませんでした（札なし）" in out
    assert (tmp_path / "out.mp4").is_file()


def test_cut_dry_run_does_not_read_the_video_for_cards(tiny_video, short_match, tmp_path, capsys, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("--dry-run で配信を読みました")

    monkeypatch.setattr(cli.cards_mod, "resolve", refuse)
    cache = ["--cards", "--card-cache", str(tmp_path / "c")]
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--dry-run", *cache) == 0
    assert "札は書き出すときに配信の動画から読みます（初回は試合 1 本で数分）" in capsys.readouterr().out
    # 動画を渡さない --dry-run でも止まらない
    assert cli.main(["cut", "--youtube", VIDEO_ID, "--match", str(short_match), "--ledger", str(tmp_path / "ledger"),
                     "--out", str(tmp_path / "out.mp4"), "--pick", "1", "--dry-run", *cache]) == 0
    assert "札は書き出すときに配信の動画から読みます" in capsys.readouterr().out


def test_cut_without_cards_option_says_nothing_about_cards(tiny_video, short_match, tmp_path, capsys):
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--dry-run") == 0
    assert "札" not in capsys.readouterr().out


def test_cut_from_the_screen_has_no_cards(no_match_data, screen_video, tmp_path, capsys):
    assert _screen(["cut", str(screen_video), "--out", str(tmp_path / "out.mp4"), "--pick", "1", "--dry-run", "--cards",
                    "--card-cache", str(tmp_path / "c"), "--ledger", str(tmp_path / "ledger")], tmp_path) == 0
    assert "試合データの無い試合なので、どの選手の札かを確かめられません（札なし）" in capsys.readouterr().out
