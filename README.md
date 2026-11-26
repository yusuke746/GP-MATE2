# GP-MATE2

AI が毎日 20 銘柄に 10 営業日先の方向確率を出し、機械が建てて、毎日採点する自動売買システム(XM MT5、KIWAMI 口座)。
設計書: 「GP-MATE 現状設計書と次期方針」の「推奨する次期設計(11/23 合意版)」。

現在の範囲は **データ層・AI 予測・採点・執行(デモ口座で実発注)**。2026-11-24 からデモ口座に建てている。

## 仕組み

1 日 1 回、日足確定後(XM サーバー 00:00 = JST 07:00 ごろ)に `scripts/run_daily.py` が走る。

1. **データパック** (`gpmate2/data/pack.py`): MT5 の確定日足から価格構造(ATR 単位の SMA 乖離・モメンタム・20 日高安・トレンド)、スプレッドとスワップから 10 日保有コスト(ATR 単位)、FRED(2 年・10 年・実質金利・BEI・HY スプレッド・政策金利)、Yahoo(当日利回り・VIX と VIX3M・DXY・銅)、CFTC COT(通貨・株指数・金銀・原油の投機筋ネット、2 年パーセンタイル)、経済カレンダー(72 時間以内のイベント)、先物カーブ(原油・VIX・指数)、見出し(塊ごとの Google News + FX ワイヤー)。`logs/packs/<bar_date>.json` に保存され、どの予測も入力を再現できる。
2. **予測** (`gpmate2/forecast/`): 相関の塊(米株・日欧株・貴金属・原油・ドル・円・クロス)ごとに 1 回 LLM を呼ぶ。出力は銘柄ごとの `p_up_10d`、`confidence`、根拠 3 つ、無効化条件、使った入力キー。`logs/forecasts.jsonl` に追記(同じ日・同じ銘柄は二重に出さない)。
3. **採点** (`gpmate2/scoring/`): 10 営業日たった予測を確定終値でラベル付けし、Brier・確信のある予測の的中率・ATR 単位の平均リターンを全体/塊別/確信度別に集計。`logs/score_report.md`。
   - **影のモデル**: `.env` の `MODEL_SHADOW`(2026-11-25 から gpt-6.2-sol)に同じパックで予測させ、`logs/forecasts_shadow.jsonl` に保存して採点表の「By model」で本番モデルと比較する。発注には使わない。20 営業日ぶん採点がそろったら良いほうを本番にする。
4. **執行** (`gpmate2/exec/`): `rules.py` が純粋なルール(入口・出口・サイズ)、`broker.py` が MT5 の成行発注と約定履歴、`ledger.py` が建玉台帳 `logs/positions.jsonl`、`engine.py` が 1 日 1 回の手順(台帳と MT5 の照合 → 月間 −10% の停止判定 → 時間決済 / 反転決済 → 新規)。
   - 入口: |p−0.5| ≥ 閾値(本番ゲート 0.15。デモ期間は `.env` の `GP2_ENTRY_THRESHOLD` で 0.08)、高インパクト指標の 24 時間前は見送り、50 日線に逆行する建玉は confidence ≥ 0.70 のみ、期待エッジ(|2p−1| × 2 ATR)が保有コストの 3 倍未満は見送り。
   - 枠(2026-11-24 改定、11-26 集中規制追加): 1 建玉 2%(有効証拠金比)。最小ロットでも 2% を超える銘柄は塊の枠 4% までなら最小ロットで建てる。塊 4%、全体 10%。塊の中で同じ向きの賭け(ドル塊なら「ドル買い」。AUDUSD 売りと USDCAD 買いは同じ賭け、`universe.py` の `cluster_sign`)は合計 2.5% まで。米株と日欧株は「株」グループとして合計 5% まで。月初からの利益(含み益込み)の半分を「含み益予算」として全部の枠に上乗せするので、残高や利益が増えれば大きい銘柄(GER40 / XPTUSD、さらに GOLD / US100 / SILVER)も自動で建てられるようになる。53 万円時点で建てられるのは FX・原油・JP225・US500・UK100。
   - 出口: 災害 SL 3 ATR(発注時に設定)、予測バーから 10 本の確定日足で時間決済、当日予測が反対側 0.05 を超えたら反転決済。
   - 停止: `logs/HALT` ファイルがあれば新規も決済もしない(照合だけ)。月初資産から −10% で新規停止(`logs/exec_state.json` の `paused` を消すと再開)。
   - 日次レポート `logs/exec_report.md`。MT5 側の識別は magic 220011、コメント `GP2 <forecast_id>`。
5. **日中監視** (`gpmate2/exec/watcher.py`、`scripts/watch.py`、常駐): 15 分ごとに MT5 を見て、SL 到達などの決済の報告、日次で送れなかった決済(市場閉鎖)の再試行、SL 欠落・建値から 2 ATR 逆行・証拠金維持率 300% 未満・月初比 −7% の警告を Telegram に送る。2 ATR 逆行か高インパクト指標の直後だけ LLM(`MODEL_WATCH`、ウェブ検索つき)に「予測の無効化条件に当たったか」を再判定させ、「決済」なら Telegram のボタンで承認を求める(90 分で失効、承認なしでは何もしない)。判定は全部 `logs/proposals.jsonl` に価格つきで残し、後で「決済していたら」を採点する。新規建ては行わない。Telegram コマンド: /status /report /halt /resume。

## 使い方

```
.venv\Scripts\python.exe scripts\check_sources.py             # 全データソースの疎通
.venv\Scripts\python.exe scripts\run_daily.py                 # 日次実行(予測 → 採点 → 発注)。タスクスケジューラ "GP-MATE2 daily" 08:15 JST(指数 CFD の日次休場 07:00〜08:05 JST の後)
.venv\Scripts\python.exe scripts\run_daily.py --dry-run       # 発注は order_check まで
.venv\Scripts\python.exe scripts\run_daily.py --stage forecast # 発注なし
.venv\Scripts\python.exe scripts\run_daily.py --stage execute  # 最新パックと予測で執行だけ
.venv\Scripts\python.exe scripts\watch.py                    # 日中監視の常駐(タスク "GP-MATE2 watch" をログオン時に起動)。--once で 1 回だけ、--dry-run、--no-llm
.venv\Scripts\python.exe -m pytest                            # テスト(ネットワーク・MT5 不要)
```

## 銘柄と塊

`gpmate2/universe.py`。US500 / US100、JP225 / GER40 / UK100、GOLD / SILVER / XPTUSD、BRENT / OIL、EURUSD / GBPUSD / AUDUSD / NZDUSD / USDCAD / USDCHF、USDJPY / EURJPY / GBPJPY、EURGBP。COT の符号(円先物の買い = USDJPY 売り)も銘柄定義に持つ。

## 次の段階

- 予測の分布を見ながら閾値とプロンプトの較正文言を調整する(11/24 時点で p は 0.38〜0.57 に集中)。
- 2 か月のデモ成績(塊別 Brier < 0.24、期待値 > 0)を見て実口座への移行基準を決める。実口座は 0.25% から。
- 最小ロットで建てられない 7 銘柄の扱い(口座残高を増やすか、予測専用にするか)。
