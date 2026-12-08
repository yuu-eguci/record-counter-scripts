import json
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

import CountSqlite
from CountSqlite import count_tables, hint_for, main, quote_identifier


def make_db(path):
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE "we""ird; DROP TABLE x" (id INTEGER PRIMARY KEY AUTOINCREMENT)')
        con.execute('INSERT INTO "we""ird; DROP TABLE x" DEFAULT VALUES')
        con.execute('CREATE TABLE "select" (id INTEGER)')
    con.close()


def test_quote_identifier():
    assert quote_identifier('a"b') == '"a""b"'


def test_count_tables_quotes_names_and_skips_internal(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    assert count_tables(str(db)) == {'select': 0, 'we"ird; DROP TABLE x': 1}


def test_count_tables_path_with_special_chars(tmp_path):
    db = tmp_path / 'a ?#%.sqlite3'
    make_db(db)
    assert count_tables(str(db))['select'] == 0


def test_missing_file_is_not_created(tmp_path):
    db = tmp_path / 'missing.sqlite3'
    with pytest.raises(sqlite3.OperationalError):
        count_tables(str(db))
    assert not db.exists()


def test_read_only(tmp_path):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    before = db.read_bytes()
    count_tables(str(db))
    assert db.read_bytes() == before


def test_main_prints_counts(tmp_path, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    main([str(db)])
    assert "'select': 0" in capsys.readouterr().out


def test_virtual_tables_are_excluded(tmp_path):
    db = tmp_path / 'test.sqlite3'
    with closing(sqlite3.connect(db)) as con:
        con.execute('CREATE VIRTUAL TABLE v USING fts5(x)')
        con.execute('CREATE VIEW w AS SELECT 1')
    assert count_tables(str(db)) == {}


def test_real_table_with_shadow_like_name_is_counted(tmp_path):
    db = tmp_path / 'test.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('CREATE VIRTUAL TABLE v USING fts5(x)')
        con.execute('CREATE TABLE v_extra (id INTEGER)')
        con.execute('CREATE TABLE v_datax (id INTEGER)')
        con.execute('INSERT INTO v_extra VALUES (1)')
    assert count_tables(str(db)) == {'v_datax': 0, 'v_extra': 1}


def test_main_missing_file_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path / 'missing.sqlite3')])
    assert exc.value.code == 1
    assert 'missing.sqlite3' in capsys.readouterr().err


def test_main_not_a_database_exits_with_message(tmp_path, capsys):
    db = tmp_path / 'x.sqlite3'
    db.write_bytes(b'hello' * 100)
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert 'x.sqlite3' in capsys.readouterr().err


def test_old_sqlite_is_rejected(tmp_path, monkeypatch, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 36, 0))
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert '3.37' in capsys.readouterr().err


def test_main_json_output(tmp_path, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('CREATE TABLE "日本語" (id INTEGER)')
    main(['--json', str(db)])
    out = capsys.readouterr().out
    assert json.loads(out) == {'select': 0, 'we"ird; DROP TABLE x': 1, '日本語': 0}
    assert '日本語' in out


def test_main_default_output_is_pprint(tmp_path, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    main([str(db)])
    assert capsys.readouterr().out == "{'select': 0, 'we\"ird; DROP TABLE x': 1}\n"


def test_counts_committed_rows_still_in_wal(tmp_path):
    db = tmp_path / 'wal.sqlite3'
    with closing(sqlite3.connect(db)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('CREATE TABLE t (id INTEGER)')
        writer.executemany('INSERT INTO t VALUES (?)', [(1,), (2,), (3,)])
        writer.commit()
        assert (tmp_path / 'wal.sqlite3-wal').stat().st_size > 0
        assert count_tables(str(db)) == {'t': 3}


def test_empty_database_returns_empty_dict(tmp_path):
    db = tmp_path / 'empty.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('PRAGMA user_version = 1')
    assert count_tables(str(db)) == {}


def make_wal_db(path):
    with closing(sqlite3.connect(path)) as con, con:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('CREATE TABLE t (id INTEGER)')
        con.execute('INSERT INTO t VALUES (1)')


def test_immutable_reads_closed_wal_database(tmp_path):
    db = tmp_path / 'wal.sqlite3'
    make_wal_db(db)
    assert not (tmp_path / 'wal.sqlite3-wal').exists()
    assert count_tables(str(db), immutable=True) == {'t': 1}
    assert sorted(p.name for p in tmp_path.iterdir()) == ['wal.sqlite3']


def test_immutable_is_refused_while_wal_has_data(tmp_path, capsys):
    db = tmp_path / 'wal.sqlite3'
    with closing(sqlite3.connect(db)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('CREATE TABLE t (id INTEGER)')
        writer.commit()
        with pytest.raises(SystemExit) as exc:
            main(['--immutable', str(db)])
    assert exc.value.code == 1
    assert '-wal' in capsys.readouterr().err


def test_directory_is_reported_clearly(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main([str(tmp_path)])
    assert exc.value.code == 1
    assert 'ディレクトリ' in capsys.readouterr().err


def test_empty_path_is_usage_error(capsys):
    with pytest.raises(SystemExit) as exc:
        main([''])
    assert exc.value.code == 2


HOT_JOURNAL_CODE = (
    'import os, sqlite3, sys\n'
    'c = sqlite3.connect(sys.argv[1])\n'
    'c.execute("CREATE TABLE t (id INTEGER)")\n'
    'c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(20000)])\n'
    'c.commit()\n'
    'c.execute("PRAGMA cache_size=1")\n'
    'c.execute("BEGIN")\n'
    'c.execute("DELETE FROM t")\n'
    'c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(50000)])\n'
    'os._exit(0)\n'
)


def make_hot_journal_db(db):
    # 書き込み途中でプロセスが落ちた状態 (ホットジャーナルが残った状態) を作ります。
    subprocess.run([sys.executable, '-c', HOT_JOURNAL_CODE, str(db)], check=True)


def test_hot_journal_gets_hint(tmp_path, capsys):
    db = tmp_path / 'hot.sqlite3'
    make_hot_journal_db(db)
    assert (tmp_path / 'hot.sqlite3-journal').exists()
    with pytest.raises(SystemExit) as exc:
        main([str(db)])
    assert exc.value.code == 1
    assert 'ジャーナル' in capsys.readouterr().err


def test_wal_in_read_only_place_gets_hint(tmp_path):
    db = tmp_path / 'wal.sqlite3'
    make_wal_db(db)
    error = sqlite3.OperationalError('unable to open database file')
    error.sqlite_errorname = 'SQLITE_CANTOPEN'
    assert '--immutable' in hint_for(error, str(db))
    assert hint_for(error, str(tmp_path / 'missing.sqlite3')) == ''


def test_all_tables_are_counted_in_one_snapshot(tmp_path, monkeypatch):
    db = tmp_path / 'pair.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('PRAGMA journal_mode=WAL')
        con.execute('CREATE TABLE a (id INTEGER)')
        con.execute('CREATE TABLE b (id INTEGER)')

    original = CountSqlite.quote_identifier
    written = []

    def write_while_counting(name):
        # 1 つ目のテーブルを数える直前に、別の接続で両方のテーブルへ書き込みます。
        if not written:
            with closing(sqlite3.connect(db)) as writer, writer:
                writer.execute('INSERT INTO a VALUES (1)')
                writer.execute('INSERT INTO b VALUES (1)')
            written.append(True)
        return original(name)

    monkeypatch.setattr(CountSqlite, 'quote_identifier', write_while_counting)
    assert count_tables(str(db)) == {'a': 0, 'b': 0}
    assert count_tables(str(db)) == {'a': 1, 'b': 1}


def test_immutable_is_refused_with_hot_journal(tmp_path, capsys):
    db = tmp_path / 'hot.sqlite3'
    make_hot_journal_db(db)
    with pytest.raises(SystemExit) as exc:
        main(['--immutable', str(db)])
    assert exc.value.code == 1
    assert '-journal' in capsys.readouterr().err


def test_immutable_checks_wal_of_symlink_target(tmp_path, capsys):
    real = tmp_path / 'real'
    real.mkdir()
    db = real / 'r.sqlite3'
    link = tmp_path / 'link.sqlite3'
    link.symlink_to(db)
    with closing(sqlite3.connect(db)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute('CREATE TABLE t (id INTEGER)')
        writer.execute('INSERT INTO t VALUES (1)')
        writer.commit()
        with pytest.raises(SystemExit) as exc:
            main(['--immutable', str(link)])
    assert exc.value.code == 1
    assert '-wal' in capsys.readouterr().err


def test_immutable_allows_non_hot_persist_journal(tmp_path):
    db = tmp_path / 'persist.sqlite3'
    with closing(sqlite3.connect(db)) as con, con:
        con.execute('PRAGMA journal_mode=PERSIST')
        con.execute('CREATE TABLE t (id INTEGER)')
        con.execute('INSERT INTO t VALUES (1)')
    assert (tmp_path / 'persist.sqlite3-journal').stat().st_size > 0
    assert count_tables(str(db), immutable=True) == {'t': 1}


def test_fifo_is_rejected_without_waiting(tmp_path, capsys):
    fifo = tmp_path / 'fifo.sqlite3'
    os.mkfifo(fifo)
    with pytest.raises(SystemExit) as exc:
        main([str(fifo)])
    assert exc.value.code == 1
    assert '通常のファイルではありません' in capsys.readouterr().err


def test_immutable_is_refused_when_journal_cannot_be_read(tmp_path, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    (tmp_path / 'test.sqlite3-journal').mkdir()
    with pytest.raises(SystemExit) as exc:
        main(['--immutable', str(db)])
    assert exc.value.code == 1
    assert '-journal' in capsys.readouterr().err


@pytest.mark.parametrize('signum', [signal.SIGINT, signal.SIGTERM])
def test_interrupt_exits_130_without_traceback(tmp_path, monkeypatch, capsys, signum):
    db = tmp_path / 'test.sqlite3'
    make_db(db)

    def interrupted(*args):
        os.kill(os.getpid(), signum)
        signal.pause()

    monkeypatch.setattr(CountSqlite, 'count_tables', interrupted)
    old_handler = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit) as exc:
            main([str(db)])
    finally:
        signal.signal(signal.SIGTERM, old_handler)
    assert exc.value.code == 130
    assert '中断しました' in capsys.readouterr().err


def test_no_tables_is_reported_on_stderr(tmp_path, capsys):
    db = tmp_path / 'typo.sqlite3'
    db.touch()
    main(['--json', str(db)])
    out, err = capsys.readouterr()
    assert out == '{}\n'
    assert 'テーブルが見つかりませんでした' in err
    assert '0 バイト' in err


def test_table_filters_skip_counting(tmp_path, monkeypatch, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    counted = []
    original = CountSqlite.quote_identifier

    def spy(name):
        counted.append(name)
        return original(name)

    monkeypatch.setattr(CountSqlite, 'quote_identifier', spy)
    main(['--json', '--exclude', 'we*', str(db)])
    assert json.loads(capsys.readouterr().out) == {'select': 0}
    assert counted == ['select']
    main(['--json', '--tables', 'we*', '--tables', 'nothing', str(db)])
    assert json.loads(capsys.readouterr().out) == {'we"ird; DROP TABLE x': 1}


def test_verbose_reports_each_table_on_stderr(tmp_path, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    main(['--json', str(db)])
    quiet_out, quiet_err = capsys.readouterr()
    main(['--json', '--verbose', str(db)])
    out, err = capsys.readouterr()
    assert out == quiet_out
    assert quiet_err == ''
    lines = err.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith('select: 0 (') and lines[0].endswith(' 秒)')
    assert lines[1].startswith('we"ird; DROP TABLE x: 1 (')


def test_filters_matching_nothing_are_reported(tmp_path, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    main(['--tables', 'nosuch', str(db)])
    out, err = capsys.readouterr()
    assert out == '{}\n'
    assert '--tables / --exclude に合うテーブルがありませんでした' in err


@pytest.mark.parametrize('suffix', ['-journal', '-wal'])
@pytest.mark.parametrize('extra', [[], ['--immutable']])
def test_non_regular_side_file_is_refused_without_hanging(tmp_path, suffix, extra):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    os.mkfifo(tmp_path / f'test.sqlite3{suffix}')
    result = subprocess.run(
        [sys.executable, str(Path(CountSqlite.__file__)), *extra, str(db)],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 1
    assert f'{suffix} が通常のファイルではありません' in result.stderr


def test_corrupt_error_with_immutable_gets_hint(tmp_path):
    error = sqlite3.DatabaseError('database disk image is malformed')
    error.sqlite_errorname = 'SQLITE_CORRUPT'
    assert '更新中' in hint_for(error, str(tmp_path / 'x.sqlite3'), immutable=True)
    assert hint_for(error, str(tmp_path / 'x.sqlite3')) == ''


def test_immutable_fails_when_database_changes_while_counting(tmp_path, monkeypatch, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    original = CountSqlite.quote_identifier
    written = []

    def write_while_counting(name):
        # 数えている途中で、別の接続から書き込みます (ロールバックジャーナルで本体が変わります)。
        if not written:
            with closing(sqlite3.connect(db)) as writer, writer:
                writer.execute('INSERT INTO "select" VALUES (1)')
            written.append(True)
        return original(name)

    monkeypatch.setattr(CountSqlite, 'quote_identifier', write_while_counting)
    with pytest.raises(SystemExit) as exc:
        main(['--immutable', '--json', str(db)])
    out, err = capsys.readouterr()
    assert exc.value.code == 1
    assert out == ''
    assert '数えている間に DB が書き換わりました' in err


def test_immutable_missing_file_exits_with_message(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(['--immutable', str(tmp_path / 'missing.sqlite3')])
    assert exc.value.code == 1
    assert 'missing.sqlite3' in capsys.readouterr().err


def test_immutable_detects_change_even_if_mtime_is_restored(tmp_path, monkeypatch, capsys):
    db = tmp_path / 'test.sqlite3'
    make_db(db)
    original = CountSqlite.quote_identifier
    written = []

    def write_and_restore_mtime(name):
        # 更新時刻とサイズを元に戻しても、ヘッダの変更カウンタで気づけることを確かめます。
        if not written:
            stat = os.stat(db)
            with closing(sqlite3.connect(db)) as writer, writer:
                writer.execute('INSERT INTO "select" VALUES (1)')
            os.utime(db, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            assert os.stat(db).st_size == stat.st_size
            written.append(True)
        return original(name)

    monkeypatch.setattr(CountSqlite, 'quote_identifier', write_and_restore_mtime)
    with pytest.raises(SystemExit) as exc:
        main(['--immutable', str(db)])
    assert exc.value.code == 1
    assert '書き換わりました' in capsys.readouterr().err
