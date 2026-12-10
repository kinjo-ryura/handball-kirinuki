"""kirinuki のコマンド。

  kirinuki scenes --youtube URL            得点の場面の一覧を出す（試合データが無い試合は --video で画面から拾う）
  kirinuki cut 動画.mp4 --youtube URL ...   選んだ場面を切ってつなぎ、投稿に入れる決まった文を出す
  kirinuki video 動画.mp4 --youtube URL     手元の動画の長さ・大きさ・音声と、最後の得点まで入っているかを見る
  kirinuki ledger --youtube URL            同じ試合から書き出した長さの合計を見る・外す
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import caption, matchdata, rules as rules_mod, scoreboard
from .cut import AFTER_WHISTLE_SECONDS, FADE_SECONDS, fades, probe, render, segments, total_seconds
from .scenes import Scene, format_clock, read_scenes, write_scenes
from .select import Filter, apply
from .youtube import video_id

DEFAULT_RULES = "nihon-senshuken-2026"
DEFAULT_LEDGER = Path.home() / ".kirinuki" / "ledger"  # 試合ごとのファイル。前の ledger.json は最初に移す（handball-project#889）
DEFAULT_READS = Path.home() / ".kirinuki" / "reads"
ISSUES_URL = "https://github.com/kinjo-ryura/handball-kirinuki/issues"
SCREEN_ONLY = "画面のスコア表示から拾った場面には、得点者と試合時計がありません。--pick か --team で選んでください。"
SCREEN_HINT ="手元の動画を --video で渡すと、画面のスコア表示から得点の場面を拾います（得点者は出ません）。"


def _load_scenes(args, hint: str = SCREEN_HINT) -> tuple[str, list[Scene], dict | None]:
    """場面を取る。--scenes があればそのファイル、次に配信の試合データ、無ければ動画の画面のスコア表示。

    試合データから取ったときだけ 3 つ目に試合を返す（ほかは None）。
    """
    vid = video_id(args.youtube)
    if getattr(args, "scenes", None):
        return vid, read_scenes(Path(args.scenes)), None
    match = _match_of(args, vid)
    if match is not None:
        return vid, matchdata.scenes_from_match(match), match
    if not getattr(args, "video", None):
        raise SystemExit(f"動画 {vid} の試合は配信されている試合データにありません。\n{hint}")
    return vid, _from_screen(args, vid), None


def _match_of(args, vid: str) -> dict | None:
    """--match の試合か、配信の試合データから動画 ID で探した試合。無ければ None。"""
    if args.match:
        match = matchdata.load_match(args.match)
        if matchdata.video_id_of(match) != vid:
            raise SystemExit(f"試合 {args.match} の動画は {matchdata.video_id_of(match)} で、--youtube の {vid} と違います")
        return match
    found = matchdata.find_by_video(vid)
    return found[1] if found is not None else None


def _from_screen(args, vid: str) -> list[Scene]:
    print(f"動画 {vid} の試合は配信されている試合データにないので、画面のスコア表示から得点を拾います。", file=sys.stderr)

    shown = []

    def progress(done: float, total: float) -> None:
        shown.append(done)
        print(f"\r  スコア表示を読んでいます… {min(100, done / total * 100):3.0f}%", end="", file=sys.stderr, flush=True)

    try:
        scenes, style = scoreboard.read_video(
            Path(args.video), vid, args.left or "左", args.right or "右",
            style_id=args.style, cache_dir=Path(args.reads), progress=progress)
    except scoreboard.Unreadable as e:
        if shown:
            print(file=sys.stderr)
        why = (f"登録してある表示では、画面の {e.value:.0%} しか読めませんでした" if e.reason == "read-rate"
               else f"「{e.style.title}」として読みましたが、読みの {1 - e.value:.0%} がスコアの進み方と合いません。"
                    "表示の様式が違うか、1 本の動画に試合が 2 つ以上入っています")
        raise SystemExit(
            f"この配信のスコア表示は読めません（{why}）。\n"
            f"新しい表示の配信なら、kirinuki を新しくすると読めることがあります。読めないままなら {ISSUES_URL} で知らせてください。\n"
            "得点の秒を書いた一覧を --scenes で渡しても切り抜けます。"
        ) from None
    if shown:
        print(file=sys.stderr)
    print(f"スコア表示（{style.title}）から {len(scenes)} 本の得点を拾いました。"
          "得点者は分かりません。秒は数秒ずれることがあるので、切る前に --dry-run で区間を確かめてください。", file=sys.stderr)
    return scenes


def _print_table(scenes: list[Scene]) -> None:
    for s in scenes:
        half = {1: "前半", 2: "後半"}.get(s.half, "")
        who = f"{s.jersey} {s.scorer}" if s.scorer and s.jersey is not None else (s.scorer or "")
        print(f"{s.no:>3}  {s.video_time:>8}  {half} {s.match_time:>5}  {s.score:>5}  {s.team}  {who}")


def _unclippable(rules: rules_mod.Rules, vid: str, match: dict | None) -> str | None:
    """決まりの上でこの試合を切り抜けない理由。切り抜ける・試合データが無くて確かめられないときは None。"""
    if vid in rules.excluded_videos:
        return f"この試合は切り抜きの対象外です（{rules.excluded_videos[vid]}）。"
    if match is not None:
        played = matchdata.match_date(match)
        if played is not None and not rules.covers_match(played):
            return (f"この試合（{played}）は{rules.title}の試合ではありません。"
                    f"切り抜けるのは {rules.match_start}〜{rules.match_end} の試合だけです。")
    return None


def cmd_scenes(args) -> int:
    rules = rules_mod.load(args.rules)
    vid, scenes, match = _load_scenes(args)
    if match is not None:
        home, away = matchdata.team_names(match)
        print(f"{home} vs {away}（動画 {vid}・得点 {len(scenes)} 本）")
    _print_table(scenes)
    if args.out:
        write_scenes(Path(args.out), scenes)
        print(f"\n一覧を書きました: {args.out}")
    # 場面を選び動画を用意してから切る段で止まらないよう、一覧の段で知らせる（handball-project#877）
    why = _unclippable(rules, vid, match)
    if why:
        sys.stdout.flush()  # 表の後に出す（パイプで stdout だけ溜まると、注意が表の前に出る）
        print(f"\n注意: {why}書き出す段で止まります。", file=sys.stderr)
    return 0


def _filter_of(args) -> Filter:
    return Filter(pick=args.pick, team=args.team, player=args.player, jersey=args.jersey,
                  half=args.half, from_time=args.from_time, to_time=args.to_time)


def cmd_cut(args) -> int:
    if not args.video and not args.dry_run:
        raise SystemExit("書き出すには、手元の配信の動画ファイルを渡してください（--dry-run なら省けます）。")
    rules = rules_mod.load(args.rules)
    vid, scenes, match = _load_scenes(
        args, hint="画面のスコア表示から得点の場面を拾うので、--dry-run でも手元の配信の動画ファイルを渡してください。")
    why = _unclippable(rules, vid, match)
    if why:
        raise SystemExit(why)
    if match is None:
        print(f"注意: 試合データの無い試合は、{rules.title}の試合かどうかを確かめられません。投稿する前に確かめてください。",
              file=sys.stderr)
    f = _filter_of(args)
    if scenes and all(x.source == "score-display" for x in scenes) and (
            f.player or f.jersey is not None or f.half or f.from_time or f.to_time):
        raise SystemExit(SCREEN_ONLY)
    if f.is_empty():
        raise SystemExit("場面を選んでください（--pick / --team / --player / --jersey / --half / --from / --to）。")
    chosen = apply(scenes, f)
    if not chosen:
        raise SystemExit("条件に合う場面がありません。kirinuki scenes で一覧を見てください。")

    # 動画は区間の終わりを動画の長さで切り詰めるのに使うだけ。--dry-run では省けるので、動画を用意する前に長さを確かめられる（handball-project#882）
    video = Path(args.video) if args.video else None
    segs = segments(chosen, args.before, args.after, probe(video).seconds if video else None,
                    after_whistle=args.after_whistle)
    # 長さはつなぎ目で重ねた分を引いた、書き出す 1 本の長さ（handball-project#895）
    total = total_seconds(segs, args.fade)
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
    joins = fades(segs, args.fade)
    if any(joins):
        print(f"つなぎ目 {len(joins)} か所で前後の場面を {max(joins):g} 秒ずつ重ねます（--fade 0 で重ねずに切り替える）")
    # 合計は 1 本ずつの長さを足す（別の切り抜きと重なる区間も両方で数える）。足し算をエージェントにさせない（handball-project#882）
    print(f"同じ試合の合計: 書き出し済み {already:.0f} 秒＋この {total:.0f} 秒＝{already + total:.0f} 秒"
          f"（上限 {rules.max_match_seconds:.0f} 秒）")
    if args.dry_run:
        for seg in segs:
            print(f"  {seg.start:.1f}〜{seg.end:.1f} 秒")
    else:
        render([(video, seg) for seg in segs], out, mute=args.mute, fade=args.fade)
        ledger.record(vid, str(out.resolve()), total)
        print(f"書き出しました: {out}")
    print()
    print(caption.post_block(rules, vid, segs))
    return 0


def cmd_video(args) -> int:
    """渡された動画が切るのに使えるかを見る。前はエージェントが ffprobe（入っていない）で止まり、
    src を読んで長さを測る手を書いていた（handball-project#889）。"""
    info = probe(Path(args.video))
    vid = video_id(args.youtube)
    match = _match_of(args, vid)
    length = format_clock(info.seconds) if info.seconds is not None else "不明"
    size = f"{info.size[0]}x{info.size[1]}" if info.size else "不明"
    print(f"長さ {length}・映像 {size}・音声{'あり' if info.has_audio else 'なし'}")
    if match is None:
        print("注意: 試合データの無い試合なので、最後の得点まで入っているかは確かめられません。", file=sys.stderr)
        return 0
    scenes = matchdata.scenes_from_match(match)
    if not scenes or info.seconds is None:
        why = "試合データに得点がありません" if not scenes else "動画の長さを読めません"
        print(f"注意: {why}。最後の得点まで入っているかは確かめられません。", file=sys.stderr)
        return 0
    # 試合データの秒は配信の頭から数える。頭が欠けた動画は、欠けた分だけ短くなり、切る位置もずれる
    last = scenes[-1].video_seconds
    if info.seconds < last:
        raise SystemExit(
            f"最後の得点は配信の {format_clock(last)} ですが、この動画は {length} しかありません。"
            "配信の頭か終わりが欠けています（頭が欠けると、切る位置がずれます）。"
            "配信の頭から終わりまでそろった動画を用意してください。"
        )
    print(f"最後の得点（配信の {format_clock(last)}）まで入っています。")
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


def _seconds(text: str) -> float:
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("0 以上の秒を渡してください")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kirinuki", description="ハンドボールの試合配信から、得点の場面の切り抜きを作る")
    sub = p.add_subparsers(dest="command", required=True)

    def source(sp):
        sp.add_argument("--youtube", required=True, help="配信の URL か動画 ID")
        sp.add_argument("--match", help="試合データのファイルか slug（省略すると配信の試合データから動画 ID で探す）")
        sp.add_argument("--left", help="スコア表示の左のチームの名前（画面から拾うときだけ。既定「左」）")
        sp.add_argument("--right", help="スコア表示の右のチームの名前（画面から拾うときだけ。既定「右」）")
        sp.add_argument("--style", help="スコア表示の様式を決めて読む（既定は自動で選ぶ）")
        sp.add_argument("--reads", default=str(DEFAULT_READS), help=argparse.SUPPRESS)
        sp.add_argument("--rules", default=DEFAULT_RULES, help=f"大会の決まり（既定 {DEFAULT_RULES}）")

    sp = sub.add_parser("scenes", help="得点の場面の一覧を出す")
    source(sp)
    sp.add_argument("--video", help="手元の配信の動画ファイル（試合データが無い試合は、画面のスコア表示から拾う）")
    sp.add_argument("--out", help="一覧を CSV で書く")
    sp.set_defaults(func=cmd_scenes)

    sp = sub.add_parser("cut", help="選んだ場面を切ってつなぐ")
    sp.add_argument("video", nargs="?", help="手元の配信の動画ファイル（--dry-run なら省ける。試合データの無い試合は要る）")
    source(sp)
    sp.add_argument("--scenes", help="場面の一覧（CSV）。省略すると試合データから取る")
    sp.add_argument("--out", required=True, help="書き出す動画（.mp4）")
    sp.add_argument("--pick", help="一覧の番号（例 1,3,5-9）")
    sp.add_argument("--team", help="チーム名の一部")
    sp.add_argument("--player", help="得点者の名前の一部")
    sp.add_argument("--jersey", type=int, help="得点者の背番号")
    sp.add_argument("--half", type=int, choices=[1, 2], help="前半 1 / 後半 2")
    sp.add_argument("--from", dest="from_time", help="試合時計 mm:ss から（後半は 30:00〜）")
    sp.add_argument("--to", dest="to_time", help="試合時計 mm:ss まで")
    # 得点の秒は、ボールがゴールラインを越えた秒から 1 秒ほどしかずれない（第78回の試合データは審判の得点の笛から決める。
    # 画面から拾った得点も 1 秒以内）。シュートの後は短くてよい（handball-project#886）
    sp.add_argument("--before", type=float, default=6.0, help="得点の何秒前から（既定 6）")
    sp.add_argument("--after", type=float, default=1.0, help="得点の何秒後まで（既定 1）")
    # 得点の秒は試合ごとの補正で笛から引くので、1 本ずつは前後にずれる。笛の秒が分かる得点は、少なくとも笛の後まで流す
    # （得点の秒が早すぎた 1 本が、ボールが入った直後で切れた・handball-project#891）
    sp.add_argument("--after-whistle", type=float, default=AFTER_WHISTLE_SECONDS,
                    help=f"審判の得点の笛の何秒後までは流すか（既定 {AFTER_WHISTLE_SECONDS:g}。笛の秒が分かる得点だけ）")
    sp.add_argument("--fade", type=_seconds, default=FADE_SECONDS,
                    help=f"つなぎ目で前後の場面を重ねる秒（既定 {FADE_SECONDS:g}。0 で重ねずに切り替える）")
    sp.add_argument("--mute", action="store_true", help="試合の音声を消す")
    sp.add_argument("--ledger", default=str(DEFAULT_LEDGER), help=argparse.SUPPRESS)
    sp.add_argument("--dry-run", action="store_true", help="書き出さずに区間と長さだけ見る")
    sp.set_defaults(func=cmd_cut)

    sp = sub.add_parser("video", help="手元の動画の長さ・大きさ・音声と、最後の得点まで入っているかを見る")
    sp.add_argument("video", help="手元の配信の動画ファイル")
    sp.add_argument("--youtube", required=True, help="配信の URL か動画 ID")
    sp.add_argument("--match", help="試合データのファイルか slug（省略すると配信の試合データから動画 ID で探す）")
    sp.set_defaults(func=cmd_video)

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
