"""CLI を実際のプロセスとして起動して、出力と終了コードを確かめます。"""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def make_db(path, extra_tables=0):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute('CREATE TABLE "日本語" (id INTEGER)')
        con.execute('CREATE TABLE "😀" (id INTEGER)')
        con.execute('INSERT INTO "😀" VALUES (1)')
        for i in range(extra_tables):
            con.execute(f'CREATE TABLE t{i} (id INTEGER)')


def run(args, **env):
    return subprocess.run(
        [sys.executable, str(ROOT / 'CountSqlite.py'), *args],
        capture_output=True,
        env={**os.environ, **env},
        check=False,
    )


def test_json_on_ascii_stdout_is_escaped_json(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    result = run(['--json', str(db)], PYTHONIOENCODING='ascii')
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'日本語': 0, '😀': 1}


def test_pprint_on_ascii_stdout_does_not_crash(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    result = run([str(db)], PYTHONIOENCODING='ascii')
    assert result.returncode == 0, result.stderr
    assert b'\\u65e5' in result.stdout


def test_error_writes_nothing_to_stdout(tmp_path):
    result = run(['--json', str(tmp_path / 'missing.sqlite3')])
    assert result.returncode == 1
    assert result.stdout == b''


def test_closed_pipe_exits_quietly(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db, extra_tables=3000)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / 'CountSqlite.py'), '--json', str(db)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    proc.stdout.close()
    with proc.stderr:
        stderr = proc.stderr.read()
    proc.wait()
    assert proc.returncode == 1
    assert stderr == b''


def run_with_stdout(redirect, db):
    # sh でリダイレクトしてから CLI を起動します。
    return subprocess.run(
        [
            '/bin/sh',
            '-c',
            f'exec "$0" "$@" {redirect}',
            sys.executable,
            str(ROOT / 'CountSqlite.py'),
            db,
        ],
        capture_output=True,
        check=False,
    )


def test_closed_stdout_exits_with_message(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    result = run_with_stdout('>&-', str(db))
    assert result.returncode == 1
    assert b'Traceback' not in result.stderr
    assert result.stderr != b''


@pytest.mark.skipif(not Path('/dev/full').exists(), reason='/dev/full がない環境')
def test_full_disk_exits_with_message(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    result = run_with_stdout('>/dev/full', str(db))
    assert result.returncode == 1
    assert b'Traceback' not in result.stderr
    assert b'Errno 28' in result.stderr


def test_verbose_with_closed_stderr_keeps_stdout_clean(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    result = subprocess.run(
        ['/bin/sh', '-c', 'exec "$0" "$@" 2>&-', sys.executable, str(ROOT / 'CountSqlite.py')]
        + ['--json', '--verbose', '--tables', 'nomatch', str(db)],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {}


@pytest.mark.skipif(not Path('/dev/full').exists(), reason='/dev/full がない環境')
def test_verbose_with_unwritable_stderr_still_prints_result(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    result = subprocess.run(
        [
            '/bin/sh',
            '-c',
            'exec "$0" "$@" 2>/dev/full',
            sys.executable,
            str(ROOT / 'CountSqlite.py'),
        ]
        + ['--json', '--verbose', str(db)],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {'日本語': 0, '😀': 1}


def test_control_characters_in_messages_are_escaped(tmp_path):
    db = tmp_path / 'evil.sqlite3'
    with closing(sqlite3.connect(db)) as con:
        con.execute('CREATE TABLE t (id INTEGER)')
        con.commit()
        con.execute('PRAGMA writable_schema = ON')
        con.execute(
            "INSERT INTO sqlite_master VALUES ('table', ?, 'x', 0, 'garbage')",
            ('\x1b[31mRED\x1b]0;PWN\x07',),
        )
        con.commit()
    for path in (db, tmp_path / 'missing\x1b[2J.sqlite3'):
        result = run([str(path)])
        assert result.returncode == 1
        assert b'\x1b' not in result.stderr
        assert b'\x07' not in result.stderr
