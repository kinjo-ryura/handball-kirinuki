# handball-kirinuki

ハンドボールの試合配信から、得点の場面を拾って切り抜きを作る道具です。

- **場面を探す**: 試合の得点を、動画の何秒目か・得点者・その時のスコアの一覧にします。60 分の試合を見返さなくて済みます。
  試合データの無い試合でも、画面のスコア表示から得点の秒を拾えます（得点者は出ません）
- **切る・つなぐ**: 選んだ得点の前後を切り出し、1 本の動画につなぎます。チーム・得点者・前後半・試合時計で選べます
- **決まりを守る**: 1 本の長さと、同じ試合から書き出した長さの合計を数えて、上限を超える前に止めます。投稿に入れる決まった文（ハッシュタグ・切り抜き元・配信の URL）も書き出します

今使える大会の決まりは「第78回日本ハンドボール選手権大会」（2026-12-08〜2027-01-11 に投稿できる切り抜き）です。
決まりの全文は[切り抜きガイドライン](https://www.handball.or.jp/game/2026/nihon_senshuken_news_detail.html?c=50&article_idno=1844)にあります。
この道具が数えるのは長さと決まった文だけです。対象外の試合・してはいけない編集・投稿先の規約は、ガイドラインを読んで自分で確かめてください。

## 準備

[uv](https://docs.astral.sh/uv/) を入れてから:

```sh
git clone https://github.com/kinjo-ryura/handball-kirinuki.git
cd handball-kirinuki
uv sync
```

動画の書き出しに使う ffmpeg は、依存の [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) が一緒に入れます。

### 配信の動画

切り抜く配信の動画ファイルを手元に用意してください。この道具は動画を取ってきません。用意の仕方は、配信サービスの規約に従ってください。

得点の秒は配信の動画の頭からの秒なので、**配信の頭から終わりまでそろった動画**を使ってください。途中から録ったものだと、切る位置がずれます。

## 使い方

### 1. 得点の場面の一覧を見る

`VIDEO_ID` は配信の URL（`https://www.youtube.com/watch?v=VIDEO_ID`）の `v=` の後ろの 11 文字です。URL をそのまま渡しても構いません。

```sh
uv run kirinuki scenes --youtube VIDEO_ID --out scenes.csv
```

```
チームA vs チームB（動画 VIDEO_ID・得点 61 本）
  1   0:26:53  前半 01:32    1-0  チームA  7 選手名
  2   0:27:23  前半 02:02    1-1  チームB  35 選手名
  …
```

左から、一覧の番号・動画の位置・前後半と試合時計・得点の後のスコア・得点したチーム・背番号と得点者です。
`--out` の CSV は表計算ソフトで開けます。

得点の場面は、[handball-match-data](https://github.com/kinjo-ryura/handball-match-data) で配信している試合データから、動画 ID で探して取ります。

#### 試合データの無い試合

配信していない試合は、手元の動画を `--video` で渡すと、画面のスコア表示が変わったところから得点を拾います。

```sh
uv run kirinuki scenes --youtube VIDEO_ID --video 試合.mp4 --left チームA --right チームB --out scenes.csv
```

```
  1   0:26:50           1-0  チームA
  2   0:27:20           1-1  チームB
  …
```

- **得点者と試合時計は出ません。** 選ぶのは `--pick` か `--team` です（`--left` / `--right` はスコア表示の左右のチーム名。省くと「左」「右」）
- 得点の秒は、スコア表示が変わった秒の 3 秒前です。シュートの秒と数秒ずれることがあるので、切る前に `--dry-run` で区間を確かめてください
- 1 試合を読むのに数分かかります。読んだ結果は `~/.kirinuki/reads/` に残すので、同じ動画の 2 回目からはすぐです。`cut` も同じように `--left` / `--right` を付けて使えます
- 読めるのは、登録してあるスコア表示の様式だけです（`src/kirinuki/styles/`）。読めない配信では止まるので、[Issues](https://github.com/kinjo-ryura/handball-kirinuki/issues) で知らせてください。1 本の動画に試合が 2 つ以上入っているときも止まります

### 2. 選んで切り、つなぐ

```sh
# 得点者で選ぶ
uv run kirinuki cut 試合.mp4 --youtube VIDEO_ID --player "選手名" --out ゴール集.mp4

# 後半の 50 分から最後まで
uv run kirinuki cut 試合.mp4 --youtube VIDEO_ID --from 50:00 --out 終盤.mp4

# 一覧の番号で
uv run kirinuki cut 試合.mp4 --youtube VIDEO_ID --pick 1,5,9-12 --out 選んだ得点.mp4
```

| オプション | 意味 |
|---|---|
| `--pick` | 一覧の番号（`1,3,5-9`） |
| `--team` | チーム名の一部 |
| `--player` / `--jersey` | 得点者の名前の一部 / 背番号 |
| `--half` | 前半 `1` / 後半 `2` |
| `--from` / `--to` | 試合時計 `mm:ss`（後半は `30:00` から） |
| `--before` / `--after` | 得点の何秒前から・何秒後まで（既定 8 秒前〜5 秒後。シュートの組み立てから、得点者が映るところまで） |
| `--mute` | 試合の音声を消す |
| `--dry-run` | 書き出さずに、区間と長さだけを見る |

選んだ場面が上限を超えるときは、書き出す前に止まります。重なった区間は 1 つにつなげて数えます。
大会の日付から外れた試合（前の年の大会など）も止まります。

書き出した `.mp4` の横に、投稿に貼る文の下書き（`.txt`）ができます。

```
第78回日本ハンドボール選手権大会 チームA vs チームB

前半 10:38 17 選手名（チームA）7-4
後半 40:28 17 選手名（チームA）27-16
後半 56:06 17 選手名（チームA）38-27

#ハンド日本選手権2026
切り抜き元：日本ハンドボール協会公式配信
https://www.youtube.com/watch?v=VIDEO_ID&t=2245s
```

### 3. 同じ試合から書き出した長さを見る

同じ試合から書き出した長さの合計を `~/.kirinuki/ledger.json` に残し、上限（10 分）を超える書き出しを止めます。
投稿しなかった切り抜きは合計から外せます。

```sh
uv run kirinuki ledger --youtube VIDEO_ID
uv run kirinuki ledger --youtube VIDEO_ID --forget ゴール集.mp4
```

## 開発

```sh
uv run pytest -q
```

### スコア表示の様式を足す

`src/kirinuki/styles/` に JSON を 1 つ足します。位置は高さ 360 の画面での px（`[x, y, 幅, 高さ]`）で、手元の動画の大きさに合わせて伸ばして読みます。

```json
{
  "title": "左上・左右別の箱（大会名など、どの配信の表示か）",
  "referenceHeight": 360,
  "invert": true,
  "left": [60, 12, 26, 17],
  "right": [90, 12, 23, 17]
}
```

- 左右が別の箱なら `left` / `right`、`11-6` のようにハイフンでつながる 1 つの表示なら `rect`
- `invert` は明るい数字が暗い地に載る表示で `true`
- 数字は 7 セグメントの字形として読みます。足したら、その配信の動画で `kirinuki scenes --video` を回し、最後のスコアが合うことを確かめてください

## ライセンス

[MIT](LICENSE)
