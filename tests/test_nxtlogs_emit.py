import sys
import time
import types

from nxthooks import dispatch
from test_dispatch_veto_delivery import _hook, BLOCK, ENVELOPE


def test_observer_is_skipped_for_veto_even_when_opted_in(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise SystemExit('observer must not run')
    monkeypatch.setitem(sys.modules, 'nxtlogs', types.SimpleNamespace(emit=fail))
    monkeypatch.setenv('NXTHOOKS_NXTLOGS', '1')
    for deadline in (None, time.monotonic() + 0.5):
        result = dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE, deadline=deadline)
        assert result['verdict'] == 'block' and result['reason'] == 'refused'


def test_short_deadline_preserves_veto_without_slow_observer(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        time.sleep(2)
    monkeypatch.setitem(sys.modules, 'nxtlogs', types.SimpleNamespace(emit=slow))
    monkeypatch.setenv('NXTHOOKS_NXTLOGS', '1')
    started = time.monotonic()
    result = dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE, deadline=started + 0.5)
    assert result['verdict'] == 'block' and result['reason'] == 'refused'
    assert time.monotonic() - started < 0.5
