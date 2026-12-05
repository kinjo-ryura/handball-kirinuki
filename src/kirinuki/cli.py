"""kirinuki のコマンド。

  kirinuki scenes --youtube URL            得点の場面の一覧を出す
  kirinuki cut 動画.mp4 --youtube URL ...   選んだ場面を切ってつなぎ、投稿の文を書く
  kirinuki ledger --youtube URL            同じ試合から書き出した長さの合計を見る・外す
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import caption, matchdata, rules as rules_mod
from .cut import probe, render, segments, total_seconds
from .scenes import Scene, read_scenes, write_scenes
from .select import Filter, apply
from .youtube import video_id

DEFAULT_RULES = "nihon-senshuken-2026"
DEFAULT_LEDGER = Path.home() / ".kirinuki" / "ledger.json"


def _load_scenes(args) -> tuple[str, list[Scene], dict | None]:
    """場面を取る。--scenes があればそのファイル（試合は None）、なければ配信の試合データ。"""
    vid = video_id(args.youtube)
    if getattr(args, "scenes", None):
        return vid, read_scenes(Path(args.scenes)), None
    if args.match:
        match = matchdata.load_match(args.match)
        if matchdata.video_id_of(match) != vid:
            raise SystemExit(f"試合 {args.match} の動画は {matchdata.video_id_of(match)} で、--youtube の {vid} と違います")
    else:
        found = matchdata.find_by_video(vid)
        if found is None:
            raise SystemExit(
                f"動画 {vid} の試合は配信されている試合データにありません。\n"
                "配信されるのを待つか、得点の秒を書いた一覧を --scenes で渡してください。"
            )
        _, match = found
    return vid, matchdata.scenes_from_match(match), match


def _print_table(scenes: list[Scene]) -> None:
    for s in scenes:
        half = {1: "前半", 2: "後半"}.get(s.half, "")
        who = f"{s.jersey} {s.scorer}" if s.scorer and s.jersey is not None else (s.scorer or "")
        print(f"{s.no:>3}  {s.video_time:>8}  {half} {s.match_time:>5}  {s.score:>5}  {s.team}  {who}")


def cmd_scenes(args) -> int:
    vid, scenes, match = _load_scenes(args)
    if match is not None:
        home, away = matchdata.team_names(match)
        print(f"{home} vs {away}（動画 {vid}・得点 {len(scenes)} 本）")
    _print_table(scenes)
    if args.out:
        write_scenes(Path(args.out), scenes)
        print(f"\n一覧を書きました: {args.out}")
    return 0


def _filter_of(args) -> Filter:
    return Filter(pick=args.pick, team=args.team, player=args.player, jersey=args.jersey,
                  half=args.half, from_time=args.from_time, to_time=args.to_time)


def cmd_cut(args) -> int:
    rules = rules_mod.load(args.rules)
    vid, scenes, match = _load_scenes(args)
    if vid in rules.excluded_videos:
        raise SystemExit(f"この試合は切り抜きの対象外です（{rules.excluded_videos[vid]}）。")
    if match is None:
        print(f"注意: 一覧から切るときは、{rules.title}の試合かどうかを確かめられません。", file=sys.stderr)
    else:
        played = matchdata.match_date(match)
        if played is not None and not rules.covers_match(played):
            raise SystemExit(
                f"この試合（{played}）は{rules.title}の試合ではありません。"
                f"切り抜けるのは {rules.match_start}〜{rules.match_end} の試合だけです。"
            )
    f = _filter_of(args)
    if f.is_empty():
        raise SystemExit("場面を選んでください（--pick / --team / --player / --jersey / --half / --from / --to）。")
    chosen = apply(scenes, f)
    if not chosen:
        raise SystemExit("条件に合う場面がありません。kirinuki scenes で一覧を見てください。")

    video = Path(args.video)
    info = probe(video)
    segs = segments(chosen, args.before, args.after, info.seconds)
    total = total_seconds(segs)
    if total > rules.max_clip_seconds:
        raise SystemExit(
            f"{len(chosen)} 場面で {total:.0f} 秒になり、1 本の上限 {rules.max_clip_seconds:.0f} 秒を超えます。"
            f"場面を減らすか、--before / --after を短くしてください。"
        )
    out = Path(args.out)
    ledger = rules_mod.Ledger(Path(args.ledger))
    already = ledger.total(vid, except_output=str(out.resolve()))
    if already + total > rules.max_match_seconds:
        raise SystemExit(
            f"同じ試合から書き出した合計が {already:.0f} 秒あり、この {total:.0f} 秒を足すと上限 "
            f"{rules.max_match_seconds:.0f} 秒を超えます。投稿しなかった切り抜きは kirinuki ledger --forget で外せます。"
        )
    if not rules.in_period(rules_mod.today_jst()):
        print(f"注意: 今日は切り抜きを投稿できる期間（{rules.period_start}〜{rules.period_end}）の外です。", file=sys.stderr)

    print(f"{len(chosen)} 場面・{len(segs)} 区間・{total:.0f} 秒")
    if args.dry_run:
        for seg in segs:
            print(f"  {seg.start:.1f}〜{seg.end:.1f} 秒")
        return 0
    render(video, segs, out, mute=args.mute)
    ledger.record(vid, str(out.resolve()), total)

    home, away = matchdata.team_names(match) if match is not None else (None, None)
    txt = out.with_suffix(".txt")
    txt.write_text(caption.text(rules, vid, home, away, chosen, segs) + "\n---\n" +
                   caption.notes(rules, total, ledger.total(vid)), encoding="utf-8")
    print(f"書き出しました: {out}\n投稿の文: {txt}")
    return 0


def cmd_ledger(args) -> int:
    vid = video_id(args.youtube)
    ledger = rules_mod.Ledger(Path(args.ledger))
    if args.forget:
        name = str(Path(args.forget).resolve())
        if not ledger.forget(vid, name):
            raise SystemExit(f"記録にありません: {args.forget}")
        print(f"外しました: {args.forget}")
    for name, sec in ledger.clips(vid).items():
        print(f"{sec:>6.0f} 秒  {name}")
    print(f"合計 {ledger.total(vid):.0f} 秒")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kirinuki", description="ハンドボールの試合配信から、得点の場面の切り抜きを作る")
    sub = p.add_subparsers(dest="command", required=True)

    def source(sp):
        sp.add_argument("--youtube", required=True, help="配信の URL か動画 ID")
        sp.add_argument("--match", help="試合データのファイルか slug（省略すると配信の試合データから動画 ID で探す）")

    sp = sub.add_parser("scenes", help="得点の場面の一覧を出す")
    source(sp)
    sp.add_argument("--out", help="一覧を CSV で書く")
    sp.set_defaults(func=cmd_scenes)

    sp = sub.add_parser("cut", help="選んだ場面を切ってつなぐ")
    sp.add_argument("video", help="手元の配信の動画ファイル")
    source(sp)
    sp.add_argument("--scenes", help="場面の一覧（CSV）。省略すると試合データから取る")
    sp.add_argument("--out", required=True, help="書き出す動画（.mp4）。横に投稿の文（.txt）も書く")
    sp.add_argument("--pick", help="一覧の番号（例 1,3,5-9）")
    sp.add_argument("--team", help="チーム名の一部")
    sp.add_argument("--player", help="得点者の名前の一部")
    sp.add_argument("--jersey", type=int, help="得点者の背番号")
    sp.add_argument("--half", type=int, choices=[1, 2], help="前半 1 / 後半 2")
    sp.add_argument("--from", dest="from_time", help="試合時計 mm:ss から（後半は 30:00〜）")
    sp.add_argument("--to", dest="to_time", help="試合時計 mm:ss まで")
    sp.add_argument("--before", type=float, default=8.0, help="得点の何秒前から（既定 8）")
    sp.add_argument("--after", type=float, default=5.0, help="得点の何秒後まで（既定 5）")
    sp.add_argument("--mute", action="store_true", help="試合の音声を消す")
    sp.add_argument("--rules", default=DEFAULT_RULES, help=f"大会の決まり（既定 {DEFAULT_RULES}）")
    sp.add_argument("--ledger", default=str(DEFAULT_LEDGER), help=argparse.SUPPRESS)
    sp.add_argument("--dry-run", action="store_true", help="書き出さずに区間と長さだけ見る")
    sp.set_defaults(func=cmd_cut)

    sp = sub.add_parser("ledger", help="同じ試合から書き出した長さの合計を見る")
    sp.add_argument("--youtube", required=True, help="配信の URL か動画 ID")
    sp.add_argument("--forget", help="投稿しなかった切り抜き（書き出した .mp4 のパス）を合計から外す")
    sp.add_argument("--ledger", default=str(DEFAULT_LEDGER), help=argparse.SUPPRESS)
    sp.set_defaults(func=cmd_ledger)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
