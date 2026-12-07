---
name: kirinuki-scenes
description: kirinuki で、試合の得点の場面の一覧を出す。配信の URL から得点の秒・得点者・スコアの一覧を作るとき、試合データの無い試合で画面のスコア表示から得点を拾うときに使う。
---

# 得点の場面の一覧を出す

```sh
uv run kirinuki scenes --youtube '<URL か動画 ID>' --out scenes.csv
```

URL は引用符で囲む（`?` を含むので、zsh では囲まないと `no matches found` で止まる）。

一覧の列は、左から番号・動画の位置・前後半と試合時計・得点の後のスコア・得点したチーム・背番号と得点者。

- 配信している試合データ（https://github.com/kinjo-ryura/handball-match-data）にある試合なら、得点者つきの一覧がすぐ出る
- 無い試合は止まる。動画ファイルの場所を利用者に聞き、`--video <動画>` を付けて画面のスコア表示から拾う。1 試合で数分かかる（2 回目からは `~/.kirinuki/reads/` に残した読みを使う）
  - 得点者と試合時計は出ないので、切るときに選べるのは `--pick` か `--team`
  - `--left` / `--right` にスコア表示の左右のチーム名を渡すと、一覧と投稿の文にその名前が出る（切るときも同じものを渡す）
  - 得点の秒は、表示が変わった秒の 3 秒前。シュートの秒と数秒ずれることがある
- 読めない配信では止まる。利用者に https://github.com/kinjo-ryura/handball-kirinuki/issues で知らせてもらう
