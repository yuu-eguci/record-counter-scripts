"""Record Counter for Sqlite"""

import argparse
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from count_common import (
    add_common_arguments,
    empty_notice,
    print_counts,
    print_progress,
    select_tables,
    shown,
    stop_on_sigterm,
    warn,
)


def quote_identifier(name):
    """SQLite の識別子としてクォートします。"""
    return '"' + name.replace('"', '""') + '"'


def is_wal_mode(dbname):
    """DB ファイルのヘッダから WAL モードかどうかを返します。"""
    try:
        with open(dbname, 'rb') as f:
            header = f.read(20)
    except OSError:
        return False
    return header.startswith(b'SQLite format 3\x00') and header[18] == 2


# ロールバックジャーナルの先頭 8 バイト。PERSIST モードの使い終わったジャーナルは 0 で埋められます。
JOURNAL_MAGIC = bytes.fromhex('d9d505f920a163d7')


def is_hot_journal(journal):
    """-journal にロールバックが必要なデータが残っていそうかを返します。"""
    try:
        with open(journal, 'rb') as f:
            return f.read(8) == JOURNAL_MAGIC
    except FileNotFoundError:
        return False
    except OSError:
        # 読めない (ディレクトリ、権限がないなど) ときは、残っているものとして扱います。
        return True


def check_unwritten_changes(real_path):
    """--immutable 用に、-wal や -journal に本体へ反映されていないデータがあればエラーにします。"""
    # immutable は -wal も -journal も読みません。
    # シンボリックリンクの場合、SQLite はリンク先の隣のファイルを見るので、そちらを確認します。
    wal = Path(f'{real_path}-wal')
    if wal.exists() and wal.stat().st_size > 0:
        raise sqlite3.OperationalError('-wal ファイルにデータがあるため --immutable は使えません')
    if is_hot_journal(Path(f'{real_path}-journal')):
        raise sqlite3.OperationalError(
            '-journal ファイルにデータがあるため --immutable は使えません'
        )


def file_state(real_path):
    """DB 本体が書き換わったかを比べるための、更新時刻・サイズ・inode・変更カウンタを返します。"""
    try:
        stat = os.stat(real_path)
        with open(real_path, 'rb') as f:
            # ヘッダの 24-27 バイト目は、書き込みのたびに増える変更カウンタです。
            counter = f.read(28)[24:28]
    except OSError as e:
        raise sqlite3.OperationalError(e.strerror or str(e)) from e
    return stat.st_mtime_ns, stat.st_size, stat.st_ino, counter


def hint_for(error, dbname, immutable=False):
    """よくある失敗に、対処のヒントを返します。"""
    name = getattr(error, 'sqlite_errorname', '')
    if name == 'SQLITE_CORRUPT' and immutable:
        return '更新中の DB だと --immutable では壊れて見えることがあります。外して試してください'
    if name == 'SQLITE_READONLY_ROLLBACK':
        return (
            '中断した書き込みのジャーナル (-journal) が残っています。'
            '書き込める場所で一度開くと復旧します'
        )
    if name in ('SQLITE_CANTOPEN', 'SQLITE_READONLY_DIRECTORY') and is_wal_mode(dbname):
        return (
            'WAL モードの DB は書き込めない場所だと開けません。'
            '更新中でなければ --immutable を付けてください'
        )
    return ''


def count_tables(dbname, immutable=False, include=(), exclude=(), progress=None):
    # PRAGMA table_list は 3.37 未満だとエラーにならず空になるため、先に確認します。
    if sqlite3.sqlite_version_info < (3, 37, 0):
        raise sqlite3.NotSupportedError(f'SQLite 3.37 以上が必要です: {sqlite3.sqlite_version}')

    path = Path(dbname)
    if path.is_dir():
        raise sqlite3.OperationalError('ディレクトリです。DB ファイルを指定してください')
    if path.exists() and not path.is_file():
        raise sqlite3.OperationalError('通常のファイルではありません')

    # 読み取り専用で接続します。ファイルが無くても新規作成しません。
    real_path = path.resolve()
    # FIFO などがあると SQLite が開くときに止まってしまうので、先に確かめます。
    for suffix in ('-wal', '-journal', '-shm'):
        side = f'{real_path}{suffix}'
        if os.path.lexists(side) and not os.path.isfile(side):
            raise sqlite3.OperationalError(f'{suffix} が通常のファイルではありません')
    uri = real_path.as_uri() + '?mode=ro'
    if immutable:
        check_unwritten_changes(real_path)
        before = file_state(real_path)
        uri += '&immutable=1'
    with closing(sqlite3.connect(uri, uri=True)) as con:
        # 1 つの読み取りトランザクションにまとめ、全テーブルを同じ時点のデータで数えます。
        con.execute('BEGIN')
        # 通常のテーブルだけを対象にします (SQLite 3.37 以上)。
        # 仮想テーブル (virtual)、シャドウテーブル (shadow)、ビュー (view) と
        # SQLite 内部テーブル (sqlite_sequence など) は対象外です。
        tables = sorted(
            name
            for _, name, kind, *_ in con.execute('PRAGMA main.table_list')
            if kind == 'table' and not name.startswith('sqlite_')
        )
        tables = select_tables(tables, include, exclude)

        # 各テーブルに count をかけます。
        counts = {}
        for table in tables:
            started = time.monotonic()
            sql = f'SELECT COUNT(*) FROM {quote_identifier(table)}'  # noqa: S608
            counts[table] = con.execute(sql).fetchone()[0]
            if progress:
                progress(table, counts[table], time.monotonic() - started)
    if immutable:
        # immutable は書き込みに気づけないので、数え終わってから変わっていないかを確かめます。
        check_unwritten_changes(real_path)
        if file_state(real_path) != before:
            raise sqlite3.OperationalError(
                '数えている間に DB が書き換わりました。--immutable を外して試してください'
            )
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description='SQLite の全テーブルのレコード数を表示します。')
    parser.add_argument('dbname', help='SQLite ファイルのパス')
    parser.add_argument('--json', action='store_true', help='結果を JSON で出力します')
    parser.add_argument(
        '--immutable',
        action='store_true',
        help='更新されない DB として開きます (書き込めない場所の WAL モード DB 向け)',
    )
    add_common_arguments(parser)
    args = parser.parse_args(argv)
    if not args.dbname:
        parser.error('SQLite ファイルのパスが空です')
    with stop_on_sigterm():
        run(parser, args)


def run(parser, args):
    """数えて結果を出力します。"""
    try:
        counts = count_tables(
            args.dbname,
            args.immutable,
            args.tables,
            args.exclude,
            print_progress if args.verbose else None,
        )
    except KeyboardInterrupt:
        parser.exit(130, '中断しました\n')
    except sqlite3.DatabaseError as e:
        hint = hint_for(e, args.dbname, args.immutable)
        message = f'{shown(args.dbname)} を処理できませんでした: {shown(e)}\n'
        parser.exit(1, message + (f'ヒント: {hint}\n' if hint else ''))
    if not counts:
        # 0 バイトのファイルも空の DB として開けるので、パスの打ち間違いに気づけるようにします。
        empty = Path(args.dbname).stat().st_size == 0
        note = ' (ファイルが 0 バイトです)' if empty else ''
        warn(empty_notice(args.dbname, args, note))
    print_counts(counts, args.json)


if __name__ == '__main__':
    main()
