"""動作確認用のサンプル SQLite を作成します。"""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from count_common import shown, stop_on_sigterm

# サンプル DB の目印として、ヘッダの application_id に入れる値です ('RCS1')。
APPLICATION_ID = 0x52435331

SQL = """
CREATE TABLE members (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);
INSERT INTO members (name) VALUES ('alice'), ('bob'), ('carol');
CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER);
INSERT INTO orders (member_id) VALUES (1), (2);
"""

SIDE_FILES = ('-wal', '-journal', '-shm')


def is_sample_db(path):
    """このスクリプトで作ったサンプル DB のままかを、目印・テーブル構成・件数で判定します。"""
    # FIFO などを open すると止まってしまうので、通常のファイルだけを見ます。
    if not path.is_file():
        return False
    try:
        with open(path, 'rb') as f:
            header = f.read(72)
    except OSError:
        return False
    if not (
        header.startswith(b'SQLite format 3\x00')
        and int.from_bytes(header[68:72], 'big') == APPLICATION_ID
    ):
        return False
    # immutable で開くので、判定のために -wal や -shm を作ることはありません。
    uri = path.resolve().as_uri() + '?mode=ro&immutable=1'
    try:
        with closing(sqlite3.connect(uri, uri=True)) as con:
            names = {name for (name,) in con.execute('SELECT name FROM sqlite_master')}
            if names != {'members', 'orders', 'sqlite_sequence'}:
                return False
            members = con.execute('SELECT COUNT(*) FROM members').fetchone()[0]
            orders = con.execute('SELECT COUNT(*) FROM orders').fetchone()[0]
    except sqlite3.DatabaseError:
        return False
    return (members, orders) == (3, 2)


def create_sample(path):
    """同じフォルダの一時ファイルにサンプルを作り、path に置き換えます。"""
    fd, tmp = tempfile.mkstemp(prefix='.sample-', suffix='.sqlite3', dir=path.parent)
    os.close(fd)
    tmp = Path(tmp)
    # mkstemp は 0600 で作るので、SQLite が普通に作るときと同じ 0644 (umask を反映) にします。
    umask = os.umask(0)
    os.umask(umask)
    tmp.chmod(0o644 & ~umask)
    try:
        # URI にして開くので、'file:' や ':memory:' で始まる名前も普通のファイル名になります。
        uri = tmp.resolve().as_uri() + '?mode=rw'
        with closing(sqlite3.connect(uri, uri=True)) as con, con:
            con.execute(f'PRAGMA application_id = {APPLICATION_ID:d}')
            con.executescript(SQL)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='サンプル SQLite を作成します。'
        '既存ファイルはサンプル DB のときだけ作り直します。'
    )
    parser.add_argument('dbname', help='作成する SQLite ファイルのパス')
    args = parser.parse_args(argv)
    if not args.dbname:
        parser.error('作成する SQLite ファイルのパスが空です')

    path = Path(args.dbname)
    # 残っている -wal などは、別の DB の未反映のデータかもしれないので消しません。
    for suffix in SIDE_FILES:
        if os.path.lexists(f'{path}{suffix}'):
            parser.exit(1, f'{shown(args.dbname + suffix)} が残っているので作成しません\n')
    # 本物の DB をうっかり消さないよう、サンプル DB 以外は上書きしません。
    if os.path.lexists(path) and not is_sample_db(path):
        message = f'{shown(args.dbname)} はサンプル DB ではないので上書きしません。'
        parser.exit(1, message + '別のパスを指定してください\n')

    try:
        # docker stop (SIGTERM) で止められても、一時ファイルを片付けてから終わります。
        with stop_on_sigterm():
            create_sample(path)
    except KeyboardInterrupt:
        parser.exit(130, '中断しました\n')
    except (sqlite3.Error, OSError) as e:
        parser.exit(1, f'{shown(args.dbname)} を作成できませんでした: {shown(e)}\n')


if __name__ == '__main__':
    main()
