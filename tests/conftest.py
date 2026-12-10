"""テストの試合と動画。どちらも作り物で、ネットワークにも手元の配信にも触れない。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

VIDEO_ID = "abcdefghijk"


def _anchor(video: float, end: float | None = None) -> dict:
    return {
        "kind": "videoClock",
        "matchClock": None,
        "videoClock": {"elapsedSeconds": video},
        "endMatchElapsedSeconds": None,
        "endVideoElapsedSeconds": end,
    }


def _goal(video: float, team: str, player: str | None) -> dict:
    return {"payload": {"kind": "play", "control": None, "play": {
        "kind": "goal", "teamKey": team, "playerKey": player, "relatedPlayerKey": None,
        "note": None, "title": None, "anchor": _anchor(video)}}}


def _control(kind: str, video: float, end: float) -> dict:
    control = {"kind": kind, "anchor": _anchor(video, end), "phaseStart": None, "stoppage": None}
    if kind == "phaseStart":
        control["phaseStart"] = {"kind": "regular"}
    else:
        control["stoppage"] = {"stoppageKind": "timeout", "note": None}
    return {"payload": {"kind": "control", "play": None, "control": control}}


def make_match() -> dict:
    """前半は動画 100〜1900 秒・後半は 2500〜4400 秒。前半 600〜660 秒にタイムアウト。

    得点は動画の秒の順に並んでいない（書き出し側が順を保証しないので、読む側で並べる）。
    """
    facts = [
        _control("phaseStart", 100, 1900),
        _control("phaseStart", 2500, 4400),
        _control("stoppage", 600, 660),
        _goal(700, "away", "a9"),
        _goal(200, "home", "h7"),
        _goal(2600, "home", "h17"),
        _goal(2610, "home", None),
        {"payload": {"kind": "play", "control": None, "play": {
            "kind": "shotMissed", "teamKey": "home", "playerKey": "h7", "relatedPlayerKey": None,
            "note": None, "title": None, "anchor": _anchor(300)}}},
    ]
    return {
        "schemaVersion": 2,
        "match": {
            "date": "2026-12-13T00:00:00Z",
            "displayName": "ホーム vs アウェイ",
            "configuration": {"kind": "video", "video": {"source": {"provider": "youtube", "externalID": VIDEO_ID}}},
        },
        "teams": {
            "home": {"key": "home", "name": "ホーム", "players": [
                {"key": "h7", "name": "山田 太郎", "jerseyNumber": 7},
                {"key": "h17", "name": "古屋 一郎", "jerseyNumber": 17},
            ]},
            "away": {"key": "away", "name": "アウェイ", "players": [
                {"key": "a9", "name": "鈴木 次郎", "jerseyNumber": 9},
            ]},
        },
        "facts": facts,
    }


def set_whistle(match: dict, goal_video: float, whistle: float) -> dict:
    """動画の秒が goal_video の得点に、審判の得点の笛の秒を付ける。"""
    for f in match["facts"]:
        p = f["payload"]
        if p["kind"] == "play" and p["play"]["kind"] == "goal" \
                and p["play"]["anchor"]["videoClock"]["elapsedSeconds"] == goal_video:
            p["play"]["whistleVideoElapsedSeconds"] = whistle
            return match
    raise AssertionError(f"{goal_video} 秒の得点がありません")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """配信の試合データを取りに行かない（--scenes の一覧からも試合を引くので、引く口を差し替え忘れると外へ出る）。"""
    import urllib.request

    def refuse(*args, **kwargs):
        raise AssertionError("テストからネットワークに出ようとしました。matchdata.find_by_videos を差し替えてください")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture
def match() -> dict:
    return make_match()


@pytest.fixture
def match_file(tmp_path: Path, match: dict) -> Path:
    p = tmp_path / "match.json"
    p.write_text(json.dumps(match, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.fixture(scope="session")
def tiny_video(tmp_path_factory) -> Path:
    """長さ 40 秒・音声つきの小さな動画（ffmpeg の試験信号）。"""
    import imageio_ffmpeg

    out = tmp_path_factory.mktemp("video") / "match.mp4"
    subprocess.run([
        imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=40:size=160x90:rate=10",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=40",
        "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(out),
    ], check=True)
    return out
