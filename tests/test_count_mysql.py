import importlib.util
import json

import pytest

import CountMysql
from CountMysql import Counter, quote_identifier


class FakeCursor:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, args=None):
        self.log.append(sql if args is None else sql % args)

    def fetchall(self):
        return [{'Tables_in_db': 'a`b', 'Table_type': 'BASE TABLE'}]

    def fetchone(self):
        return {'count': 5}


class FakeConnection:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.log = []
        self.closed = False

    def cursor(self):
        return FakeCursor(self.log)

    def thread_id(self):
        return 42

    def close(self):
        self.closed = True


@pytest.fixture
def fake_connect(monkeypatch):
    made = []

    def connect(**kwargs):
        made.append(FakeConnection(**kwargs))
        return made[-1]

    monkeypatch.setattr(CountMysql.pymysql, 'connect', connect)
    return made


SETTINGS = {'host': 'h', 'user': 'u', 'password': 'p', 'db': 'd', 'charset': 'utf8mb4'}


def test_quote_identifier():
    assert quote_identifier('a`b') == '`a``b`'


def test_count_tables_quotes_and_closes(fake_connect):
    with Counter(SETTINGS) as counter:
        assert counter.count_tables() == {'a`b': 5}
    con = fake_connect[0]
    assert con.log[-1] == 'SELECT COUNT(*) AS count FROM `a``b`'
    assert con.closed


def test_main_reads_password_from_env(fake_connect, monkeypatch, capsys):
    monkeypatch.setenv('MYSQL_PASSWORD', 'secret')
    CountMysql.main(['--host', 'h', '--user', 'u', '--db', 'd'])
    assert fake_connect[0].kwargs['password'] == 'secret'
    assert fake_connect[0].closed
    assert "{'a`b': 5}" in capsys.readouterr().out


def test_session_is_read_only(fake_connect):
    with Counter(SETTINGS):
        pass
    assert fake_connect[0].log[0] == 'SET SESSION TRANSACTION READ ONLY'


def test_views_are_excluded(fake_connect):
    with Counter(SETTINGS) as counter:
        counter.count_tables()
    assert "SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'" in fake_connect[0].log


def test_main_port_option(fake_connect, monkeypatch):
    monkeypatch.delenv('MYSQL_PASSWORD', raising=False)
    CountMysql.main(['--user', 'u', '--db', 'd', '--port', '3307'])
    assert fake_connect[0].kwargs['port'] == 3307
    assert fake_connect[0].kwargs['host'] == 'localhost'


def test_main_connect_error_exits_with_message(monkeypatch, capsys):
    def connect(**kwargs):
        raise CountMysql.pymysql.err.OperationalError(2003, "Can't connect")

    monkeypatch.setattr(CountMysql.pymysql, 'connect', connect)
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 1
    assert "Can't connect" in capsys.readouterr().err


def test_connection_closed_when_read_only_setup_fails(fake_connect, monkeypatch):
    def fail(self, sql):
        raise CountMysql.pymysql.err.OperationalError(1227, 'denied')

    monkeypatch.setattr(FakeCursor, 'execute', fail)
    with pytest.raises(CountMysql.pymysql.err.OperationalError):
        Counter(SETTINGS)
    assert fake_connect[0].closed


def test_cryptography_is_installed_for_caching_sha2_password():
    # MySQL 8 以降の既定の認証方式 (caching_sha2_password) に必要です。
    assert importlib.util.find_spec('cryptography') is not None


def test_main_json_output(fake_connect, capsys):
    CountMysql.main(['--user', 'u', '--db', 'd', '--json'])
    assert json.loads(capsys.readouterr().out) == {'a`b': 5}


def test_lock_wait_timeout_option(fake_connect):
    CountMysql.main(['--user', 'u', '--db', 'd', '--lock-wait-timeout', '10'])
    log = fake_connect[0].log
    assert log.index('SET SESSION lock_wait_timeout = 10') < log.index(
        "SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'"
    )


def test_lock_wait_timeout_is_not_set_by_default(fake_connect):
    CountMysql.main(['--user', 'u', '--db', 'd'])
    assert not any('lock_wait_timeout' in sql for sql in fake_connect[0].log)


@pytest.mark.parametrize(
    'args',
    [['--port', '0'], ['--port', '65536'], ['--lock-wait-timeout', '0'], ['--charset', 'latin1']],
)
def test_invalid_arguments_are_rejected(fake_connect, args):
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd', *args])
    assert exc.value.code == 2
    assert fake_connect == []


def test_connects_with_utf8mb4(fake_connect):
    CountMysql.main(['--user', 'u', '--db', 'd'])
    assert fake_connect[0].kwargs['charset'] == 'utf8mb4'


def test_empty_result_is_reported_on_stderr(fake_connect, monkeypatch, capsys):
    monkeypatch.setattr(FakeCursor, 'fetchall', lambda self: [])
    CountMysql.main(['--user', 'u', '--db', 'd', '--json'])
    out, err = capsys.readouterr()
    assert out == '{}\n'
    assert 'テーブルが見つかりませんでした' in err


def test_tls_is_off_by_default(fake_connect):
    CountMysql.main(['--user', 'u', '--db', 'd'])
    assert fake_connect[0].kwargs.get('ssl_ca') is None


def test_ssl_ca_enables_verified_tls(fake_connect, tmp_path):
    ca = tmp_path / 'ca.pem'
    ca.write_text('dummy')
    CountMysql.main(['--user', 'u', '--db', 'd', '--ssl-ca', str(ca)])
    kwargs = fake_connect[0].kwargs
    assert kwargs['ssl_ca'] == str(ca)
    assert kwargs['ssl_verify_cert'] is True
    assert kwargs['ssl_verify_identity'] is False


def test_ssl_verify_identity(fake_connect, tmp_path):
    ca = tmp_path / 'ca.pem'
    ca.write_text('dummy')
    CountMysql.main(['--user', 'u', '--db', 'd', '--ssl-ca', str(ca), '--ssl-verify-identity'])
    assert fake_connect[0].kwargs['ssl_verify_identity'] is True


def test_ssl_verify_identity_requires_ssl_ca(fake_connect):
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd', '--ssl-verify-identity'])
    assert exc.value.code == 2
    assert fake_connect == []


def test_missing_ssl_ca_file_is_usage_error(fake_connect, tmp_path, capsys):
    ca = tmp_path / 'missing.pem'
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd', '--ssl-ca', str(ca)])
    assert exc.value.code == 2
    assert 'missing.pem' in capsys.readouterr().err
    assert fake_connect == []


def test_broken_ssl_ca_file_exits_with_message(tmp_path, capsys):
    # 本物の pymysql.connect を使います (CA の読み込みで失敗するので接続はしません)。
    ca = tmp_path / 'ca.pem'
    ca.write_text('not a certificate')
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--host', '127.0.0.1', '--user', 'u', '--db', 'd', '--ssl-ca', str(ca)])
    assert exc.value.code == 1
    assert capsys.readouterr().err.startswith('MySQL に接続できませんでした')


def test_non_integer_port_message(fake_connect, capsys):
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd', '--port', 'abc'])
    assert exc.value.code == 2
    assert '1 から 65535 の整数' in capsys.readouterr().err


def test_session_uses_repeatable_read_for_one_snapshot(fake_connect):
    CountMysql.main(['--user', 'u', '--db', 'd'])
    log = fake_connect[0].log
    assert log.index('SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ') < log.index(
        "SHOW FULL TABLES WHERE Table_type = 'BASE TABLE'"
    )


def test_interrupt_cancels_server_query(fake_connect, monkeypatch, capsys):
    def interrupted(self, *args):
        raise KeyboardInterrupt

    monkeypatch.setattr(Counter, 'count_tables', interrupted)
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 130
    assert '中断しました' in capsys.readouterr().err
    counting, canceller = fake_connect
    assert canceller.log == ['KILL QUERY 42']
    assert counting.closed and canceller.closed
    # 応答しないサーバで止まらないよう、取り消し用の接続には短いタイムアウトを付けます。
    for key in ('connect_timeout', 'read_timeout', 'write_timeout'):
        assert canceller.kwargs[key] == 3


def test_interrupt_warns_when_cancel_fails(fake_connect, monkeypatch, capsys):
    def interrupted(self, *args):
        def refuse(**kwargs):
            raise CountMysql.pymysql.err.OperationalError(1203, 'too many connections')

        monkeypatch.setattr(CountMysql.pymysql, 'connect', refuse)
        raise KeyboardInterrupt

    monkeypatch.setattr(Counter, 'count_tables', interrupted)
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 130
    err = capsys.readouterr().err
    assert 'サーバ側のクエリを取り消せませんでした' in err
    assert '中断しました' in err


@pytest.mark.parametrize('password', [None, '', 'set'])
def test_access_denied_hints_missing_password(monkeypatch, capsys, password):
    def connect(**kwargs):
        raise CountMysql.pymysql.err.OperationalError(1045, 'Access denied')

    monkeypatch.setattr(CountMysql.pymysql, 'connect', connect)
    if password is None:
        monkeypatch.delenv('MYSQL_PASSWORD', raising=False)
    else:
        monkeypatch.setenv('MYSQL_PASSWORD', password)
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert ('MYSQL_PASSWORD が設定されていません' in err) == (not password)


def test_table_filters_skip_counting(fake_connect, monkeypatch, capsys):
    monkeypatch.setattr(
        FakeCursor, 'fetchall', lambda self: [{'Tables_in_db': 'keep'}, {'Tables_in_db': 'skip'}]
    )
    CountMysql.main(['--user', 'u', '--db', 'd', '--json', '--exclude', 'sk*'])
    assert json.loads(capsys.readouterr().out) == {'keep': 5}
    assert not any('`skip`' in sql for sql in fake_connect[0].log)


def test_verbose_reports_each_table_on_stderr(fake_connect, capsys):
    CountMysql.main(['--user', 'u', '--db', 'd', '--json', '--verbose'])
    out, err = capsys.readouterr()
    assert json.loads(out) == {'a`b': 5}
    assert err.startswith('a`b: 5 (') and err.endswith(' 秒)\n')


def test_filters_matching_nothing_are_reported(fake_connect, capsys):
    CountMysql.main(['--user', 'u', '--db', 'd', '--exclude', '*'])
    out, err = capsys.readouterr()
    assert out == '{}\n'
    assert '--tables / --exclude に合うテーブルがありませんでした' in err
    assert '権限' not in err


def test_second_interrupt_during_cancel_still_warns(fake_connect, monkeypatch, capsys):
    def interrupted(self, *args):
        raise KeyboardInterrupt

    def cancel_interrupted(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(Counter, 'count_tables', interrupted)
    monkeypatch.setattr(Counter, 'cancel', cancel_interrupted)
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 130
    assert 'サーバ側のクエリを取り消せませんでした' in capsys.readouterr().err


def test_password_outside_latin1_exits_with_message(monkeypatch, capsys):
    def connect(**kwargs):
        kwargs['password'].encode('latin1')

    monkeypatch.setattr(CountMysql.pymysql, 'connect', connect)
    monkeypatch.setenv('MYSQL_PASSWORD', 'パスワード秘密')
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert 'Latin-1' in err
    assert 'パスワード秘密' not in err


def test_other_encoding_errors_do_not_blame_password(monkeypatch, capsys):
    def connect(**kwargs):
        '\udcff'.encode('utf-8')

    monkeypatch.setattr(CountMysql.pymysql, 'connect', connect)
    monkeypatch.setenv('MYSQL_PASSWORD', 'ascii-password')
    with pytest.raises(SystemExit) as exc:
        CountMysql.main(['--user', 'u', '--db', 'd'])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert 'MYSQL_PASSWORD' not in err
    assert '接続できませんでした' in err


def test_missing_ssl_ca_path_is_escaped(fake_connect, capsys):
    with pytest.raises(SystemExit):
        CountMysql.main(['--user', 'u', '--db', 'd', '--ssl-ca', '/x\x1b[31m.pem'])
    assert '\x1b' not in capsys.readouterr().err
