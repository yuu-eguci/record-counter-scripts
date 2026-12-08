import builtins
import signal
import threading

import pytest

import count_common
from count_common import print_counts, print_progress, select_tables, shown, stop_on_sigterm

NAMES = ['members', 'orders', 'order_logs', 'Orders2', 'a*b']


def test_no_patterns_keeps_all():
    assert select_tables(NAMES) == NAMES


def test_include_and_exclude():
    assert select_tables(NAMES, include=['order*'], exclude=['order_logs']) == ['orders']


def test_patterns_are_case_sensitive():
    assert select_tables(NAMES, include=['orders*']) == ['orders']


def test_multiple_patterns():
    assert select_tables(NAMES, include=['members', 'Orders?']) == ['members', 'Orders2']


def test_literal_special_characters_with_brackets():
    assert select_tables(NAMES, include=['a[*]b']) == ['a*b']


def test_stop_on_sigterm_restores_handler():
    previous = signal.getsignal(signal.SIGTERM)
    with stop_on_sigterm():
        assert signal.getsignal(signal.SIGTERM) is signal.default_int_handler
    assert signal.getsignal(signal.SIGTERM) is previous


def test_stop_on_sigterm_works_outside_main_thread():
    errors = []

    def run():
        try:
            with stop_on_sigterm():
                pass
        except Exception as e:
            errors.append(e)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    assert errors == []


def test_interrupt_while_printing_exits_130(monkeypatch, capsys):
    def interrupted(*args, file=None, **kwargs):
        # 結果 (stdout) の出力中だけ止められたことにします。
        if file is None:
            raise KeyboardInterrupt
        builtins.print(*args, file=file, **kwargs)

    monkeypatch.setattr(count_common, 'print', interrupted, raising=False)
    with pytest.raises(SystemExit) as exc:
        print_counts({'a': 1})
    assert exc.value.code == 130
    assert '中断しました' in capsys.readouterr().err


def test_progress_escapes_control_characters(capsys):
    print_progress('evil\norders: 999\x1b[2K', 1, 0.0)
    err = capsys.readouterr().err
    assert err.count('\n') == 1
    assert '\x1b' not in err
    assert "'evil\\norders: 999\\x1b[2K': 1" in err


def test_shown_escapes_only_control_and_format_characters():
    assert shown('日本語\u3000テーブル') == '日本語\u3000テーブル'
    assert shown('a\x1b[31m') == repr('a\x1b[31m')
    assert shown('evil\u202etxt') == repr('evil\u202etxt')
    assert shown('line\nbreak') == repr('line\nbreak')
