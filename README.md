# DynamoDB CRUD 数学的レビュー PoC

AWS接続なし。Python 3.13.5 / Z3 4.13.3.0 (Linux native libz3) で検証。Macでは z3-solver の Python API を利用する実装も同梱（この環境では未実行）。

## 実行（Mac、uv使用）

```bash
uv run --with z3-solver python verify.py
uv run --with fastapi --with uvicorn uvicorn api:app --host 127.0.0.1 --port 8000
```

APIの実行後、ブラウザで http://127.0.0.1:8000/docs を開くか、別のターミナルで:

```bash
curl -i -X POST http://127.0.0.1:8000/users/1/records/10 -H 'X-Actor: 1' -H 'X-Authenticated: true' -H 'Content-Type: application/json' -d '{"data":"AWSのメモ"}'
curl -i http://127.0.0.1:8000/users/1/records/10 -H 'X-Actor: 1' -H 'X-Authenticated: true'
curl -i -X DELETE http://127.0.0.1:8000/users/1/records/10 -H 'X-Actor: 1' -H 'X-Authenticated: true'
```

認証ヘッダーはシミュレーション専用。実際の認証ではありません。実運用禁止。

## ファイル
- service.py: CRUD処理と辞書で実装した FakeTable
- api.py: FastAPI の REST API
- verify.py: 記号実行器、SMT上の DynamoDB モデル、独立した仕様、12個の固定テスト、意図的な8変異と正常なリファクタリング
- results.txt: 検証ログ（実測）
- api_results.txt: FastAPI TestClient の登録・取得・削除実測ログ

## 原理

同じCRUD関数へ SymbolicTable を注入する。DBは複合キー `(PK, SK)` を `absent` または `row(text)` に写す SMT 配列。`select` と `store` で読み書きし、`if` の分岐を再実行で列挙。各経路について「HTTPステータス、返却文字列、更新後のDB全体のどれかが仕様と異なる」となる条件を論理和にして Z3 へ渡す。SAT の反例は FakeTable で実際に再実行し、仕様との差を assert で確認。

対象: 正の整数ID、文字列のデータ、任意の初期DB（抽象配列）、1回のCRUD処理、認証済みフラグ、DB障害フラグ。DB障害は操作前に確実に失敗し、同一リクエスト中一定と仮定。書き込みの成功/失敗は単一項目の原子的操作。結果整合性、同時更新、部分障害・タイムアウト、IAM、実SDK、HTTP層、DynamoDBのサイズ制約等は証明していない。任意のPythonに対応する記号実行器ではない。信頼済みの同梱ソース専用（exec を使用）。

正常系も含めた比較は小規模な意図的変異実験。通常テストを追加すれば同じ反例を検出可能。AIモデルの実際のバグ率や数学的検証の一般的な優位性を示すものではない。

公式資料:
- https://docs.aws.amazon.com/ja_jp/amazondynamodb/latest/developerguide/Expressions.ConditionExpressions.html
- https://microsoft.github.io/z3guide/docs/theories/Arrays/

## 再実行ログ・注意事項

- `results-rerun.txt` は記事作成時に同じLinux環境で再実行したログです。反例や実行時間は環境によって変わることがあります。
- `requirements.txt` は依存関係の一覧です。Python版Z3の経路はこの環境では未実行です。
- `verify.py` は同梱の信頼済みコードを `exec` で実行します。外部から受け取った任意のコードを実行する用途には使用しないでください。
