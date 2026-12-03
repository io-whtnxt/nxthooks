import sys
import types

from nxthooks import dispatch
from test_dispatch_veto_delivery import _hook, BLOCK, ALLOW, ENVELOPE


def test_capture_only_opted_in_enforce_exit_two(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, 'nxtlogs', types.SimpleNamespace(emit=lambda *a, **kw: calls.append((a, kw))))
    guard = _hook(tmp_path, 'guard', BLOCK)
    dispatch.run_hook(guard, ENVELOPE)
    assert calls == []
    monkeypatch.setenv('NXTHOOKS_NXTLOGS', '1')
    result = dispatch.run_hook(guard, ENVELOPE)
    assert result['verdict'] == 'block' and result['reason'] == 'refused'
    assert calls == [(('hook-block', 'refusal', 'Hook refused action'), {'hook': 'guard', 'severity': 'warning'})]
    dispatch.run_hook(_hook(tmp_path, 'advisory', BLOCK, policy='advise'), ENVELOPE)
    dispatch.run_hook(_hook(tmp_path, 'ok', ALLOW), ENVELOPE)
    dispatch.run_hook(_hook(tmp_path, 'broken', 'sys.exit(1)', fail='closed'), ENVELOPE)
    assert len(calls) == 1


def test_emit_failure_never_changes_block(tmp_path, monkeypatch):
    monkeypatch.setenv('NXTHOOKS_NXTLOGS', '1')
    def fail(*args, **kwargs):
        raise RuntimeError('unavailable')
    monkeypatch.setitem(sys.modules, 'nxtlogs', types.SimpleNamespace(emit=fail))
    assert dispatch.run_hook(_hook(tmp_path, 'guard', BLOCK), ENVELOPE)['verdict'] == 'block'
