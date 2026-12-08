"""CountSqlite.py と CountMysql.py で共通の処理です。"""

import json
import os
import signal
import sys
import unicodedata
from contextlib import contextmanager, suppress
from fnmatch import fnmatchcase
from pprint import pformat


@contextmanager
def stop_on_sigterm():
    """docker stop (SIGTERM) でも Ctrl-C と同じように止まるようにします。抜けたら元に戻します。"""
    try:
        previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
    except ValueError:
        # メインスレッド以外からは設定できないので、そのままにします。
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def shown(value):
    """メッセージに出す値を返します。制御文字などを含むときはエスケープします。"""
    # 細工された DB の名前やエラー内容で、端末を操作されたり偽の行を出されたりしないようにします。
    text = str(value)
    # 制御文字・書式文字 (文字の向きを変えるものなど)・改行類だけを問題にします。
    unsafe = any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs', 'Zl', 'Zp') for c in text)
    return repr(text) if unsafe else text


def empty_notice(name, args, reason=''):
    """テーブルが 1 つもなかったときに stderr に出す文を返します。"""
    if args.tables or args.exclude:
        return f'{shown(name)} に --tables / --exclude に合うテーブルがありませんでした'
    return f'{shown(name)} にテーブルが見つかりませんでした{reason}'


def select_tables(names, include=(), exclude=()):
    """--tables / --exclude のパターン (大文字・小文字を区別するワイルドカード) で絞ります。"""
    return [
        name
        for name in names
        if (not include or any(fnmatchcase(name, p) for p in include))
        and not any(fnmatchcase(name, p) for p in exclude)
    ]


def add_common_arguments(parser):
    """--tables、--exclude、--verbose を argparse に追加します。"""
    patterns = '* ? [...] が使えます。何回でも指定できます'
    parser.add_argument(
        '--tables',
        action='append',
        default=[],
        metavar='PATTERN',
        help=f'数えるテーブルのパターン ({patterns})',
    )
    parser.add_argument(
        '--exclude',
        action='append',
        default=[],
        metavar='PATTERN',
        help=f'数えないテーブルのパターン ({patterns})',
    )
    parser.add_argument(
        '--verbose', action='store_true', help='テーブルごとの件数と時間を stderr に出します'
    )


def warn(message):
    """stderr にメッセージを出します。stderr が閉じている・書けないときは何もしません。"""
    # stderr が閉じていると print(file=None) は stdout に書いてしまうので、先に確かめます。
    if sys.stderr is None:
        return
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        discard(sys.stderr)


def print_progress(table, count, seconds):
    """--verbose 用に、数え終わったテーブルの件数と時間を stderr に出します。"""
    warn(f'{shown(table)}: {count} ({seconds:.2f} 秒)')


def discard(stream):
    """残りの出力を捨てます (終了時の flush で、もう一度エラーにならないようにします)。"""
    # ファイル記述子のない出力先 (StringIO など) では何もしません。
    with suppress(OSError):
        os.dup2(os.open(os.devnull, os.O_WRONLY), stream.fileno())


def print_counts(counts, as_json=False):
    """件数を標準出力に出します。"""
    if sys.stdout is None:
        sys.exit('標準出力が閉じているため、結果を出力できません')
    if as_json:
        text = json.dumps(counts, ensure_ascii=False, sort_keys=True)
        try:
            text.encode(sys.stdout.encoding or 'utf-8')
        except UnicodeEncodeError:
            # 出力先の文字コードで出せない名前は \u エスケープにします (JSON としては同じ値です)。
            text = json.dumps(counts, sort_keys=True)
    else:
        text = pformat(counts)
        sys.stdout.reconfigure(errors='backslashreplace')

    try:
        print(text, flush=True)
    except KeyboardInterrupt:
        # 出力先が詰まっている間に止められた場合です。
        discard(sys.stdout)
        warn('中断しました')
        sys.exit(130)
    except OSError as e:
        discard(sys.stdout)
        if isinstance(e, BrokenPipeError):
            # | head などで出力先が先に閉じた場合は、静かに終了します。
            sys.exit(1)
        sys.exit(f'結果を出力できませんでした: {shown(e)}')
