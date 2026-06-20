# 倉庫日報・請求MVP

倉庫業務のWMS取込を起点に、日報集計、締め、月次請求明細の作成までを一気通貫で処理するMVPです。

## 起動

```powershell
python app.py
```

ブラウザで `http://127.0.0.1:8000` を開きます。初回起動時に `data/app.db` が作成され、サンプル荷主 `ACME` と単価ルールが投入されます。

## 主な機能

- 荷主の登録・停止管理
- 単価、固定額、最低請求額を持つ請求ルール管理
- CSV / xlsx のWMS取込
- ファイルSHA256と行ハッシュによる重複検知
- 未登録荷主、不正日付、不正数量、工程種別不正のエラー管理
- 日報の自動集計と締め
- 締め済み日報からの月次請求生成
- 請求明細への手動調整
- 監査ログ

## WMS取込フォーマット

`samples/wms_sample.csv` を参照してください。列名は以下に対応しています。

| 列 | 内容 |
| --- | --- |
| client_code | 荷主コード |
| client_name | 荷主名 |
| work_date | 作業日、YYYY-MM-DD |
| slip_no | 伝票番号 |
| sku | SKU |
| quantity | 数量 |
| operation | `shipment`, `receipt`, `picking`, `packing` |

## API

- `POST /api/imports`
- `GET /api/bootstrap`
- `POST /api/daily-reports/generate`
- `POST /api/daily-reports/close`
- `GET /api/daily-reports`
- `GET /api/daily-reports/:id`
- `POST /api/invoice-runs`
- `GET /api/invoice-runs`
- `GET /api/invoice-runs/:id`
- `POST /api/invoice-adjustments`
- `GET /api/errors`
- `GET /api/audit-logs`

画面は `GET /api/bootstrap` で一覧をまとめて取得します。
