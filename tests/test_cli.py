"""コマンドを通しで回す。動画は 40 秒の試験信号なので、得点を動画の頭に寄せた試合を使う。"""

import dataclasses
import json

import pytest

from kirinuki import cli
from kirinuki.cut import probe

from conftest import VIDEO_ID, make_match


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


def _cut(tiny_video, short_match, tmp_path, *extra):
    return cli.main(["cut", str(tiny_video), "--youtube", VIDEO_ID, "--match", str(short_match),
                     "--ledger", str(tmp_path / "ledger.json"), "--out", str(tmp_path / "out.mp4"), *extra])


def test_scenes_prints_and_writes(short_match, tmp_path, capsys):
    out = tmp_path / "s.csv"
    assert cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "ホーム vs アウェイ" in printed and "得点 4 本" in printed
    assert out.read_text(encoding="utf-8").count("\n") == 5


def test_cut_writes_video_and_caption(tiny_video, short_match, tmp_path):
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1,3", "--before", "2", "--after", "1") == 0
    info = probe(tmp_path / "out.mp4")
    assert info.has_audio
    assert info.seconds == pytest.approx(6, abs=0.3)  # 3 秒 × 2 区間
    txt = (tmp_path / "out.txt").read_text(encoding="utf-8")
    assert "#ハンド日本選手権2026" in txt and f"watch?v={VIDEO_ID}&t=8s" in txt
    ledger = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    assert list(ledger[VIDEO_ID].values()) == [6.0]


def test_cut_mute(tiny_video, short_match, tmp_path):
    assert _cut(tiny_video, short_match, tmp_path, "--pick", "1", "--mute") == 0
    assert not probe(tmp_path / "out.mp4").has_audio


def test_cut_dry_run_writes_nothing(tiny_video, short_match, tmp_path, capsys):
    assert _cut(tiny_video, short_match, tmp_path, "--half", "1", "--dry-run") == 0
    assert "4 場面" in capsys.readouterr().out
    assert not (tmp_path / "out.mp4").exists() and not (tmp_path / "ledger.json").exists()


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
    (tmp_path / "ledger.json").write_text(json.dumps({VIDEO_ID: {"/elsewhere.mp4": 598}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="同じ試合から書き出した合計"):
        _cut(tiny_video, short_match, tmp_path, "--pick", "1")


def test_cut_rejects_other_video(tiny_video, short_match, tmp_path):
    with pytest.raises(SystemExit, match="違います"):
        cli.main(["cut", str(tiny_video), "--youtube", "zzzzzzzzzzz", "--match", str(short_match),
                  "--pick", "1", "--out", str(tmp_path / "o.mp4")])


def test_ledger_forget(tiny_video, short_match, tmp_path, capsys):
    _cut(tiny_video, short_match, tmp_path, "--pick", "1")
    led = ["ledger", "--youtube", VIDEO_ID, "--ledger", str(tmp_path / "ledger.json")]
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


def test_cut_from_scenes_file_warns(tiny_video, short_match, tmp_path, capsys):
    scenes = tmp_path / "s.csv"
    cli.main(["scenes", "--youtube", VIDEO_ID, "--match", str(short_match), "--out", str(scenes)])
    assert cli.main(["cut", str(tiny_video), "--youtube", VIDEO_ID, "--scenes", str(scenes), "--pick", "1",
                     "--ledger", str(tmp_path / "ledger.json"), "--out", str(tmp_path / "out.mp4")]) == 0
    assert "確かめられません" in capsys.readouterr().err
