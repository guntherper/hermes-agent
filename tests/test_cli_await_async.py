"""CLI --await-async: one-shot -q waits for async subagents before interrupt.

Covers argparse, the idle-wait helper, and the one-shot finalize path:
  - child done within timeout → result on stdout, exit path stays 0
  - child hangs → timeout warning on stderr, interrupt_all still runs later
  - no children + flag off → behaviour unchanged (no wait)
  - no children + flag on → also unchanged, no sleep
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from hermes_cli._parser import build_top_level_parser
from tools import async_delegation as ad
from tools.process_registry import process_registry


def _parse(argv):
    parser, _sub, _chat = build_top_level_parser()
    return parser.parse_args(argv)


# ── argparse ─────────────────────────────────────────────────────────────────


def test_await_async_default_is_off():
    args = _parse(["chat", "-q", "hello"])
    assert getattr(args, "await_async", None) is None


def test_await_async_without_value_is_15_minutes():
    args = _parse(["chat", "-Q", "-q", "hello", "--await-async"])
    assert args.await_async == 15


def test_await_async_with_explicit_minutes():
    args = _parse(["chat", "-Q", "--await-async", "20", "-q", "hello"])
    assert args.await_async == 20


def test_await_async_rejects_non_integer():
    with pytest.raises(SystemExit) as exc:
        _parse(["chat", "--await-async", "abc"])
    assert exc.value.code == 2


def test_await_async_after_query_with_explicit_minutes():
    args = _parse(["chat", "-Q", "-q", "hello", "--await-async", "20"])
    assert args.await_async == 20


def test_await_async_cannot_sit_between_q_and_query():
    """-q must consume the query, never --await-async as its value."""
    with pytest.raises(SystemExit) as exc:
        _parse(["chat", "-Q", "-q", "--await-async", "3", "tekst"])
    assert exc.value.code == 2


def test_await_async_annotation_accepts_none():
    import inspect
    from typing import Union, get_args, get_origin

    import cli as cli_mod

    hint = inspect.signature(cli_mod.main).parameters["await_async"].annotation
    origin = get_origin(hint)
    args = get_args(hint)
    allows_none = (
        hint is type(None)
        or type(None) in args
        or (origin is Union and type(None) in args)
    )
    assert allows_none, f"await_async annotation {hint!r} must accept None"


# ── wait_until_idle_for_session ──────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _clean_async_state():
    ad._reset_for_tests()
    while not process_registry.completion_queue.empty():
        process_registry.completion_queue.get_nowait()
    yield
    deadline = time.monotonic() + 2.0
    while ad.active_count() and time.monotonic() < deadline:
        time.sleep(0.02)
    ad._reset_for_tests()
    while not process_registry.completion_queue.empty():
        process_registry.completion_queue.get_nowait()


def test_wait_until_idle_returns_immediately_when_no_children(monkeypatch):
    slept = []
    monkeypatch.setattr(ad.time, "sleep", lambda s: slept.append(s))

    timed_out, remaining = ad.wait_until_idle_for_session(
        session_key="sess-1",
        timeout_s=30.0,
        poll_interval_s=0.5,
    )

    assert timed_out is False
    assert remaining == 0
    assert slept == []


def test_wait_until_idle_returns_when_child_finishes():
    gate = threading.Event()

    def runner():
        gate.wait(timeout=5)
        return {
            "status": "completed",
            "summary": "OK",
            "api_calls": 1,
            "duration_seconds": 0.01,
            "model": "m",
        }

    res = ad.dispatch_async_delegation(
        goal="g",
        context=None,
        toolsets=None,
        role="leaf",
        model="m",
        session_key="sess-wait",
        runner=runner,
        max_async_children=3,
    )
    assert res["status"] == "dispatched"
    assert ad.has_live_for_session(session_key="sess-wait") is True

    gate.set()
    timed_out, remaining = ad.wait_until_idle_for_session(
        session_key="sess-wait",
        timeout_s=5.0,
        poll_interval_s=0.05,
    )

    assert timed_out is False
    assert remaining == 0
    assert ad.has_live_for_session(session_key="sess-wait") is False


def test_wait_until_idle_times_out_while_child_still_running():
    hold = threading.Event()

    def runner():
        hold.wait(timeout=30)
        return {"status": "completed", "summary": "too late"}

    ad.dispatch_async_delegation(
        goal="hang",
        context=None,
        toolsets=None,
        role="leaf",
        model="m",
        session_key="sess-hang",
        runner=runner,
        max_async_children=3,
    )

    t0 = time.monotonic()
    timed_out, remaining = ad.wait_until_idle_for_session(
        session_key="sess-hang",
        timeout_s=0.25,
        poll_interval_s=0.05,
    )
    elapsed = time.monotonic() - t0
    hold.set()

    assert timed_out is True
    assert remaining >= 1
    assert elapsed < 2.0


# ── one-shot finalize wiring ─────────────────────────────────────────────────


def _fake_cli(*, await_min=None, session_id="cli-sess"):
    cli = SimpleNamespace(
        agent=SimpleNamespace(session_id=session_id),
        session_id=session_id,
        _await_async_minutes=await_min,
        released=False,
    )
    cli._release_active_session = lambda: setattr(cli, "released", True)
    return cli


def test_finalize_skips_async_wait_when_flag_off(monkeypatch):
    import cli as cli_mod

    called = []
    slept = []
    monkeypatch.setattr(
        cli_mod,
        "_wait_for_oneshot_background_completions",
        lambda _c: called.append("proc"),
    )
    monkeypatch.setattr(cli_mod, "_flush_one_shot_session_store", lambda _c: called.append("flush"))
    monkeypatch.setattr(
        cli_mod, "_notify_single_query_session_finalize", lambda _c, **k: called.append("finalize")
    )
    monkeypatch.setattr(cli_mod, "_run_cleanup", lambda **k: called.append("cleanup"))
    monkeypatch.setattr(ad.time, "sleep", lambda s: slept.append(s))

    cli_mod._finalize_single_query(_fake_cli(await_min=None))
    assert slept == []
    assert called == ["proc", "flush", "finalize", "cleanup"]


def test_wait_async_noop_when_flag_on_but_no_children(monkeypatch, capsys):
    import cli as cli_mod

    slept = []
    monkeypatch.setattr(ad.time, "sleep", lambda s: slept.append(s))

    cli_mod._wait_for_oneshot_async_delegations(_fake_cli(await_min=15))

    assert slept == []
    out, err = capsys.readouterr()
    assert out == ""
    assert err == ""


def test_wait_async_prints_child_summary_on_stdout(capsys):
    import cli as cli_mod

    gate = threading.Event()

    def runner():
        gate.wait(timeout=5)
        return {
            "status": "completed",
            "summary": "OK",
            "api_calls": 1,
            "duration_seconds": 0.01,
            "model": "m",
        }

    ad.dispatch_async_delegation(
        goal="say ok",
        context=None,
        toolsets=None,
        role="leaf",
        model="m",
        session_key="cli-sess",
        parent_session_id="cli-sess",
        runner=runner,
        max_async_children=3,
    )
    gate.set()

    fake = _fake_cli(await_min=1, session_id="cli-sess")
    cli_mod._wait_for_oneshot_async_delegations(fake)

    out, err = capsys.readouterr()
    assert "OK" in out
    assert err == ""


def test_wait_async_drains_child_already_done_before_waiter(capsys):
    """Race from review: child finishes before the waiter starts.

    Finalize flips the record to 'finalizing' (still live) → queue put →
    terminal. The waiter must therefore always drain the queue, even when
    live_count is already 0 on entry, and print the result.
    """
    import cli as cli_mod

    def runner():
        return {
            "status": "completed",
            "summary": "EARLY",
            "api_calls": 1,
            "duration_seconds": 0.01,
            "model": "m",
        }

    ad.dispatch_async_delegation(
        goal="finish immediately",
        context=None,
        toolsets=None,
        role="leaf",
        model="m",
        session_key="cli-sess",
        parent_session_id="cli-sess",
        runner=runner,
        max_async_children=3,
    )
    # No wait: the worker thread may still be finalizing. Poll until idle,
    # then give the queue-put a beat to land — mirrors the production race.
    assert ad.wait_until_idle_for_session(
        session_key="cli-sess", timeout_s=5.0, poll_interval_s=0.02
    ) == (False, 0)
    deadline = time.monotonic() + 2.0
    while process_registry.completion_queue.empty() and time.monotonic() < deadline:
        time.sleep(0.02)

    fake = _fake_cli(await_min=1, session_id="cli-sess")
    cli_mod._wait_for_oneshot_async_delegations(fake)

    out, err = capsys.readouterr()
    assert "EARLY" in out
    assert err == ""


def test_wait_async_prints_child_error_instead_of_crashing(capsys):
    import cli as cli_mod

    def runner():
        return {
            "status": "error",
            "error": "boom",
            "api_calls": 0,
            "duration_seconds": 0.01,
            "model": "m",
        }

    ad.dispatch_async_delegation(
        goal="explode",
        context=None,
        toolsets=None,
        role="leaf",
        model="m",
        session_key="cli-sess",
        parent_session_id="cli-sess",
        runner=runner,
        max_async_children=3,
    )
    assert ad.wait_until_idle_for_session(
        session_key="cli-sess", timeout_s=5.0, poll_interval_s=0.02
    ) == (False, 0)
    deadline = time.monotonic() + 2.0
    while process_registry.completion_queue.empty() and time.monotonic() < deadline:
        time.sleep(0.02)

    fake = _fake_cli(await_min=1, session_id="cli-sess")
    cli_mod._wait_for_oneshot_async_delegations(fake)

    out, err = capsys.readouterr()
    assert "boom" in out
    assert err == ""


def test_wait_async_batch_prints_results_in_task_order(capsys):
    import cli as cli_mod

    evt = {
        "type": "async_delegation",
        "is_batch": True,
        "results": [
            {"task_index": 1, "summary": "SECOND"},
            {"task_index": 0, "summary": "FIRST"},
        ],
        "session_key": "cli-sess",
        "parent_session_id": "cli-sess",
    }
    process_registry.completion_queue.put(evt)

    fake = _fake_cli(await_min=1, session_id="cli-sess")
    cli_mod._wait_for_oneshot_async_delegations(fake)

    out, err = capsys.readouterr()
    assert out.index("FIRST") < out.index("SECOND")
    assert err == ""


def test_wait_async_timeout_warns_on_stderr_and_does_not_interrupt(capsys):
    import cli as cli_mod

    hold = threading.Event()
    interrupted = {"n": 0}

    def runner():
        hold.wait(timeout=30)
        return {"status": "completed", "summary": "nope"}

    def interrupt_fn():
        interrupted["n"] += 1
        hold.set()

    ad.dispatch_async_delegation(
        goal="hang",
        context=None,
        toolsets=None,
        role="leaf",
        model="m",
        session_key="cli-sess",
        parent_session_id="cli-sess",
        runner=runner,
        interrupt_fn=interrupt_fn,
        max_async_children=3,
    )

    fake = _fake_cli(await_min=0, session_id="cli-sess")  # 0 min → immediate timeout

    cli_mod._wait_for_oneshot_async_delegations(fake)
    hold.set()

    out, err = capsys.readouterr()
    assert "--await-async: timeout na 0 min, 1 delegatie(s) gedood bij afsluiten" in err
    # interrupt_all is the shutdown safety net, NOT this waiter.
    assert interrupted["n"] == 0
    assert ad.has_live_for_session(session_key="cli-sess") is True


def test_apply_await_async_flag_is_noop_outside_oneshot(caplog):
    import logging

    import cli as cli_mod

    fake = SimpleNamespace()
    with caplog.at_level(logging.DEBUG, logger="cli"):
        cli_mod._apply_await_async_flag(fake, 15, one_shot=False)
    assert not hasattr(fake, "_await_async_minutes")
    assert any("--await-async" in r.message for r in caplog.records)


def test_apply_await_async_flag_stores_minutes_in_oneshot():
    import cli as cli_mod

    fake = SimpleNamespace()
    cli_mod._apply_await_async_flag(fake, 20, one_shot=True)
    assert fake._await_async_minutes == 20
