Record Counter Scripts
===

MySQL / SQLite のテーブルごとに、レコード数を数えるやつ。

- Docker: 対応!
- Python: 3.14!
- Linter: Ruff!
- Test: pytest!
- PyMySQL: 1.1.2!

## パッと実行してみたい

```bash
docker build -t record-counter-scripts .
docker run --rm record-counter-scripts
```

サンプル SQLite を作って、件数を表示する。自分の DB はまだ要らないよ。

```text
{'members': 3, 'orders': 2}
```

## 自分の DB を数える

Docker なしで使うなら、先に `pip install -r requirements.txt`。
`python` コマンドがない環境 (macOS とか) では `python3` に読み替えてね。

### SQLite

```bash
python CountSqlite.py path/to/db.sqlite3
```

読み取り専用で開く。ファイルがなくても勝手に作らない。

Docker で数えるなら、DB のあるフォルダを読み取り専用でマウントする。

```bash
docker run --rm -v "$PWD":/data:ro record-counter-scripts python CountSqlite.py /data/db.sqlite3
```

### MySQL

```bash
read -rs MYSQL_PASSWORD && export MYSQL_PASSWORD
python CountMysql.py --host localhost --port 3306 --user counter --db mydb
unset MYSQL_PASSWORD
```

最初にパスワードを入力してね。画面やシェル履歴に残さず、環境変数で渡す。
接続も読み取り専用。使う DB ユーザの権限は SELECT だけにしておくのがおすすめ。

### 共通

どちらも普通のテーブルだけを数える。ビューや SQLite の内部・仮想・シャドウテーブルは対象外。
数えるテーブルは `--tables 'order*'` や `--exclude huge_log` で絞れる。
結果をほかの処理に渡すなら `--json` を追加。

```bash
python CountSqlite.py --json path/to/db.sqlite3
```

WAL モードの DB、ロック待ち、TLS、Docker から MySQL につなぐ方法、終了コードとかの細かい話は [docs/usage.md](docs/usage.md) にまとめてある。

## MySQL の件数、これじゃダメなの?

```sql
SELECT TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES WHERE table_schema = 'mydb';
```

InnoDB の `TABLE_ROWS` は概算なんだよね。なので、このスクリプトは COUNT でちゃんと数える。
大きい DB だと時間はかかるので、そのへんは気をつけてね。

SQL Server 版は、接続方法でつまずいて作ってないｗ

## テストとか

```bash
docker run --rm record-counter-scripts pytest
docker run --rm record-counter-scripts ruff check .
docker run --rm record-counter-scripts ruff format --check .
```

Docker なしなら `pip install -r requirements-dev.txt` してから `pytest` とか。
本物の MySQL を使うテストは、環境変数 `MYSQL_TEST_HOST` を設定したときだけ動く。使い捨てのサーバに向けてね (テスト用の DB とユーザは毎回ランダムな名前で作って、作ったものだけ消す)。CI では MySQL 8.4 (TLS なしも) と MariaDB 11 で実行してる。
MySQL 8 の認証に必要な cryptography も同梱してあるよ。
