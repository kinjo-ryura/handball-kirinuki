"""kirinuki のコマンド。

  kirinuki scenes --youtube URL            得点の場面の一覧を出す（試合データが無い試合は --video で画面から拾う）
  kirinuki cut 動画.mp4 --youtube URL ...   選んだ場面を切ってつなぎ、投稿に入れる決まった文を出す
  kirinuki cut --scenes 一覧.csv --video=動画ID=動画.mp4 ...   一覧の場面を、試合をまたいで 1 本につなぐ
  kirinuki video 動画.mp4 --youtube URL     手元の動画の長さ・大きさ・音声と、最後の得点まで入っているかを見る
  kirinuki ledger --youtube URL            同じ試合から書き出した長さの合計を見る・外す
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from . import caption, matchdata, rules as rules_mod, scoreboard
from . import cards as cards_mod
from .cut import (AFTER_WHISTLE_SECONDS, COMMENT_CHARS_PER_SECOND, FADE_SECONDS, CardOverlay, Comment, Segment,
                  comment_is_rushed, place_cards, scene_windows, wrap,
                  comment_problem, fades, place_comments, probe, render, seconds_by_video, segments, text_width,
                  total_seconds)
from .scenes import Scene, format_clock, read_scenes, write_scenes
from .select import Filter, apply, parse_pick
from .youtube import video_id

DEFAULT_RULES = "nihon-senshuken-2026"
DEFAULT_LEDGER = Path.home() / ".kirinuki" / "ledger"  # 試合ごとのファイル。前の ledger.json は最初に移す（handball-project#889）
DEFAULT_READS = Path.home() / ".kirinuki" / "reads"
DEFAULT_CARDS = Path.home() / ".kirinuki" / "cards"  # 配信から読んだ選手の札（動画 ID ごと）
ISSUES_URL = "https://github.com/kinjo-ryura/handball-kirinuki/issues"
SCREEN_ONLY = "画面のスコア表示から拾った場面には、得点者と試合時計がありません。--pick か --team で選んでください。"
SCREEN_HINT ="手元の動画を --video で渡すと、画面のスコア表示から得点の場面を拾います（得点者は出ません）。"
# 動画 ID は - で始まることがあり、--video と値の間を空けると別のオプションと読まれる。= でつなぐ形だけを案内する
VIDEO_PER_MATCH = "試合をまたぐときは、動画を --video=<動画 ID>=<ファイル> で試合ごとに渡してください。"


def _load_scenes(args, hint: str = SCREEN_HINT) -> tuple[str, list[Scene], dict | None]:
    """1 試合の場面を取る。配信の試合データにあればそこから、無ければ動画の画面のスコア表示。場面には動画 ID が付く。

    試合データから取ったときだけ 3 つ目に試合を返す（ほかは None）。
    """
    vid = video_id(args.youtube)
    match = _match_of(args, vid)
    if match is not None:
        return vid, matchdata.scenes_from_match(match), match
    if not getattr(args, "video", None):
        raise SystemExit(f"動画 {vid} の試合は配信されている試合データにありません。\n{hint}")
    return vid, [replace(s, video_id=vid) for s in _from_screen(args, vid)], None


def _match_of(args, vid: str) -> dict | None:
    """--match の試合か、配信の試合データから動画 ID で探した試合。無ければ None。"""
    if args.match:
        match = matchdata.load_match(args.match)
        if matchdata.video_id_of(match) != vid:
            raise SystemExit(f"試合 {args.match} の動画は {matchdata.video_id_of(match)} で、--youtube の {vid} と違います")
        return match
    found = matchdata.find_by_videos([vid]).get(vid)
    return found.match if found is not None else None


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


def _scenes_file(args) -> list[Scene]:
    """--scenes の一覧を読む。行ごとの動画 ID で試合が決まる。動画 ID の無い行は --youtube の試合にする。"""
    try:
        rows = read_scenes(Path(args.scenes))
    except ValueError as e:
        raise SystemExit(str(e)) from None
    default = video_id(args.youtube) if args.youtube else None
    if default is None:
        lacking = [str(s.no) for s in rows if not s.video_id]
        if lacking:
            raise SystemExit(f"一覧に、どの配信の場面かが書かれていない行があります（番号 {', '.join(lacking)}）。"
                             "video_id の列に動画 ID か配信の URL を書くか、--youtube で配信を渡してください。")
        return rows
    other = sorted({s.video_id for s in rows if s.video_id and s.video_id != default})
    if other:
        raise SystemExit(f"一覧に、--youtube（{default}）と違う配信の行があります（{'・'.join(other)}）。"
                         "試合をまたぐ一覧では --youtube を省いてください。")
    return [s if s.video_id else replace(s, video_id=default) for s in rows]


def _lookup(args, vids: list[str]) -> dict[str, tuple[dict | None, str | None]]:
    """動画 ID ごとの試合データと、投稿に出す試合の名前。試合データに無い試合は (None, None)。"""
    out: dict[str, tuple[dict | None, str | None]] = {}
    if args.match:
        match = matchdata.load_match(args.match)
        mvid = matchdata.video_id_of(match)
        if mvid not in vids:
            raise SystemExit(f"試合 {args.match} の動画は {mvid} で、切る場面の配信（{'・'.join(vids)}）にありません")
        out[mvid] = (match, matchdata.match_label(match))
    rest = [v for v in vids if v not in out]
    found = matchdata.find_by_videos(rest) if rest else {}
    for v in rest:
        out[v] = (found[v].match, found[v].label) if v in found else (None, None)
    return out


def _video_args(args) -> tuple[Path | None, dict[str, Path]]:
    """位置引数と --video の動画。`<動画 ID>=<ファイル>` は試合ごと、ファイルだけなら 1 試合の切り抜きの動画。"""
    plain = [args.video] if args.video else []
    by_id: dict[str, Path] = {}
    for text in args.videos or []:
        vid = None
        if len(text) > 12 and text[11] == "=":
            try:
                vid = video_id(text[:11])
            except ValueError:
                pass
        if vid is None:
            plain.append(text)
        elif vid in by_id:
            raise SystemExit(f"動画 {vid} のファイルが 2 つあります。")
        else:
            by_id[vid] = Path(text[12:])
    if len(plain) > 1:
        raise SystemExit(f"どの試合の動画か分からないファイルが 2 つあります。{VIDEO_PER_MATCH}")
    return (Path(plain[0]) if plain else None), by_id


def _videos_for(vids: list[str], all_vids: set[str], plain: Path | None, by_id: dict[str, Path],
                dry_run: bool) -> dict[str, Path]:
    """切る試合ごとの動画。書き出すときは、切る試合のすべてに動画が要る。"""
    stray = [v for v in by_id if v not in all_vids]
    if stray:
        raise SystemExit(f"--video の動画 ID（{'・'.join(stray)}）の場面がありません。")
    videos = dict(by_id)
    if plain is not None:
        if len(vids) > 1:
            raise SystemExit(VIDEO_PER_MATCH)
        if vids[0] in videos and videos[vids[0]] != plain:
            raise SystemExit(f"動画 {vids[0]} のファイルが 2 つあります。")
        videos[vids[0]] = plain
    missing = [v for v in vids if v not in videos]
    if missing and not dry_run:
        raise SystemExit(f"動画ファイルを渡していない試合があります（{'・'.join(missing)}）。{VIDEO_PER_MATCH}")
    return videos


def _check_pick(scenes: list[Scene], pick: str) -> None:
    """試合をまたぐ一覧では、番号が試合ごとに 1 から振られていて重なりうる。重なる番号は選ばせない。"""
    twice = sorted(n for n in parse_pick(pick) if len({s.video_id for s in scenes if s.no == n}) > 1)
    if twice:
        raise SystemExit(f"番号 {', '.join(map(str, twice))} が 2 つ以上の試合にあり、--pick ではどれか決まりません。"
                         "一覧の no の列を振り直すか、使う行だけの一覧を渡してください。")


def _comments(args, plan: list[tuple[str, Segment]], chosen: list[Scene], narrow: set[int] | None = None) -> list[Comment]:
    """画面に載せる一言と、出す間。載せられない一言（長すぎる・出す間が無い）があれば、書き出す前に止まる。"""
    comments = place_comments(plan, chosen, args.before, args.after, args.fade, args.after_whistle, narrow)
    bad = [f"  番号 {c.no}「{c.text}」: {why}" for c in comments if (why := comment_problem(c))]
    if bad:
        raise SystemExit("載せられない一言があります（一覧の comment の列）。\n" + "\n".join(bad))
    if comments and args.font and not Path(args.font).is_file():
        raise SystemExit(f"フォントのファイルがありません: {args.font}")
    return comments


def _cards(args, plan: list[tuple[str, Segment]], chosen: list[Scene], games: dict, videos: dict[str, Path],
           ) -> tuple[list[CardOverlay], list[str], set[int]]:
    """重ねる選手の札と、札を出せない場面の説明と、札が出る（出るかもしれない）場面の番号。
    札は、配信に出たその選手の札だけを使う（別の選手の札を出さない）。

    動画が手元に無い（--dry-run）試合は、前に読んだ結果が残っていなければ決められない。
    """
    cache = Path(args.card_cache)
    images: dict[int, Path] = {}   # 場面の番号 → 札の画像
    notes: list[str] = []
    maybe: set[int] = set()        # まだ配信を読んでいなくて、札が出るかが決まらない場面
    for vid in dict.fromkeys(v for v, _ in plan):
        mine = [s for s in chosen if s.video_id == vid]
        match = games[vid][0]
        if match is None:
            notes.append(f"動画 {vid}: 試合データの無い試合なので、どの選手の札かを確かめられません（札なし）")
            continue
        keys = {s.no: (cards_mod.team_key(match, s.team), s.jersey) for s in mine}
        wanted = {k for k in keys.values() if k[0] and k[1] is not None}
        if vid not in videos:
            notes.append(f"動画 {vid}: 札は書き出すときに配信の動画から読みます")
            maybe |= {s.no for s in mine}
            continue
        if not cards_mod.has_sightings(cache, vid):
            if args.dry_run:
                notes.append(f"動画 {vid}: 札は書き出すときに配信の動画から読みます（初回は試合 1 本で数分）")
                maybe |= {s.no for s in mine}
                continue
            total = probe(videos[vid]).seconds
            print("選手の札を配信の動画から読みます（初回だけ。試合 1 本で数分）。", file=sys.stderr)

            def progress(done: float) -> None:
                if sys.stderr.isatty():
                    print(f"\r  選手の札を読んでいます… {min(100, done / total * 100):3.0f}%", end="", file=sys.stderr, flush=True)
        else:
            progress = None
        got = cards_mod.resolve(videos[vid], vid, match, wanted, cache, progress=progress)
        if progress and sys.stderr.isatty():
            print(file=sys.stderr)
        for s in mine:
            if keys[s.no] in got:
                images[s.no] = got[keys[s.no]]
            else:
                who = f"{s.jersey} {s.scorer}" if s.scorer else "得点者が分からない"
                notes.append(f"番号 {s.no}（{who}）: 配信からこの選手の札を作れませんでした（札なし）")
    width, right, bottom = cards_mod.geometry()
    windows = scene_windows(plan, [s for s in chosen if s.no in images and s.video_id], args.before, args.after,
                            args.fade, args.after_whistle)
    placed = place_cards([(images[s.no], start, end) for s, start, end in windows])
    return [CardOverlay(image, start, end, width, right, bottom) for image, start, end in placed], notes, set(images) | maybe


def cmd_cut(args) -> int:
    plain, by_id = _video_args(args)
    if plain is None and not by_id and not args.dry_run:
        raise SystemExit("書き出すには、手元の配信の動画ファイルを渡してください（--dry-run なら省けます）。")
    rules = rules_mod.load(args.rules)
    if args.scenes:
        scenes, games = _scenes_file(args), None
    elif not args.youtube:
        raise SystemExit("配信の URL を --youtube で渡してください（場面の一覧を --scenes で渡すときは、一覧の動画 ID を使います）。")
    else:
        args.video = plain or by_id.get(video_id(args.youtube))  # 試合データの無い試合は、この動画の画面から拾う
        vid, scenes, match = _load_scenes(
            args, hint="画面のスコア表示から得点の場面を拾うので、--dry-run でも手元の配信の動画ファイルを渡してください。")
        games = {vid: (match, None)}

    f = _filter_of(args)
    if scenes and all(x.source == "score-display" for x in scenes) and (
            f.player or f.jersey is not None or f.half or f.from_time or f.to_time):
        raise SystemExit(SCREEN_ONLY)
    if f.is_empty() and not args.scenes:
        raise SystemExit("場面を選んでください（--pick / --team / --player / --jersey / --half / --from / --to）。")
    if f.pick:
        _check_pick(scenes, f.pick)
    # --scenes の一覧は、選び方を省くと全部の行を使う（一覧を作った側がもう選んでいる）
    chosen = scenes if f.is_empty() else apply(scenes, f)
    if not chosen:
        raise SystemExit("条件に合う場面がありません。kirinuki scenes で一覧を見てください。")
    # 試合は一覧に出てくる順、試合の中は秒の順につなぐ
    vids = list(dict.fromkeys(s.video_id for s in chosen))
    if games is None:
        games = _lookup(args, vids)
    multi = len(vids) > 1

    def name(vid: str) -> str:
        label = games[vid][1]
        return f"{label}（{vid}）" if label else f"動画 {vid}"

    # 対象外の試合と大会の日付は、つなぐ試合のすべてで確かめる
    for vid in vids:
        why = _unclippable(rules, vid, games[vid][0])
        if why:
            raise SystemExit(f"{name(vid)}: {why}" if multi else why)
    unknown = [v for v in vids if games[v][0] is None]
    if unknown:
        which = f"（{'・'.join(unknown)}）" if multi else ""
        print(f"注意: 試合データの無い試合{which}は、{rules.title}の試合かどうかを確かめられません。投稿する前に確かめてください。",
              file=sys.stderr)

    # 動画は区間の終わりを動画の長さで切り詰めるのに使うだけ。--dry-run では省けるので、動画を用意する前に長さを確かめられる
    videos = _videos_for(vids, {s.video_id for s in scenes}, plain, by_id, args.dry_run)
    plan: list[tuple[str, Segment]] = []
    for vid in vids:
        length = probe(videos[vid]).seconds if vid in videos else None
        picked = [s for s in chosen if s.video_id == vid]
        plan += [(vid, seg) for seg in segments(picked, args.before, args.after, length, after_whistle=args.after_whistle)]
    if not plan:
        raise SystemExit("切る区間がありません（選んだ場面が、どれも動画の長さの外です）。")
    segs = [seg for _, seg in plan]
    used = list(dict.fromkeys(vid for vid, _ in plan))
    # 長さはつなぎ目で重ねた分を引いた、書き出す 1 本の長さ（handball-project#895）
    total = total_seconds(segs, args.fade)
    if total > rules.max_clip_seconds:
        raise SystemExit(
            f"{len(chosen)} 場面で {total:.0f} 秒になり、1 本の上限 {rules.max_clip_seconds:.0f} 秒を超えます。"
            f"場面を減らすか、--before / --after を短くしてください。"
        )
    # 札が出る場面の一言は、札を避けて短い行に折る。札は先に決める
    overlays, card_notes, carded = _cards(args, plan, chosen, games, videos) if args.cards else ([], [], set())
    comments = _comments(args, plan, chosen, carded)
    out = Path(args.out)
    ledger = rules_mod.Ledger(Path(args.ledger))
    share = seconds_by_video(plan, args.fade)  # この 1 本のうち試合ごとの分。1 試合なら total と同じ
    already = {vid: ledger.total(vid, except_output=str(out.resolve())) for vid in used}
    for vid in used:
        if already[vid] + share[vid] > rules.max_match_seconds:
            raise SystemExit(
                f"{name(vid) + 'から' if multi else '同じ試合から'}書き出した合計が {already[vid]:.0f} 秒あり、"
                f"この {share[vid]:.0f} 秒を足すと上限 {rules.max_match_seconds:.0f} 秒を超えます。"
                "投稿しなかった切り抜きは kirinuki ledger --forget で外せます。"
            )
    if not rules.in_period(rules_mod.today_jst()):
        print(f"注意: 今日は切り抜きを投稿できる期間（{rules.period_start}〜{rules.period_end}）の外です。", file=sys.stderr)

    print((f"{len(used)} 試合・" if multi else "") + f"{len(chosen)} 場面・{len(segs)} 区間・{total:.0f} 秒")
    joins = fades(segs, args.fade)
    if any(joins):
        print(f"つなぎ目 {len(joins)} か所で前後の場面を {max(joins):g} 秒ずつ重ねます（--fade 0 で重ねずに切り替える）")
    if comments:
        print(f"一言 {len(comments)} か所を、その場面の間だけ画面の左下に載せます（一覧の comment の列）")
        for c in comments:
            print(f"  {c.start:.1f}〜{c.end:.1f} 秒: {' / '.join(wrap(c.text, c.width))}")
            if comment_is_rushed(c):
                print(f"注意: 番号 {c.no} の一言は、出す間 {c.seconds:.1f} 秒に対して長めです"
                      f"（読み切れる目安は 1 秒 {COMMENT_CHARS_PER_SECOND:g} 字で、{text_width(c.text):g} 字あります）。"
                      "書き出したら読み切れるかを見てください。", file=sys.stderr)
    if args.cards:
        print(f"選手の札 {len(overlays)} か所を、その選手の場面の間だけ画面の右下に重ねます（--cards）")
        for line in card_notes:
            print(f"  {line}")
    # 合計は 1 本ずつの長さを足す（別の切り抜きと重なる区間も両方で数える）。足し算をエージェントにさせない
    limit = f"上限 {rules.max_match_seconds:.0f} 秒"
    if multi:
        print(f"同じ試合の合計（{limit}。別の試合とのつなぎ目で重ねた秒は、両方の試合に数える）:")
        for vid in used:
            print(f"  {name(vid)}: 書き出し済み {already[vid]:.0f} 秒＋この {share[vid]:.0f} 秒＝{already[vid] + share[vid]:.0f} 秒")
    else:
        vid = used[0]
        print(f"同じ試合の合計: 書き出し済み {already[vid]:.0f} 秒＋この {total:.0f} 秒＝{already[vid] + total:.0f} 秒（{limit}）")
    if args.dry_run:
        for vid, seg in plan:
            print(f"  {name(vid) + '  ' if multi else ''}{seg.start:.1f}〜{seg.end:.1f} 秒")
    else:
        render([(videos[vid], seg) for vid, seg in plan], out, mute=args.mute, fade=args.fade,
               comments=comments, font=Path(args.font) if args.font else None, cards=overlays)
        for vid in used:
            ledger.record(vid, str(out.resolve()), share[vid])
        print(f"書き出しました: {out}")
    print()
    firsts = {}
    for vid, seg in plan:
        firsts.setdefault(vid, seg.start)
    print(caption.post_block(rules, [caption.Source(vid, firsts[vid], games[vid][1]) for vid in used]))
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

    def source(sp, youtube_help: str | None = None):
        sp.add_argument("--youtube", required=youtube_help is None, help=youtube_help or "配信の URL か動画 ID")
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
    source(sp, youtube_help="配信の URL か動画 ID（--scenes の一覧の行に動画 ID があれば省ける）")
    sp.add_argument("--video", dest="videos", action="append", metavar="動画ID=ファイル",
                    help="試合ごとの手元の配信の動画ファイル（試合をまたぐとき、試合の数だけ繰り返す）。"
                         "動画 ID が - で始まることがあるので --video=動画ID=ファイル と = でつなぐ")
    sp.add_argument("--scenes", help="場面の一覧（CSV）。行ごとの video_id で試合が決まり、試合をまたいでつなげる。comment の列の一言は、その場面の間だけ画面に載る。"
                                     "選び方を省くと全部の行を使う。省略すると試合データから取る")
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
    sp.add_argument("--font", help="一言（一覧の comment の列）の字に使うフォントのファイル（既定は同梱の Noto Sans JP Bold）")
    sp.add_argument("--cards", action="store_true",
                    help="配信の画面に出る選手の札（背番号・名前・顔写真）を、その選手の得点の場面に重ねる（試合データのある試合だけ。初回は配信を読むのに数分）")
    sp.add_argument("--card-cache", default=str(DEFAULT_CARDS), help=argparse.SUPPRESS)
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
