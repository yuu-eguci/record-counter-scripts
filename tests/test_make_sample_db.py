import hashlib
import os
import signal
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

import make_sample_db
from CountSqlite import count_tables
from make_sample_db import APPLICATION_ID, main

ROOT = Path(__file__).resolve().parent.parent


def test_can_run_twice(tmp_path):
    db = str(tmp_path / 'sample.sqlite3')
    main([db])
    main([db])
    assert count_tables(db) == {'members': 3, 'orders': 2}


def test_refuses_to_overwrite_other_database(tmp_path, capsys):
    db = tmp_path / 'prod.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('CREATE TABLE customers (id INTEGER)')
        con.execute('INSERT INTO customers VALUES (1)')
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert 'prod.sqlite3' in capsys.readouterr().err
    assert count_tables(str(db)) == {'customers': 1}


def test_refuses_to_overwrite_non_database_file(tmp_path):
    path = tmp_path / 'notes.txt'
    path.write_text('important')
    with pytest.raises(SystemExit) as exc:
        main([str(path)])
    assert exc.value.code == 1
    assert path.read_text() == 'important'


def test_refuses_real_database_with_same_table_names(tmp_path):
    db = tmp_path / 'shop.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('CREATE TABLE members (id INTEGER)')
        con.execute('CREATE TABLE orders (id INTEGER)')
        con.executemany('INSERT INTO members VALUES (?)', [(i,) for i in range(1000)])
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert count_tables(str(db)) == {'members': 1000, 'orders': 0}


def test_refusing_wal_database_leaves_no_new_files(tmp_path):
    db = tmp_path / 'realw.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('CREATE TABLE t (id INTEGER)')
    with pytest.raises(SystemExit):
        main([str(db)])
    assert sorted(p.name for p in tmp_path.iterdir()) == ['realw.sqlite3']


def test_missing_parent_directory_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path / 'nope' / 'sample.sqlite3')])
    assert exc.value.code == 1
    assert 'sample.sqlite3' in capsys.readouterr().err


def test_refuses_real_database_with_same_marker(tmp_path):
    db = tmp_path / 'marked.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute(f'PRAGMA application_id = {APPLICATION_ID}')
        con.execute('CREATE TABLE important (id INTEGER)')
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert count_tables(str(db)) == {'important': 0}


def test_refuses_non_database_with_marker_bytes(tmp_path):
    path = tmp_path / 'fake.sqlite3'
    header = bytearray(b'SQLite format 3\x00' + b'\x00' * 84)
    header[68:72] = APPLICATION_ID.to_bytes(4, 'big')
    path.write_bytes(bytes(header) + b'precious data')
    with pytest.raises(SystemExit) as exc:
        main([str(path)])
    assert exc.value.code == 1
    assert path.read_bytes().endswith(b'precious data')


def test_empty_path_is_usage_error():
    with pytest.raises(SystemExit) as exc:
        main([''])
    assert exc.value.code == 2


def test_refusal_message_tells_how_to_recreate(tmp_path, capsys):
    path = tmp_path / 'notes.txt'
    path.write_text('important')
    with pytest.raises(SystemExit):
        main([str(path)])
    assert '別のパスを指定してください' in capsys.readouterr().err


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_script(*args, cwd):
    return subprocess.run(
        [sys.executable, str(ROOT / 'make_sample_db.py'), *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=10,
        check=False,
    )


def test_file_uri_like_path_does_not_touch_real_database(tmp_path):
    real = tmp_path / 'real.sqlite3'
    with closing(sqlite3.connect(real)) as con, con:
        con.execute('CREATE TABLE important (id INTEGER)')
    before = sha(real)
    run_script('file:real.sqlite3', cwd=tmp_path)
    assert sha(real) == before


def test_leftover_wal_next_to_missing_path_is_kept(tmp_path, capsys):
    wal = tmp_path / 'moved.sqlite3-wal'
    wal.write_bytes(b'committed rows that were not checkpointed')
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path / 'moved.sqlite3')])
    assert exc.value.code == 1
    assert wal.read_bytes() == b'committed rows that were not checkpointed'
    assert not (tmp_path / 'moved.sqlite3').exists()


def test_refuses_marked_database_with_other_data(tmp_path):
    db = tmp_path / 'marked.sqlite3'
    main([str(db)])
    with closing(sqlite3.connect(db)) as con, con:
        con.executemany('INSERT INTO members (name) VALUES (?)', [('x',)] * 10)
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert count_tables(str(db))['members'] == 13


def test_fifo_is_refused_without_hanging(tmp_path):
    os.mkfifo(tmp_path / 'fifo.sqlite3')
    result = run_script('fifo.sqlite3', cwd=tmp_path)
    assert result.returncode == 1


def test_shm_directory_keeps_existing_sample(tmp_path):
    db = tmp_path / 'sample.sqlite3'
    main([str(db)])
    before = sha(db)
    (tmp_path / 'sample.sqlite3-shm').mkdir()
    result = run_script('sample.sqlite3', cwd=tmp_path)
    assert result.returncode == 1
    assert 'Traceback' not in result.stderr
    assert sha(db) == before


def test_no_temporary_files_are_left(tmp_path):
    main([str(tmp_path / 'sample.sqlite3')])
    main([str(tmp_path / 'sample.sqlite3')])
    assert [p.name for p in tmp_path.iterdir()] == ['sample.sqlite3']


def test_control_characters_in_path_are_escaped(tmp_path):
    result = run_script('x\x1b[2J/y.sqlite3', cwd=tmp_path)
    assert result.returncode == 1
    assert '\x1b' not in result.stderr


def test_unreadable_existing_file_is_refused(tmp_path, monkeypatch):
    db = tmp_path / 'unreadable.sqlite3'
    db.write_bytes(b'secret')

    def denied(*args, **kwargs):
        raise PermissionError(13, 'Permission denied')

    monkeypatch.setattr(make_sample_db, 'open', denied, raising=False)
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert db.read_bytes() == b'secret'


def test_created_file_follows_umask(tmp_path):
    old = os.umask(0o022)
    try:
        main([str(tmp_path / 'sample.sqlite3')])
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / 'sample.sqlite3').stat().st_mode) == 0o644


def test_sigterm_while_creating_leaves_no_temporary_file(tmp_path, monkeypatch, capsys):
    def terminated(self, target):
        # 一時ファイルを置き換える直前に docker stop (SIGTERM) されたことにします。
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(make_sample_db.Path, 'replace', terminated)
    old_handler = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit) as exc:
            main([str(tmp_path / 'sample.sqlite3')])
    finally:
        signal.signal(signal.SIGTERM, old_handler)
    assert exc.value.code == 130
    assert list(tmp_path.iterdir()) == []
