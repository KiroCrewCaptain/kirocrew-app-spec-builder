"""Route tests: the app's git invocations.

Every git run is audited to the security event log before it spawns and is
refused when that audit cannot be written; a missing git or a refusing sandbox
degrades instead of failing the request; git runs through the backend SDK's
sandboxed run, awaited, so a cancelled request kills it; and worktree creation
refuses an existing path.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.routes_facade import routes, routes_source

# _never_touch_the_real_state is an autouse fixture: pytest finds it by the name bound here.
from tests.routes_helpers import (  # noqa: F401
    _make_client,
    _never_touch_the_real_state,
)

# ── git auditing ─────────────────────────────────────────────────────────────


def _stub_run(monkeypatch, *, rc: int = 0, calls: list | None = None):
    """Replace the backend SDK's sandboxed run with one that answers *rc*.

    The host running the suite may have no sandbox backend, and these tests are
    about the AUDIT contract, not about sandboxing or git itself.
    """

    async def _run(argv, *, mode="standard", **kwargs):
        if calls is not None:
            calls.append((list(argv), mode))
        return subprocess.CompletedProcess(argv, rc, b"out\n", b"")

    monkeypatch.setattr(routes, "run_sandboxed_async", _run)


class _Sel:
    """The security event log behind ``ctx.audit``: records each row it is handed."""

    def __init__(self, *, fail_critical: bool = False, fail_queued: bool = False) -> None:
        self.events: list[dict] = []
        self.fail_critical = fail_critical
        self.fail_queued = fail_queued

    def log_api_access(self, **kw):
        self.events.append(kw)
        if kw.get("critical") and self.fail_critical:
            raise OSError("audit log is unwritable")
        if not kw.get("critical") and self.fail_queued:
            raise RuntimeError("sel down")


@pytest.fixture
def sel_rows(monkeypatch):
    """The rows ``ctx.audit`` writes, through the host's own audit writer."""
    from kiro_crew.apps import audit_sdk

    log = _Sel()
    monkeypatch.setattr(audit_sdk, "sel", lambda: log)
    return log


def _git_rows(log: _Sel) -> list[dict]:
    return [e for e in log.events if e.get("operation") == "spec-builder.git"]


@pytest.mark.asyncio
async def test_git_invocations_are_audited_to_sel(tmp_path, monkeypatch, sel_rows):
    """The reported gap: this app spawns git against the user's repository, and a
    worktree create/remove left no audit trail — only app-level spec_worktree_*
    entries, which record neither what git ran nor whether it failed. Every
    invocation and outcome is a ``spec-builder.git`` row of the app's audit seam."""
    calls: list = []
    _stub_run(monkeypatch, calls=calls)
    rc, out, _err = await routes._git(str(tmp_path), "rev-parse", "--show-toplevel")

    events = _git_rows(sel_rows)
    outcomes = [e["outcome"] for e in events]
    assert outcomes[0] == "invoked", outcomes
    assert outcomes[-1] in ("success", "failure"), f"no outcome event: {outcomes}"
    assert all(e["caller"] == "app:spec-builder" and e["source"] == "app" for e in events)
    assert events[0]["critical"] is True, "the invocation row is not the fail-closed write"
    assert events[0]["resources"].startswith("rev-parse in ")
    # Coarse by design: the full argv is never logged (a branch name derives from
    # user input), only the subcommand + working directory.
    assert "--show-toplevel" not in json.dumps(events)
    assert rc == 0 and out == "out"
    # The sandboxed run gets the git argv at the standard tier, the built-in's tier.
    assert calls == [(["git", "-C", str(tmp_path), "rev-parse", "--show-toplevel"], "standard")]


@pytest.mark.asyncio
async def test_git_outcome_audit_failure_does_not_break_the_command(
    tmp_path, monkeypatch, sel_rows
):
    """An OUTCOME audit failure must not break a command that already ran.

    Narrowed from "auditing must never break the flow it audits": the INVOCATION
    event is a precondition for the spawn (a swallowed failure meant git ran on the
    user's repository with no record at all). Losing the outcome event afterwards is
    different — the process has already run, and turning that into an error would
    report a successful command as failed.
    """
    sel_rows.fail_queued = True
    _stub_run(monkeypatch)
    rc, _out, _err = await routes._git(str(tmp_path), "rev-parse", "--show-toplevel")
    assert rc == 0
    outcomes = [e["outcome"] for e in _git_rows(sel_rows)]
    assert outcomes[0] == "invoked" and len(outcomes) > 1, outcomes


# ── missing git degrades ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_missing_git_degrades_instead_of_500(tmp_path, monkeypatch, sel_rows):
    """The reported crash: browsing a folder calls _repo_info -> _git, so on a
    host without git the FileNotFoundError propagated and the project picker's
    first request returned HTTP 500. The app is usable without git (the worktree
    option simply isn't offered), so it must degrade."""

    async def _no_git(argv, **_kw):
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(routes, "run_sandboxed_async", _no_git)

    rc, out, err = await routes._git(str(tmp_path), "rev-parse", "--show-toplevel")
    assert rc == routes._GIT_UNAVAILABLE and out == ""
    assert "git" in err

    # _repo_info must then report "not a git repo" rather than raising.
    assert await routes._repo_info(str(tmp_path)) == {"is_git": False}


@pytest.mark.asyncio
async def test_git_reports_unavailable_when_the_sandbox_refuses(tmp_path, monkeypatch, sel_rows):
    """Same contract when the sandbox cannot prepare the spawn at all: the SDK raises
    the gateway's own SandboxUnavailableError, which is how a host without a sandbox
    backend answers."""
    from kiro_crew.apps.backend_sdk import SandboxUnavailableError

    async def _refused(argv, **_kw):
        raise SandboxUnavailableError("sandbox backend unavailable")

    monkeypatch.setattr(routes, "run_sandboxed_async", _refused)
    rc, _out, err = await routes._git(str(tmp_path), "status")
    assert rc == routes._GIT_UNAVAILABLE
    assert "unavailable" in err
    assert [e["outcome"] for e in _git_rows(sel_rows)] == ["invoked", "error"]


# ── worktree creation ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_create_worktree_still_refuses_an_existing_path(tmp_path, monkeypatch):
    """Non-vacuous: offloading the probe must not lose the guard — an existing
    sibling path still aborts before git runs."""
    repo = Path(os.path.realpath(tmp_path)) / "repo"
    repo.mkdir()
    (repo.parent / "repo-wt-taken").mkdir()

    ran: list[tuple] = []

    async def _git(cwd, *args):
        ran.append(args)
        return 0, "", ""

    monkeypatch.setattr(routes, "_git", _git)
    monkeypatch.setattr(routes, "_repo_info", lambda p: _async_value({"default_base": "main"}))

    out = await routes._create_worktree(str(repo), "taken")
    assert isinstance(out, str) and "already exists" in out
    assert ran == [], "git ran despite the path already existing"


async def _async_value(v):
    return v


# ── git needs its audit ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_git_refuses_to_run_when_the_invocation_cannot_be_audited(
    tmp_path, monkeypatch, bound_ctx
):
    """The reported gap: the invocation record was best-effort, so this app could
    spawn git on the user's repository with no record. The invocation event is a
    precondition for the spawn: a context without the audit seam runs no git."""
    spawned: list[list[str]] = []

    async def _spawn(argv, **_kw):
        spawned.append(argv)
        raise AssertionError("git was spawned without an audit record")

    monkeypatch.setattr(routes, "run_sandboxed_async", _spawn)
    monkeypatch.setattr(bound_ctx, "audit", None)

    rc, out, err = await routes._git(str(tmp_path), "rev-parse", "--show-toplevel")

    assert rc == routes._GIT_UNAVAILABLE
    assert "audit" in err
    assert spawned == []

    src = inspect.getsource(routes._git)
    gate = 'await asyncio.to_thread(_audit_tool, "invoked", subcommand, cwd, critical=True)'
    assert gate in src, "the invocation audit is not the critical, off-loop form"
    assert src.index(gate) < src.index("run_sandboxed_async("), "git is spawned before the audit"
    # Outcome events stay queued and best-effort: they must NOT be critical, or a
    # failed log write would turn a command that already ran into an error.
    for outcome in ('"error"', '"success" if rc == 0 else "failure"'):
        for line in src.splitlines():
            if f"_audit_tool({outcome}" in line:
                assert "critical" not in line, f"outcome audit made critical: {line.strip()}"
    assert src.count('_audit_tool("error"') >= 1


@pytest.mark.asyncio
async def test_git_refuses_when_only_the_durable_audit_write_fails(
    tmp_path, monkeypatch, sel_rows
):
    """The default audit path ENQUEUES the row and a background writer flushes it, so
    a queued write only proves the enqueue did not raise -- the record can still be
    dropped when the log is unwritable, leaving git unaudited. The invocation row is
    written through ``record_or_raise`` with the log's ``critical`` flag, which
    raises on a filesystem failure.

    The stub models exactly that asymmetry: a queued (non-critical) call succeeds, a
    critical one raises. A gate that never asked for durability would pass."""
    spawned: list[list[str]] = []

    async def _spawn(argv, **_kw):
        spawned.append(argv)
        raise AssertionError("git was spawned without a durable audit record")

    monkeypatch.setattr(routes, "run_sandboxed_async", _spawn)
    sel_rows.fail_critical = True

    rc, _out, err = await routes._git(str(tmp_path), "rev-parse", "--show-toplevel")

    assert rc == routes._GIT_UNAVAILABLE, rc
    assert "audit" in err
    assert spawned == [], "git ran despite the audit write failing"
    calls = _git_rows(sel_rows)
    assert (
        calls and calls[0]["critical"] is True
    ), f"the invocation audit did not ask for a durable write: {calls}"


def test_only_the_invocation_audit_is_critical():
    """Source guard on the calls: the precondition event is durable, the outcome
    events stay queued. Making the outcomes critical would let a failed log write
    turn a command that already ran into an error."""
    src = inspect.getsource(routes._git)
    critical_lines = [ln.strip() for ln in src.splitlines() if "critical=True" in ln]
    assert len(critical_lines) == 1, f"expected exactly one critical audit: {critical_lines}"
    assert '"invoked"' in critical_lines[0], critical_lines[0]
    # And it is awaited off the loop, because a critical write is synchronous I/O.
    assert "asyncio.to_thread(_audit_tool" in critical_lines[0], critical_lines[0]


def test_audit_helper_defaults_to_queued():
    """`_audit_tool` must keep its non-critical default: every other caller of it is
    an outcome event, and flipping the default would make them all blocking."""
    sig = inspect.signature(routes._audit_tool)
    assert sig.parameters["critical"].default is False


# ── git is killed with the request ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_cancelled_git_is_killed_before_the_handler_unwinds(tmp_path, monkeypatch, sel_rows):
    """The reported leak: only an await tied git's lifetime to the request. Cancel the
    handler mid-run and git ran on -- `worktree add` would create a worktree and a
    branch after the request that asked for it was gone.

    Driven through the REAL backend SDK run: only the sandbox's argv preparation is
    replaced (with a child that would run for a minute), so the spawn, the cancel and
    the kill are the gateway's own. The child must be dead when the cancellation
    reaches the caller."""
    from kiro_crew import sandbox

    real_spawn = sandbox.create_subprocess_limited
    started: list = []
    spawned = asyncio.Event()

    async def _prepare(argv, mode, *, env=None, strip_python_env=False, **_kw):
        return [sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), None

    async def _spawn(*argv, **kwargs):
        proc = await real_spawn(*argv, **kwargs)
        started.append(proc)
        spawned.set()
        return proc

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", _prepare)
    monkeypatch.setattr(sandbox, "create_subprocess_limited", _spawn)

    task = asyncio.ensure_future(routes._git(str(tmp_path), "worktree", "add", "x"))
    try:
        await asyncio.wait_for(spawned.wait(), timeout=30)
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=30)

    (proc,) = started
    assert proc.returncode is not None, "the spawned git process outlived the cancelled request"
    outcomes = [e["outcome"] for e in _git_rows(sel_rows)]
    assert outcomes == ["invoked", "error"], outcomes


def test_git_awaits_the_sandboxed_run_directly():
    """Source guard: the run is awaited in ``_git`` itself, never handed to a task, a
    shield or a thread, so a cancelled request cancels the run, which kills its child.
    Every arm that re-raises records the error first."""
    tree = ast.parse(routes_source())
    target = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_git"
    )
    awaited = [
        node.value.func.id
        for node in ast.walk(target)
        if isinstance(node, ast.Await)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
    ]
    assert "run_sandboxed_async" in awaited
    names = {n.attr if isinstance(n, ast.Attribute) else n.id for n in ast.walk(target) if isinstance(n, (ast.Attribute, ast.Name))}
    assert not names & {"shield", "create_task", "ensure_future"}, names & {"shield", "create_task", "ensure_future"}
    reraise_arms = [
        handler
        for handler in (h for t in ast.walk(target) if isinstance(t, ast.Try) for h in t.handlers)
        if any(isinstance(n, ast.Raise) and n.exc is None for n in ast.walk(handler))
    ]
    assert reraise_arms, "_git no longer re-raises a cancellation; this guard needs rewriting"
    for arm in reraise_arms:
        calls = [
            n.func.id
            for n in ast.walk(arm)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
        ]
        assert "_audit_tool" in calls, "an arm of _git re-raises without recording the error"
