import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from nxthooks import dispatch
from test_dispatch_veto_delivery import _hook, BLOCK, ALLOW, ENVELOPE


def root(tmp_path, monkeypatch):
    monkeypatch.setenv('NXT_STATE_HOME', str(tmp_path))
    monkeypatch.setenv('NXTHOOKS_NXTLOGS', '1')
    return tmp_path / 'logs' / 'spool'


def wait_for_lines(spool, count):
    until = time.monotonic() + 2
    while time.monotonic() < until:
        paths = list(spool.glob('spool-*.jsonl'))
        if paths:
            lines = [line for line in paths[0].read_text().splitlines() if line.strip()]
            if len(lines) >= count:
                return paths[0], lines
        time.sleep(0.005)
    raise AssertionError('spool events did not arrive')


def test_real_writer_records_only_safe_metadata(tmp_path, monkeypatch):
    spool = root(tmp_path, monkeypatch)
    hook = _hook(tmp_path, 'guard', "sys.stderr.write('sensitive command'); sys.exit(2)")
    result = dispatch.run_hook(hook, ENVELOPE)
    assert result['verdict'] == 'block' and result['reason'] == 'sensitive command'
    path, lines = wait_for_lines(spool, 1)
    data = json.loads(lines[0])
    assert (data['source'], data['kind'], data['title'], data['hook']) == ('hook-block', 'refusal', 'Hook refused action', 'guard')
    assert 'sensitive command' not in path.read_text()
    assert spool.stat().st_mode & 0o777 == 0o700 and path.stat().st_mode & 0o777 == 0o600
    assert datetime.strptime(data['at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)


def test_only_opted_in_enforce_refusal_and_sufficient_time(tmp_path, monkeypatch):
    spool = root(tmp_path, monkeypatch)
    monkeypatch.delenv('NXTHOOKS_NXTLOGS')
    dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE)
    monkeypatch.setenv('NXTHOOKS_NXTLOGS', '1')
    dispatch.run_hook(_hook(tmp_path, 'advisory', BLOCK, policy='advise'), ENVELOPE)
    dispatch.run_hook(_hook(tmp_path, 'ok', ALLOW), ENVELOPE)
    dispatch.run_hook(_hook(tmp_path, 'bad name', BLOCK), ENVELOPE)
    dispatch.run_hook(_hook(tmp_path, 'late', BLOCK), ENVELOPE, deadline=time.monotonic() + 0.05)
    assert not spool.exists()


def test_observer_base_exception_cannot_steal_veto(tmp_path, monkeypatch):
    root(tmp_path, monkeypatch)
    def fail(*args):
        raise SystemExit('observer failure')
    monkeypatch.setattr(dispatch, 'emit_refusal', fail)
    result = dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE)
    assert result['verdict'] == 'block' and result['reason'] == 'refused'


@pytest.mark.parametrize('kind', ['fifo', 'symlink', 'badmode'])
def test_unsafe_spool_file_does_not_stop_veto(tmp_path, monkeypatch, kind):
    spool = root(tmp_path, monkeypatch)
    spool.mkdir(parents=True, mode=0o700)
    path = spool / f"spool-{datetime.now(timezone.utc):%Y-%m-%d}.jsonl"
    if kind == 'fifo':
        os.mkfifo(path, 0o600)
    elif kind == 'symlink':
        path.symlink_to(tmp_path / 'target')
    else:
        path.touch(mode=0o644)
        path.chmod(0o644)
    start = time.monotonic()
    result = dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE)
    assert result['verdict'] == 'block' and result['reason'] == 'refused'
    assert time.monotonic() - start < 1


def test_unique_ids_and_unwritable_state_fail_open(tmp_path, monkeypatch):
    spool = root(tmp_path, monkeypatch)
    guard = _hook(tmp_path, 'guard', BLOCK)
    dispatch.run_hook(guard, ENVELOPE)
    dispatch.run_hook(guard, ENVELOPE)
    _, lines = wait_for_lines(spool, 2)
    assert len({json.loads(line)['id'] for line in lines}) == 2
    monkeypatch.setenv('NXT_STATE_HOME', str(tmp_path / 'missing' / 'file'))
    (tmp_path / 'missing').mkdir()
    (tmp_path / 'missing' / 'file').write_text('not a directory')
    assert dispatch.run_hook(guard, ENVELOPE)['verdict'] == 'block'


def test_stalled_observer_does_not_delay_veto_or_spawn_second(tmp_path, monkeypatch):
    import threading
    root(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    calls = []
    def stuck(name):
        calls.append(name)
        entered.set()
        release.wait(2)
    monkeypatch.setattr(dispatch, 'emit_refusal', stuck)
    try:
        started = time.monotonic()
        assert dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE)['verdict'] == 'block'
        assert entered.wait(0.5)
        assert time.monotonic() - started < 0.5
        assert dispatch.run_hook(_hook(tmp_path, 'guard2', BLOCK), ENVELOPE)['verdict'] == 'block'
        assert calls == ['guard']
    finally:
        release.set()
    limit = time.monotonic() + 1
    while len(calls) < 2 and time.monotonic() < limit:
        time.sleep(0.001)
    assert calls == ['guard', 'guard2']


def test_producer_returns_false_on_io_error_and_unsupported_platform(tmp_path, monkeypatch):
    from nxthooks import nxtlogs_emit
    root(tmp_path, monkeypatch)
    def fail(*args, **kwargs):
        raise OSError('unwritable')
    monkeypatch.setattr(nxtlogs_emit, 'state_home', fail)
    assert nxtlogs_emit.emit_refusal('guard') is False
    monkeypatch.setattr(nxtlogs_emit.os, 'supports_dir_fd', set())
    assert nxtlogs_emit.emit_refusal('guard') is False


def test_burst_queues_while_writer_is_busy(monkeypatch):
    import threading
    entered, release, complete = threading.Event(), threading.Event(), threading.Event()
    seen = []
    def writer(name):
        seen.append(name)
        if name == 'first':
            entered.set()
            release.wait(3)
        if name == 'third':
            complete.set()
    monkeypatch.setattr(dispatch, 'emit_refusal', writer)
    try:
        dispatch._observe_refusal('first')
        assert entered.wait(1)
        dispatch._observe_refusal('second')
        dispatch._observe_refusal('third')
        assert seen == ['first']
        release.set()
        assert complete.wait(1)
        assert seen == ['first', 'second', 'third']
    finally:
        release.set()


def test_spool_size_and_old_files_are_bounded(tmp_path, monkeypatch):
    from nxthooks import nxtlogs_emit
    spool = root(tmp_path, monkeypatch)
    spool.mkdir(parents=True, mode=0o700)
    old = spool / 'spool-2020-01-01.jsonl'
    old.write_text('old')
    assert nxtlogs_emit.emit_refusal('guard')
    assert not old.exists()
    path = next(spool.glob('spool-*.jsonl'))
    before = path.stat().st_size
    monkeypatch.setattr(nxtlogs_emit, 'MAX_DAILY_BYTES', before)
    assert not nxtlogs_emit.emit_refusal('guard')
    assert path.stat().st_size == before


def test_full_queue_drops_excess_without_blocking(monkeypatch):
    import threading
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    seen = []
    def writer(name):
        seen.append(name)
        if name == 'first':
            entered.set()
            release.wait(2)
        if name == '31':
            finished.set()
    monkeypatch.setattr(dispatch, 'emit_refusal', writer)
    try:
        dispatch._observe_refusal('first')
        assert entered.wait(1)
        for i in range(32):
            dispatch._observe_refusal(str(i))
        start = time.monotonic()
        dispatch._observe_refusal('overflow')
        assert time.monotonic() - start < 0.1
        release.set()
        assert finished.wait(1)
        assert seen == ['first', *map(str, range(32))]
    finally:
        release.set()
