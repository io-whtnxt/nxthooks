"""Enforce guards run concurrently; the verdict keeps sequential semantics.

Two enforce guards that each sleep must overlap (measured from the guards'
own start/end stamps, not a tight wall-clock bound), the reported veto must
be the first guard in run order even when a later guard finishes first, and
the failure paths (crash, timeout, missing source, advise tier, deadline)
must behave exactly as the sequential dispatcher behaved.
"""

import json
import time

from nxthooks import dispatch


def _hook(tmp_path, name, body, *, policy="enforce", fail="open", timeout_ms=10000):
    src = tmp_path / f"{name}.py"
    src.write_text("import sys, time\n" + body + "\n")
    return {"name": name, "source": str(src), "policy": policy, "fail": fail,
            "timeout_ms": timeout_ms, "events": ["before_tool"]}


ENVELOPE = {"harness": "claude-code", "event": "before_tool", "tool": "Bash",
            "cwd": "/tmp", "args": {"command": "true"}}


def test_two_enforce_guards_overlap_and_get_the_same_stdin(tmp_path):
    def timed(name, delay):
        stamp = tmp_path / name
        return (
            f"import json\n"
            f"data = sys.stdin.read()\n"
            f"open({str(stamp)!r}, 'w').write(json.dumps([time.time(), time.time() + {delay}, data]))\n"
            f"time.sleep({delay})\n"
        )

    hooks = [_hook(tmp_path, "a-guard", timed("a.stamp", 2.0)),
             _hook(tmp_path, "b-guard", timed("b.stamp", 1.2))]
    started = time.monotonic()
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE)
    elapsed = time.monotonic() - started
    a_start, a_end, a_data = json.loads((tmp_path / "a.stamp").read_text())
    b_start, b_end, b_data = json.loads((tmp_path / "b.stamp").read_text())
    assert b_start < a_end and a_start < b_end          # the guards overlapped
    assert elapsed < 3.2                                # sequential sleeps alone are 3.2s
    assert a_data == b_data and "true" in a_data       # same stdin to each guard
    assert [r["hook"] for r in results] == ["a-guard", "b-guard"]
    assert skipped == []


def test_first_guard_in_order_blocks_even_when_a_later_guard_finishes_first(tmp_path):
    hooks = [
        _hook(tmp_path, "a-guard", "time.sleep(1.2)\nsys.stderr.write('first reason'); sys.exit(2)"),
        _hook(tmp_path, "b-guard", "sys.stderr.write('second reason'); sys.exit(2)"),
    ]
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE)
    outcome = dispatch.aggregate(results)
    assert outcome["verdict"] == "block"
    assert outcome["reason"] == "first reason"
    assert [r["hook"] for r in results] == ["a-guard"]
    assert skipped == ["b-guard"]


def test_an_enforce_block_kills_a_later_hanging_guard(tmp_path):
    started_file = tmp_path / "b-started"
    hooks = [
        _hook(tmp_path, "a-guard", "time.sleep(1.0)\nsys.stderr.write('refused'); sys.exit(2)"),
        _hook(tmp_path, "b-guard",
              f"open({str(started_file)!r}, 'w').write('go')\ntime.sleep(30)", timeout_ms=15000),
    ]
    started = time.monotonic()
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE)
    assert time.monotonic() - started < 5
    assert started_file.exists()                        # b launched, then was killed
    assert [r["hook"] for r in results] == ["a-guard"]
    assert skipped == ["b-guard"]


def test_a_missing_source_blocks_fail_closed_without_waiting_on_later_guards(tmp_path):
    missing = {"name": "a-guard", "source": str(tmp_path / "absent.py"), "policy": "enforce",
               "fail": "closed", "timeout_ms": 10000, "events": ["before_tool"]}
    hooks = [missing, _hook(tmp_path, "b-guard", "time.sleep(30)", timeout_ms=15000)]
    started = time.monotonic()
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE)
    assert time.monotonic() - started < 5
    assert [r["hook"] for r in results] == ["a-guard"]
    assert results[0]["ran"] is False and skipped == ["b-guard"]
    assert dispatch.aggregate(results)["verdict"] == "block"


def test_a_timed_out_guard_keeps_its_fail_mode_next_to_a_concurrent_guard(tmp_path):
    hooks = [
        _hook(tmp_path, "a-guard", "time.sleep(30)", timeout_ms=400),
        _hook(tmp_path, "b-guard", "time.sleep(0.8)"),
    ]
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE)
    assert [r["hook"] for r in results] == ["a-guard", "b-guard"] and skipped == []
    assert "timed out" in results[0]["error"] and results[0]["verdict"] == "allow"
    assert dispatch.aggregate(results)["verdict"] == "allow"


def test_a_crashing_fail_closed_guard_blocks_concurrently(tmp_path):
    hooks = [
        _hook(tmp_path, "a-guard", "sys.exit(0)"),
        _hook(tmp_path, "b-guard", "sys.stderr.write('boom'); sys.exit(3)", fail="closed"),
    ]
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE)
    outcome = dispatch.aggregate(results)
    assert [r["hook"] for r in results] == ["a-guard", "b-guard"] and skipped == []
    assert outcome["verdict"] == "block" and "boom" in outcome["reason"]


def test_advise_hooks_run_after_enforce_and_only_without_a_veto(tmp_path):
    marker = tmp_path / "advised"
    advise = _hook(tmp_path, "a-snap", f"open({str(marker)!r}, 'w').write('ran')", policy="advise")
    results, skipped = dispatch.run_hooks(
        [advise, _hook(tmp_path, "z-guard", "sys.exit(0)")], ENVELOPE)
    assert marker.exists()
    assert [r["hook"] for r in results] == ["z-guard", "a-snap"] and skipped == []

    marker.unlink()
    results, skipped = dispatch.run_hooks(
        [advise, _hook(tmp_path, "z-guard", "sys.stderr.write('no'); sys.exit(2)")], ENVELOPE)
    assert not marker.exists()
    assert [r["hook"] for r in results] == ["z-guard"] and skipped == ["a-snap"]


def test_with_a_deadline_two_enforce_hooks_keep_sequential_semantics(tmp_path):
    hooks = [_hook(tmp_path, "a-guard", "sys.exit(0)"),
             _hook(tmp_path, "b-guard", "time.sleep(30)")]
    results, skipped = dispatch.run_hooks(hooks, ENVELOPE, deadline=time.monotonic() - 1)
    assert skipped == ["a-guard", "b-guard"]
    assert dispatch.aggregate(results)["verdict"] == "block"

    results, _ = dispatch.run_hooks(hooks, ENVELOPE, deadline=time.monotonic() + 1.5)
    assert "deadline" in results[1]["error"]
    assert dispatch.aggregate(results)["verdict"] == "block"
