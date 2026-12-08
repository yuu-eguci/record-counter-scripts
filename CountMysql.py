"""Record Counter for Mysql"""

import argparse
import os
import time

import pymysql
import pymysql.cursors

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
    """MySQL の識別子としてクォートします。"""
    return '`' + name.replace('`', '``') + '`'


class Counter:
    """全テーブルの Count を表示します。
    アレだぜ、そもそも InnoDB が正確な値を出してくれればよかったんだけどな。"""

    def __init__(self, db_settings):
        tls = {}
        if db_settings.get('ssl_ca'):
            # CA 証明書でサーバ証明書を確かめながら、TLS で接続します。
            tls = {
                'ssl_ca': db_settings['ssl_ca'],
                'ssl_verify_cert': True,
                'ssl_verify_identity': bool(db_settings.get('ssl_verify_identity')),
            }
        self.connect_args = {
            'host': db_settings['host'],
            'port': db_settings.get('port', 3306),
            'user': db_settings['user'],
            'password': db_settings['password'],
            'database': db_settings['db'],
            'charset': db_settings['charset'],
            'cursorclass': pymysql.cursors.DictCursor,
            **tls,
        }
        self.connection = pymysql.connect(**self.connect_args)
        self.db_settings = db_settings

        # 数えるだけなので、誤って書き込まないようセッションを読み取り専用にします。
        try:
            with self.connection.cursor() as cursor:
                cursor.execute('SET SESSION TRANSACTION READ ONLY')
                # 自動コミットしない 1 つのトランザクションで数えるので、REPEATABLE READ にして
                # 全テーブルを同じスナップショットで数えます (サーバが READ COMMITTED でも)。
                cursor.execute('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ')
                # ロック待ちの上限 (秒)。指定がなければサーバの設定のまま待ちます。
                if db_settings.get('lock_wait_timeout'):
                    cursor.execute(
                        'SET SESSION lock_wait_timeout = %s', (db_settings['lock_wait_timeout'],)
                    )
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        """接続を閉じます。"""
        self.connection.close()

    def cancel(self):
        """実行中のクエリを、別の接続からサーバ側でも取り消します。できたかどうかを返します。"""
        # 応答しないサーバで止まらないよう、どの段階にも 3 秒の上限を付けます。
        timeouts = {'connect_timeout': 3, 'read_timeout': 3, 'write_timeout': 3}
        try:
            con = pymysql.connect(**{**self.connect_args, **timeouts})
            try:
                with con.cursor() as cursor:
                    cursor.execute('KILL QUERY %s', (self.connection.thread_id(),))
            finally:
                con.close()
        except pymysql.MySQLError, OSError:
            return False
        return True

    def count_tables(self, include=(), exclude=(), progress=None):
        """Top level method."""

        counts = {}
        for table in select_tables(self.get_tables(), include, exclude):
            started = time.monotonic()
            counts[table] = self.get_count(table)
            if progress:
                progress(table, counts[table], time.monotonic() - started)
        return counts

    def get_tables(self):
        """Get table names list."""

        with self.connection.cursor() as cursor:
            cursor.execute("SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'")
            rows = cursor.fetchall()

        # こういう形式になってるからテーブル名だけにするよ。 (VIEW は対象外)
        # [{'Tables_in_mashiro-db': 'account', 'Table_type': 'BASE TABLE'},
        #  {'Tables_in_mashiro-db': 'authorizedip', 'Table_type': 'BASE TABLE'},]
        return [next(iter(row.values())) for row in rows]

    def get_count(self, table):
        """Returns the count of received table."""

        with self.connection.cursor() as cursor:
            cursor.execute(f'SELECT COUNT(*) AS count FROM {quote_identifier(table)}')  # noqa: S608
            row = cursor.fetchone()

        return row['count']


def int_in_range(low, high):
    """low 以上 high 以下の整数だけを受け付ける argparse 用の型を返します。"""

    def parse(value):
        message = f'{low} から {high} の整数で指定してください'
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(message) from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(message)
        return number

    return parse


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='MySQL の全テーブルのレコード数を表示します。'
        'パスワードは環境変数 MYSQL_PASSWORD から読み込みます。'
    )
    parser.add_argument('--host', default='localhost', help='接続先 (既定: localhost)')
    parser.add_argument(
        '--port', type=int_in_range(1, 65535), default=3306, help='ポート番号 (既定: 3306)'
    )
    parser.add_argument('--user', required=True, help='DB ユーザ')
    parser.add_argument('--db', required=True, help='数える DB の名前')
    parser.add_argument(
        '--lock-wait-timeout',
        type=int_in_range(1, 31536000),
        help='ロック待ちの上限 (秒)。指定しなければサーバの設定のまま待ちます',
    )
    parser.add_argument(
        '--ssl-ca', help='この CA 証明書でサーバ証明書を確かめます (TLS 必須になります)'
    )
    parser.add_argument(
        '--ssl-verify-identity',
        action='store_true',
        help='サーバ証明書のホスト名も確かめます (--ssl-ca と一緒に使います)',
    )
    add_common_arguments(parser)
    parser.add_argument('--json', action='store_true', help='結果を JSON で出力します')
    args = parser.parse_args(argv)
    if args.ssl_ca and not os.path.isfile(args.ssl_ca):
        parser.error(f'CA 証明書ファイルが見つかりません: {shown(args.ssl_ca)}')
    if args.ssl_verify_identity and not args.ssl_ca:
        parser.error('--ssl-verify-identity は --ssl-ca と一緒に指定してください')

    password = os.environ.get('MYSQL_PASSWORD', '')
    try:
        # PyMySQL はパスワードを Latin-1 で送ります。パスワードそのものは表示しません。
        password.encode('latin-1')
    except UnicodeEncodeError:
        parser.exit(1, 'MYSQL_PASSWORD には Latin-1 の範囲の文字しか使えません\n')

    db_settings = {
        'host': args.host,
        'port': args.port,
        'user': args.user,
        'password': password,
        'db': args.db,
        # テーブル名を正しく受け取れるよう、接続の文字コードは utf8mb4 に固定します。
        'charset': 'utf8mb4',
        'lock_wait_timeout': args.lock_wait_timeout,
        'ssl_ca': args.ssl_ca,
        'ssl_verify_identity': args.ssl_verify_identity,
    }
    with stop_on_sigterm():
        run(parser, args, db_settings)


def run(parser, args, db_settings):
    """数えて結果を出力します。"""
    try:
        with Counter(db_settings) as counter:
            try:
                counts = counter.count_tables(
                    args.tables, args.exclude, print_progress if args.verbose else None
                )
            except KeyboardInterrupt:
                try:
                    cancelled = counter.cancel()
                except KeyboardInterrupt:
                    # 取り消している途中で、もう一度止められた場合です。
                    cancelled = False
                if not cancelled:
                    warn('サーバ側のクエリを取り消せませんでした')
                raise
    except KeyboardInterrupt:
        parser.exit(130, '中断しました\n')
    except pymysql.MySQLError as e:
        hint = ''
        if e.args and e.args[0] == 1045 and not os.environ.get('MYSQL_PASSWORD'):
            hint = 'ヒント: 環境変数 MYSQL_PASSWORD が設定されていません (または空です)\n'
        parser.exit(1, f'MySQL でエラーが発生しました: {shown(e)}\n' + hint)
    except OSError as e:
        # CA 証明書ファイルが壊れているなど、接続前の失敗です。
        parser.exit(1, f'MySQL に接続できませんでした: {shown(e)}\n')
    except UnicodeEncodeError as e:
        # ホスト名やユーザ名を送れる形にできなかった場合です。
        parser.exit(1, f'MySQL に接続できませんでした: {shown(e)}\n')
    if not counts:
        reason = ' (権限で見えないテーブルは数えません)'
        warn(empty_notice(args.db, args, reason))
    print_counts(counts, args.json)


if __name__ == '__main__':
    main()
