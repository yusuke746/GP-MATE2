# GP-MATE2

AI が毎日 20 銘柄に 10 営業日先の方向確率を出し、機械が建てて、毎日採点する自動売買システム(XM MT5、KIWAMI 口座)。
設計書: 「GP-MATE 現状設計書と次期方針」の「推奨する次期設計(11/23 合意版)」。

現在の範囲は **週 1: データ層・AI 予測・採点**。発注コードはまだ無い。

## 仕組み

1 日 1 回、日足確定後(XM サーバー 00:00 = JST 07:00 ごろ)に `scripts/run_daily.py` が走る。

1. **データパック** (`gpmate2/data/pack.py`): MT5 の確定日足から価格構造(ATR 単位の SMA 乖離・モメンタム・20 日高安・トレンド)、スプレッドとスワップから 10 日保有コスト(ATR 単位)、FRED(2 年・10 年・実質金利・BEI・HY スプレッド・政策金利)、Yahoo(当日利回り・VIX と VIX3M・DXY・銅)、CFTC COT(通貨・株指数・金銀・原油の投機筋ネット、2 年パーセンタイル)、経済カレンダー(72 時間以内のイベント)、先物カーブ(原油・VIX・指数)、見出し(塊ごとの Google News + FX ワイヤー)。`logs/packs/<bar_date>.json` に保存され、どの予測も入力を再現できる。
2. **予測** (`gpmate2/forecast/`): 相関の塊(米株・日欧株・貴金属・原油・ドル・円・クロス)ごとに 1 回 LLM を呼ぶ。出力は銘柄ごとの `p_up_10d`、`confidence`、根拠 3 つ、無効化条件、使った入力キー。`logs/forecasts.jsonl` に追記(同じ日・同じ銘柄は二重に出さない)。
3. **採点** (`gpmate2/scoring/`): 10 営業日たった予測を確定終値でラベル付けし、Brier・確信のある予測の的中率・ATR 単位の平均リターンを全体/塊別/確信度別に集計。`logs/score_report.md`。

## 使い方

```
.venv\Scripts\python.exe scripts\check_sources.py      # 全データソースの疎通
.venv\Scripts\python.exe scripts\run_daily.py          # 本番の日次実行(予測あり)
.venv\Scripts\python.exe scripts\run_daily.py --no-llm # パックと採点だけ
.venv\Scripts\python.exe -m pytest                     # テスト(ネットワーク・MT5 不要)
```

## 銘柄と塊

`gpmate2/universe.py`。US500 / US100、JP225 / GER40 / UK100、GOLD / SILVER / XPTUSD、BRENT / OIL、EURUSD / GBPUSD / AUDUSD / NZDUSD / USDCAD / USDCHF、USDJPY / EURJPY / GBPJPY、EURGBP。COT の符号(円先物の買い = USDJPY 売り)も銘柄定義に持つ。

## 次の段階(週 2〜3)

ポートフォリオ構築(塊の枠・|p−0.5| ≥ 0.15・1 建玉 0.5%・塊 2%・全体 8%)、成行発注と災害 SL 3 ATR、10 日の時間決済と反転決済、ガードレール(高インパクト指標の 24 時間前は新規なし、50 日線逆行は確信 ≥ 0.70 のみ、コストの 3 倍未満は見送り、月間 −10% で停止)、Windows タスクスケジューラ登録。
