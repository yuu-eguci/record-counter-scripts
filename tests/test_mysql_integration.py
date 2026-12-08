"""本物の MySQL / MariaDB に対して CLI を実行するテストです。

環境変数 MYSQL_TEST_HOST があるときだけ動きます (CI では DB のコンテナを立てて実行します)。
使い捨ての DB サーバに向けてください。テスト用の DB とユーザは毎回ランダムな名前で作り、
既存のものには触れず、作ったものだけを消します。
"""

import json
import os
import secrets
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pymysql
import pytest

import CountMysql

ROOT = Path(__file__).resolve().parent.parent
HOST = os.environ.get('MYSQL_TEST_HOST')
ROOT_PASSWORD = os.environ.get('MYSQL_TEST_ROOT_PASSWORD', '')
SUFFIX = secrets.token_hex(4)
DB = f'rcs_it_{SUFFIX}'
USER = f'rcs_r_{SUFFIX}'
PARTIAL_USER = f'rcs_p_{SUFFIX}'
PASSWORD = secrets.token_urlsafe(16)

pytestmark = pytest.mark.skipif(not HOST, reason='MYSQL_TEST_HOST が未設定')


def root_connection():
    return pymysql.connect(
        host=HOST, user='root', password=ROOT_PASSWORD, charset='utf8mb4', autocommit=True
    )


@contextmanager
def owned(create_sql, drop_sql):
    """create_sql で作ったものだけを、終わったら drop_sql で消します。"""
    # IF NOT EXISTS は付けません。同じ名前があれば作成に失敗し、既存のものには触れません。
    with root_connection() as con, con.cursor() as cur:
        cur.execute(create_sql)
    try:
        yield
    finally:
        with root_connection() as con, con.cursor() as cur:
            cur.execute(drop_sql)


@pytest.fixture(scope='module')
def database():
    with (
        owned(f'CREATE DATABASE {DB} CHARACTER SET utf8mb4', f'DROP DATABASE {DB}'),
        owned(f"CREATE USER '{USER}'@'%' IDENTIFIED BY '{PASSWORD}'", f"DROP USER '{USER}'@'%'"),
    ):
        with root_connection() as con, con.cursor() as cur:
            cur.execute(f'USE {DB}')
            cur.execute('CREATE TABLE `a``b` (id INT)')
            cur.execute('INSERT INTO `a``b` VALUES (1), (2)')
            cur.execute('CREATE TABLE `日本語` (id INT)')
            cur.execute('INSERT INTO `日本語` VALUES (1), (2), (3)')
            cur.execute('CREATE TABLE `with space; DROP TABLE x` (id INT)')
            cur.execute('CREATE VIEW v AS SELECT * FROM `a``b`')
            cur.execute(f"GRANT SELECT ON {DB}.* TO '{USER}'@'%'")
        yield


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(ROOT / 'CountMysql.py'), '--host', HOST, '--user', USER, '--db', DB]
        + list(args),
        capture_output=True,
        text=True,
        env={**os.environ, 'MYSQL_PASSWORD': PASSWORD},
        check=False,
    )


def test_counts_tables_with_unusual_names(database):
    result = run_cli('--json')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'a`b': 2, 'with space; DROP TABLE x': 0, '日本語': 3}


def test_verbose_reports_progress_on_stderr(database):
    result = run_cli('--json', '--verbose')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'a`b': 2, 'with space; DROP TABLE x': 0, '日本語': 3}
    assert [line.split(' (')[0] for line in result.stderr.splitlines()] == [
        'a`b: 2',
        'with space; DROP TABLE x: 0',
        '日本語: 3',
    ]


def test_session_is_read_only(database):
    settings = {'host': HOST, 'user': 'root', 'password': ROOT_PASSWORD, 'db': DB}
    with CountMysql.Counter({**settings, 'charset': 'utf8mb4'}) as counter:
        with counter.connection.cursor() as cur, pytest.raises(pymysql.MySQLError) as exc:
            cur.execute('INSERT INTO `a``b` VALUES (9)')
    assert exc.value.args[0] == 1792


def test_login_with_cold_password_cache(database):
    # MySQL 8 の caching_sha2_password は、キャッシュが空だと TLS なしでは RSA で
    # パスワードを送ります。PyMySQL 1.2.3 はこの経路で落ちるので、
    # CI では TLS なしのサーバでも試します。
    # FLUSH PRIVILEGES はほかのユーザのキャッシュも消すので、テスト用ユーザだけ作り直します。
    with root_connection() as con, con.cursor() as cur:
        cur.execute(f"ALTER USER '{USER}'@'%' IDENTIFIED BY '{PASSWORD}'")
    result = run_cli('--json')
    assert result.returncode == 0, result.stderr


def test_lock_wait_timeout(database):
    with root_connection() as con, con.cursor() as cur:
        cur.execute(f'LOCK TABLES {DB}.`日本語` WRITE')
        result = run_cli('--lock-wait-timeout', '1')
        cur.execute('UNLOCK TABLES')
    assert result.returncode == 1
    assert '1205' in result.stderr


def test_visible_but_unreadable_table_stops_with_error(database):
    # INSERT だけ許可したテーブルは SHOW TABLES に出るが、COUNT できません。
    create = f"CREATE USER '{PARTIAL_USER}'@'%' IDENTIFIED BY '{PASSWORD}'"
    with owned(create, f"DROP USER '{PARTIAL_USER}'@'%'"):
        with root_connection() as con, con.cursor() as cur:
            cur.execute(f"GRANT SELECT ON {DB}.`日本語` TO '{PARTIAL_USER}'@'%'")
            cur.execute(f"GRANT INSERT ON {DB}.`a``b` TO '{PARTIAL_USER}'@'%'")
        command = [sys.executable, str(ROOT / 'CountMysql.py'), '--host', HOST]
        command += ['--user', PARTIAL_USER, '--db', DB]
        env = {**os.environ, 'MYSQL_PASSWORD': PASSWORD}
        result = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
        excluded = subprocess.run(
            command + ['--json', '--exclude', 'a`b'],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    assert result.returncode == 1
    assert '1142' in result.stderr
    assert result.stdout == ''
    # SELECT できないテーブルを --exclude で外せば数えられます。
    assert excluded.returncode == 0, excluded.stderr
    assert json.loads(excluded.stdout) == {'日本語': 3}


def waiting_count_queries(cur):
    cur.execute(
        'SELECT COUNT(*) FROM information_schema.PROCESSLIST '
        "WHERE USER = %s AND INFO LIKE 'SELECT COUNT(*)%%'",
        (USER,),
    )
    return cur.fetchone()[0]


def test_interrupt_cancels_waiting_query(database):
    with root_connection() as con, con.cursor() as cur:
        cur.execute(f'LOCK TABLES {DB}.`日本語` WRITE')
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / 'CountMysql.py'), '--host', HOST]
            + ['--user', USER, '--db', DB],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, 'MYSQL_PASSWORD': PASSWORD},
        )
        try:
            for _ in range(100):
                if waiting_count_queries(cur):
                    break
                time.sleep(0.1)
            assert waiting_count_queries(cur) == 1
            proc.send_signal(signal.SIGINT)
            _, stderr = proc.communicate(timeout=10)
            time.sleep(0.5)
            remaining = waiting_count_queries(cur)
        finally:
            proc.kill()
            cur.execute('UNLOCK TABLES')
    assert proc.returncode == 130
    assert 'Traceback' not in stderr
    assert remaining == 0
