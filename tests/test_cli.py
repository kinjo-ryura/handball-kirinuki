"""コマンドを通しで回す。動画は 40 秒の試験信号なので、得点を動画の頭に寄せた試合を使う。"""

import dataclasses
import json

import pytest

from kirinuki import cli
from kirinuki.cut import probe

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
    # 投稿の文のファイルは作らない（handball-project#882）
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
    # 書き出す前に、書き出し済みの分にこの 1 本を足した合計を見せる（handball-project#882）
    _recorded(tmp_path, 100)
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "同じ試合の合計: 書き出し済み 100 秒＋この 7 秒＝107 秒（上限 600 秒）" in out
    # 書き出す前にも、投稿に入れるものを見られる
    assert "#ハンド日本選手権2026" in out and f"watch?v={VIDEO_ID}&t=4s" in out


def test_cut_dry_run_without_video(short_match, tmp_path, capsys):
    # 試合データのある試合は、動画を用意する前に長さを確かめられる（handball-project#882）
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
    monkeypatch.setattr(cli.matchdata, "find_by_video", lambda vid: None)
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


def test_cut_from_scenes_file_warns(tiny_video, short_match, tmp_path, capsys):
    scenes = tmp_path / "s.csv"
    cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match), "--out", str(scenes)])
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

    monkeypatch.setattr(cli.matchdata, "find_by_video", lambda vid: None)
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
    assert len(rows) == 4 and all(r.endswith(",score-display") for r in rows[1:])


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
