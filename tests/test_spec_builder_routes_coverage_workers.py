"""Spec Builder's route module below HTTP: git, worktrees, worker slots, the relay, discovery.

``_git`` runs with the backend SDK's ``run_sandboxed_async`` replaced, so neither a
real ``git`` nor the OS sandbox is needed. Then worktree creation, removal and
rollback; the worker slot a spec runs in (ensure, tear down, halt), driven through
the bound context's real ``ChatSlotSDK`` with the gateway functions behind it
stubbed at their own modules; the relay that serializes a slot's transcript and
dispatches a turn; and the discovery of folder specs and the preparation of a spec
directory.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from harness import use_dashboard_state
from tests import spec_builder_routes_coverage_helpers
from tests.spec_builder_routes_coverage_helpers import (
    CRED_NAME,
    _closed_by_gateway,
    _entry,
    _no_rehydrate,
    _Slot,
    _spec_tree,
    _State,
    _write_index,
)

from tests.routes_facade import routes as r
from tests.routes_helpers import _inline_sensitive_gate
from kiro_crew.testing.synthetic_credentials import github_classic

# pytest resolves a fixture in the requesting test's module, so each shared
# fixture this module uses is bound here by name.
_no_autonudge = spec_builder_routes_coverage_helpers._no_autonudge
_pin_state_dir = spec_builder_routes_coverage_helpers._pin_state_dir
_quiet_sel = spec_builder_routes_coverage_helpers._quiet_sel
_real_nudge = spec_builder_routes_coverage_helpers._real_nudge


# -- git ----------------------------------------------------------------------


def _git_run(rc: int = 0, out: bytes = b"", err: bytes = b""):
    """Replace the backend SDK's sandboxed run, so no subprocess and no real git is needed.

    ``run_sandboxed_async`` prepares the OS sandbox spawn and starts git; a GitHub
    runner has neither that backend nor a guarantee of git, so the app's binding is
    replaced with one that answers the ``CompletedProcess`` the SDK returns.
    """

    async def _completed(argv, **_kw):
        return subprocess.CompletedProcess(argv, rc, out, err)

    run = mock.AsyncMock(side_effect=_completed)
    return run, mock.patch.object(r, "run_sandboxed_async", run)


def _git_rows(log) -> list:
    """The ``spec-builder.git`` rows ``ctx.audit`` handed the stub SEL."""
    return [
        c.kwargs
        for c in log.log_api_access.call_args_list
        if c.kwargs.get("operation") == "spec-builder.git"
    ]


class TestGit:
    @pytest.mark.asyncio
    async def test_a_successful_command_returns_trimmed_streams(self, tmp_path):
        run, patch = _git_run(0, b"  /repo/root\n", b"")
        with patch:
            rc, out, err = await r._git(str(tmp_path), "rev-parse", "--show-toplevel")
        assert (rc, out, err) == (0, "/repo/root", "")

    @pytest.mark.asyncio
    async def test_every_git_child_runs_through_the_sandboxed_run_at_the_standard_tier(
        self, tmp_path
    ):
        # The SDK's run prepares the spawn, scrubs the environment, applies the
        # resource limits and removes its scrubbed-env file on every outcome, so the
        # app hands it the bare argv and the tier and nothing else.
        run, patch = _git_run()
        with patch:
            await r._git(str(tmp_path), "worktree", "prune")
        run.assert_awaited_once_with(
            ["git", "-C", str(tmp_path), "worktree", "prune"], mode="standard"
        )

    @pytest.mark.asyncio
    async def test_a_nonzero_return_code_is_reported_not_raised(self, tmp_path, _quiet_sel):
        _run, patch = _git_run(128, b"", b"fatal: not a git repository")
        with patch:
            rc, _out, err = await r._git(str(tmp_path), "rev-parse")
        assert rc == 128 and "not a git repository" in err
        rows = _git_rows(_quiet_sel)
        assert [row["outcome"] for row in rows] == ["invoked", "failure"]
        # Only the pre-spawn row gates the spawn, so only it is written fail-closed.
        assert [row.get("critical", False) for row in rows] == [True, False]

    @pytest.mark.asyncio
    async def test_it_refuses_to_spawn_when_the_invocation_cannot_be_audited(self, tmp_path):
        # Audit-or-deny: a process this app runs on the user's repository must be
        # reconstructable from the audit log, so no record means no spawn.
        run, patch = _git_run()
        with patch, mock.patch.object(r, "_audit_tool", return_value=False):
            rc, out, err = await r._git(str(tmp_path), "worktree", "add")
        assert rc == r._GIT_UNAVAILABLE
        assert out == "" and "audit unavailable" in err
        run.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_sandbox_that_cannot_build_an_argv_degrades_instead_of_500ing(self, tmp_path):
        with mock.patch.object(
            r, "run_sandboxed_async", mock.AsyncMock(side_effect=RuntimeError("no backend"))
        ):
            rc, _out, err = await r._git(str(tmp_path), "rev-parse")
        assert rc == r._GIT_UNAVAILABLE and "RuntimeError" in err

    @pytest.mark.asyncio
    async def test_no_git_on_the_host_degrades_instead_of_500ing(self, tmp_path):
        # Browsing a folder calls _repo_info, so letting this propagate turned the
        # project picker's first request into a 500 on a machine without git.
        with mock.patch.object(
            r, "run_sandboxed_async", mock.AsyncMock(side_effect=FileNotFoundError("git"))
        ):
            rc, _out, err = await r._git(str(tmp_path), "rev-parse")
        assert rc == r._GIT_UNAVAILABLE and err == "git is not installed"

    @pytest.mark.asyncio
    async def test_a_cancel_reaches_the_sandboxed_run_and_is_audited_then_re_raised(
        self, tmp_path, _quiet_sel
    ):
        # The SDK kills and reaps git when the task awaiting its run is cancelled,
        # so the run must be awaited in the request's own task, never detached.
        started = asyncio.Event()
        seen: list[str] = []

        async def _hang(argv, **_kw):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                seen.append("cancelled")
                raise

        with mock.patch.object(r, "run_sandboxed_async", _hang):
            task = asyncio.ensure_future(r._git(str(tmp_path), "worktree", "add"))
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=5)
        assert seen == ["cancelled"]
        rows = _git_rows(_quiet_sel)
        assert [row["outcome"] for row in rows] == ["invoked", "error"]
        assert rows[-1]["error"] == "CancelledError"

    @pytest.mark.asyncio
    async def test_a_command_with_no_arguments_still_audits_a_blank_subcommand(
        self, tmp_path, sel_private_root
    ):
        from kiro_crew.apps import audit_sdk
        from kiro_crew.sel import sel as real_sel

        _run, patch = _git_run()
        # The host's own log behind ctx.audit, in place of this module's stub.
        with patch, mock.patch.object(audit_sdk, "sel", real_sel):
            await r._git(str(tmp_path))
        raw = (sel_private_root / "security_events.jsonl").read_text(encoding="utf-8")
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        git_rows = [row for row in rows if row["operation"] == "spec-builder.git"]
        assert git_rows, "the invocation must be audited"
        # resources is "<subcommand> in <cwd>[ (rc N)]": the subcommand is blank.
        assert [row["resources"].partition(" in ")[0] for row in git_rows] == [""] * len(git_rows)


class TestRepoInfo:
    @pytest.mark.asyncio
    async def test_a_path_outside_a_repository(self):
        with mock.patch.object(r, "_git", mock.AsyncMock(return_value=(128, "", "fatal"))):
            assert await r._repo_info("/tmp/x") == {"is_git": False}

    @pytest.mark.asyncio
    async def test_a_repository_with_an_origin_main_base(self):
        calls = {
            ("rev-parse", "--show-toplevel"): (0, "/repo", ""),
            ("rev-parse", "--abbrev-ref", "HEAD"): (0, "feature/x", ""),
            ("rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"): (0, "sha", ""),
        }

        async def _fake(cwd, *args):
            return calls.get(tuple(args), (1, "", ""))

        with mock.patch.object(r, "_git", _fake):
            assert await r._repo_info("/repo") == {
                "is_git": True,
                "root": "/repo",
                "branch": "feature/x",
                "default_base": "refs/remotes/origin/main",
            }

    @pytest.mark.asyncio
    async def test_with_no_known_remote_base_it_falls_back_to_the_current_branch(self):
        async def _fake(cwd, *args):
            if args[:2] == ("rev-parse", "--show-toplevel"):
                return 0, "/repo", ""
            if args == ("rev-parse", "--abbrev-ref", "HEAD"):
                return 0, "trunk", ""
            return 1, "", ""

        with mock.patch.object(r, "_git", _fake):
            info = await r._repo_info("/repo")
        assert info["default_base"] == "trunk"

    @pytest.mark.asyncio
    async def test_an_empty_toplevel_is_not_a_repository(self):
        with mock.patch.object(r, "_git", mock.AsyncMock(return_value=(0, "", ""))):
            assert await r._repo_info("/tmp/x") == {"is_git": False}


class TestWorktreeCreation:
    @pytest.mark.asyncio
    async def test_it_refuses_to_reuse_an_existing_path(self, tmp_path):
        root = tmp_path / "repo"
        root.mkdir()
        (tmp_path / "repo-wt-demo").mkdir()
        result = await r._create_worktree(str(root), "demo")
        assert isinstance(result, str) and "already exists" in result

    @pytest.mark.asyncio
    async def test_a_successful_creation_returns_the_sibling_path_and_branch(self, tmp_path):
        root = tmp_path / "repo"
        root.mkdir()
        seen: list[tuple] = []

        async def _fake(cwd, *args):
            seen.append(args)
            return 0, "/repo", ""

        with (
            mock.patch.object(r, "_git", _fake),
            mock.patch.object(
                r, "_repo_info", mock.AsyncMock(return_value={"default_base": "origin/main"})
            ),
        ):
            result = await r._create_worktree(str(root), "demo")
        assert result == (str(tmp_path / "repo-wt-demo"), "spec/demo")
        assert seen[-1] == (
            "worktree",
            "add",
            str(tmp_path / "repo-wt-demo"),
            "-b",
            "spec/demo",
            "origin/main",
        )

    @pytest.mark.asyncio
    async def test_a_failed_git_call_reports_its_last_line_redacted(self, tmp_path):
        root = tmp_path / "repo"
        root.mkdir()
        with (
            mock.patch.object(
                r, "_git", mock.AsyncMock(return_value=(128, "", f"noise\nfatal: {CRED_NAME}"))
            ),
            mock.patch.object(r, "_repo_info", mock.AsyncMock(return_value={})),
        ):
            result = await r._create_worktree(str(root), "demo")
        assert isinstance(result, str)
        assert result.startswith("fatal: ") and CRED_NAME not in result

    @pytest.mark.asyncio
    async def test_a_failure_with_no_stderr_still_reports_the_return_code(self, tmp_path):
        root = tmp_path / "repo"
        root.mkdir()
        with (
            mock.patch.object(r, "_git", mock.AsyncMock(return_value=(3, "", ""))),
            mock.patch.object(r, "_repo_info", mock.AsyncMock(return_value={})),
        ):
            result = await r._create_worktree(str(root), "demo")
        assert result == "git worktree add failed (rc=3)"


class TestWorktreeRemoval:
    @pytest.mark.asyncio
    async def test_it_prunes_before_deleting_the_branch(self):
        seen: list[tuple] = []

        async def _fake(cwd, *args):
            seen.append(args)
            return 0, "", ""

        with mock.patch.object(r, "_git", _fake):
            await r._remove_worktree("/repo", "/repo-wt-demo", "spec/demo")
        # A leftover registration keeps the branch checked-out from git's view.
        assert seen == [
            ("worktree", "remove", "--force", "/repo-wt-demo"),
            ("worktree", "prune"),
            ("branch", "-D", "spec/demo"),
        ]

    @pytest.mark.asyncio
    async def test_without_a_branch_only_the_worktree_is_removed(self):
        seen: list[tuple] = []

        async def _fake(cwd, *args):
            seen.append(args)
            return 0, "", ""

        with mock.patch.object(r, "_git", _fake):
            await r._remove_worktree("/repo", "/repo-wt-demo")
        assert ("branch", "-D", "") not in seen
        assert len(seen) == 2

    @pytest.mark.asyncio
    async def test_missing_arguments_make_it_a_no_op(self):
        git = mock.AsyncMock()
        with mock.patch.object(r, "_git", git):
            await r._remove_worktree("", "/wt")
            await r._remove_worktree("/repo", "")
        git.assert_not_awaited()


class TestRollbackWorktreeIfOurs:
    @pytest.mark.asyncio
    async def test_nothing_was_created_so_nothing_is_removed(self):
        remove = mock.AsyncMock()
        with mock.patch.object(r, "_remove_worktree", remove):
            assert (
                await r._rollback_worktree_if_ours(
                    "demo",
                    was_ours=True,
                    repo_root="/repo",
                    created_worktree="",
                    worktree_branch="spec/demo",
                )
                is False
            )
        remove.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_entry_that_is_no_longer_ours_is_left_alone(self):
        # remove --force plus branch -D would discard the REPLACEMENT spec's
        # uncommitted work; an orphaned worktree is recoverable by hand.
        remove = mock.AsyncMock()
        with mock.patch.object(r, "_remove_worktree", remove):
            assert (
                await r._rollback_worktree_if_ours(
                    "demo",
                    was_ours=False,
                    repo_root="/repo",
                    created_worktree="/repo-wt-demo",
                    worktree_branch="spec/demo",
                )
                is False
            )
        remove.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_our_own_worktree_is_removed(self):
        remove = mock.AsyncMock()
        with mock.patch.object(r, "_remove_worktree", remove):
            assert (
                await r._rollback_worktree_if_ours(
                    "demo",
                    was_ours=True,
                    repo_root="/repo",
                    created_worktree="/repo-wt-demo",
                    worktree_branch="spec/demo",
                )
                is True
            )
        remove.assert_awaited_once_with("/repo", "/repo-wt-demo", "spec/demo")


# -- worker slots -------------------------------------------------------------


def _worker_entry(tmp_path: Path, **over) -> dict:
    """An index entry whose working dir is a real project directory under *tmp_path*.

    A subdirectory, never ``tmp_path`` itself: the seam's ``open`` judges a new
    slot's project with the new-chat route's own check, which on macOS refuses a
    directory that overlaps the data home (the conftest's ``kirocrew-home``).
    """
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return _entry(project / "spec", **over)


def _saved_by_us(state: _State, rows: list | None = None):
    """Give *state* a conversation log whose saved transcript records this app as owner.

    The seam reads the owner off the transcript's metadata line before it restores
    a cold key or serves its saved rows, and brings back only this app's own.
    """
    state.conversation_log = SimpleNamespace(  # type: ignore[assignment]
        get_metadata=mock.Mock(return_value={"app": r.APP_NAME}),
        read_messages=mock.Mock(return_value=list(rows or [])),
    )
    return state.conversation_log


def _rehydrate(**kw):
    """The gateway's transcript restore, which the seam's ``restore`` runs."""
    return mock.patch(
        "kiro_crew.dashboard.chat_persistence.rehydrate_slot_from_history_async",
        mock.AsyncMock(**kw),
    )


class TestEnsureWorkerSlot:
    @pytest.mark.asyncio
    async def test_no_state_yields_no_slot(self, tmp_path):
        assert await r._ensure_worker_slot(None, "demo", _entry(tmp_path)) is None

    @pytest.mark.asyncio
    async def test_a_name_that_fails_the_admission_predicate_is_refused(self, tmp_path, _quiet_sel):
        # The name becomes a slot key and then a history key, so an unbounded
        # value would flow into core's session-key parsing.
        state = _State()
        assert await r._ensure_worker_slot(state, CRED_NAME, _entry(tmp_path)) is None
        assert state._slots == {}
        ops = [
            c.kwargs["operation"].removeprefix("spec-builder.")
            for c in _quiet_sel.log_api_access.call_args_list
        ]
        assert "spec_slot_name_denied" in ops

    @pytest.mark.asyncio
    async def test_denied_name_audit_redacts_before_truncating(self, tmp_path, _quiet_sel):
        """A credential straddling the 64-char audit cut must not leak.

        The old spelling ``_redact(name[:64])`` sliced first, so a key cut at
        the boundary lost its tail, stopped matching the credential regex, and
        the raw prefix escaped into the SEL audit row.

        The fabricated AKIA-shaped literal is deliberately inlined rather than
        bound to a ``secret``-named variable: CodeQL's name-based sensitive-
        source heuristic would otherwise taint this real call path and flag
        every downstream ``logger.warning(..., name, ...)`` in production code
        as clear-text secret logging (10 false alerts on unchanged lines).
        """
        # fails the grammar; the 64-char cut lands 8 chars into the token (a
        # GitHub token: an AWS key ID is an identifier the redactor keeps visible)
        name = "x" * 56 + github_classic(seed=71) + " tail"
        state = _State()
        assert await r._ensure_worker_slot(state, name, _entry(tmp_path)) is None
        denied = [
            c.kwargs["resources"]
            for c in _quiet_sel.log_api_access.call_args_list
            if c.kwargs["operation"] == "spec-builder.spec_slot_name_denied"
        ]
        assert denied, "the denial must still be audited"
        assert all(github_classic(seed=71)[:8] not in res for res in denied)

    @pytest.mark.asyncio
    async def test_a_cold_slot_is_created_scoped_and_titled(self, tmp_path):
        state = _State()
        with _no_rehydrate():
            slot = await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        assert slot is not None
        assert slot._app == r.APP_NAME
        # cwd for the worker's CLI process; without it every tool pill is cd-noise.
        assert slot.project == str(Path(os.path.realpath(tmp_path / "project")))
        assert slot.title == "Spec: demo"
        assert state.titles == [("spec-builder-demo", "Spec: demo")]

    @pytest.mark.asyncio
    async def test_the_persisted_transcript_is_pulled_back_before_a_slot_exists(self, tmp_path):
        state = _State()
        _saved_by_us(state)
        registered_at_restore: list[dict] = []

        async def _restore(*_a, **_kw):
            registered_at_restore.append(dict(state._slots))
            return None

        with _rehydrate(side_effect=_restore) as rehydrate:
            await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        rehydrate.assert_awaited_once()
        assert rehydrate.await_args.kwargs["adopt_closed"] is True
        assert registered_at_restore == [{}]

    @pytest.mark.asyncio
    async def test_a_creating_caller_must_not_adopt_a_closed_transcript(self, tmp_path):
        # A delete leaves the old spec's archived transcript on disk under a
        # name-derived key, so a fresh spec must not be handed that conversation.
        state = _State()
        _saved_by_us(state)
        with _rehydrate(return_value=None) as rehydrate:
            await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path), adopt_closed=False)
        assert rehydrate.await_args.kwargs["adopt_closed"] is False

    @pytest.mark.asyncio
    async def test_a_restored_transcript_is_audited(self, tmp_path, _quiet_sel):
        state = _State()
        _saved_by_us(state)
        restored = _Slot("spec-builder-demo")
        with _rehydrate(return_value=restored):
            await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        ops = [
            c.kwargs["operation"].removeprefix("spec-builder.")
            for c in _quiet_sel.log_api_access.call_args_list
        ]
        assert "spec_transcript_restored" in ops

    @pytest.mark.asyncio
    async def test_a_failing_restore_leaves_the_app_working(self, tmp_path):
        state = _State()
        _saved_by_us(state)
        with _rehydrate(side_effect=RuntimeError("bad transcript")) as rehydrate:
            slot = await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        rehydrate.assert_awaited_once()
        assert slot is not None

    @pytest.mark.asyncio
    async def test_a_slot_owned_by_another_app_is_refused_not_taken_over(
        self, tmp_path, _quiet_sel
    ):
        state = _State(**{"spec-builder-demo": _Slot("spec-builder-demo", app="issue-radar")})
        with _no_rehydrate():
            assert await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path)) is None
        # Its ownership and project must be untouched.
        assert state._slots["spec-builder-demo"]._app == "issue-radar"
        assert state._slots["spec-builder-demo"].project is None
        assert ("spec-builder.spec_slot_foreign_denied", "demo: held by another owner") in [
            (c.kwargs["operation"], c.kwargs["resources"])
            for c in _quiet_sel.log_api_access.call_args_list
        ]

    @pytest.mark.asyncio
    async def test_an_unscoped_slot_under_our_key_is_somebody_elses_conversation(self, tmp_path):
        state = _State(**{"spec-builder-demo": _Slot("spec-builder-demo", app=None)})
        with _no_rehydrate():
            assert await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path)) is None

    @pytest.mark.asyncio
    async def test_our_own_existing_slot_is_adopted_and_keeps_its_project(self, tmp_path):
        # The seam stamps a project on a NEW slot only: a slot that already exists
        # keeps the one it runs in, and the app writes none itself.
        existing = _Slot("spec-builder-demo")
        existing.project = str(tmp_path / "where-it-runs")
        state = _State(**{"spec-builder-demo": existing})
        with _no_rehydrate():
            slot = await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        assert slot is existing
        assert existing.project == str(tmp_path / "where-it-runs")
        assert existing.title == "Spec: demo"

    @pytest.mark.asyncio
    async def test_an_already_titled_slot_keeps_its_title(self, tmp_path):
        existing = _Slot("spec-builder-demo")
        existing.title = "Renamed by the user"
        existing._titled = True
        state = _State(**{"spec-builder-demo": existing})
        with _no_rehydrate():
            await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        assert existing.title == "Renamed by the user"
        assert state.titles == []

    @pytest.mark.asyncio
    async def test_an_indexed_working_dir_that_no_longer_validates_refuses_the_slot(
        self, tmp_path, _quiet_sel
    ):
        state = _State()
        meta = _entry(tmp_path / "spec", working_dir=str(tmp_path / "deleted-project"))
        with _no_rehydrate():
            assert await r._ensure_worker_slot(state, "demo", meta) is None
        ops = [
            c.kwargs["operation"].removeprefix("spec-builder.")
            for c in _quiet_sel.log_api_access.call_args_list
        ]
        assert "spec_working_dir_denied" in ops

    @pytest.mark.asyncio
    async def test_a_missing_working_dir_key_counts_as_unusable(self, tmp_path):
        # An unscoped slot is worse than a mis-scoped one: chat_runner passes
        # cwd=slot.project, so the worker would inherit the GATEWAY's cwd.
        state = _State()
        meta = {"spec_dir": str(tmp_path / "spec")}
        with _no_rehydrate():
            assert await r._ensure_worker_slot(state, "demo", meta) is None

    @pytest.mark.asyncio
    async def test_a_spec_replaced_while_the_slot_was_acquired_is_refused(self, tmp_path):
        state = _State()
        _saved_by_us(state)
        r._SLOT_KEYS["demo"] = "spec-builder-demo-0123abcd"

        async def _swap_identity(*_a, **_kw):
            r._SLOT_KEYS["demo"] = "spec-builder-demo-ffffffff"
            return None

        with _rehydrate(side_effect=_swap_identity) as rehydrate:
            assert await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path)) is None
        rehydrate.assert_awaited_once()
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_a_replacement_landing_after_the_working_dir_check_is_refused(self, tmp_path):
        state = _State()
        r._SLOT_KEYS["demo"] = "spec-builder-demo-0123abcd"
        real_safe_dir = r._safe_dir

        def _safe_then_swap(raw, **kw):
            r._SLOT_KEYS["demo"] = "spec-builder-demo-ffffffff"
            return real_safe_dir(raw, **kw)

        with _no_rehydrate(), mock.patch.object(r, "_safe_dir", _safe_then_swap):
            assert await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path)) is None
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_a_slot_that_rejects_its_title_is_still_returned(self, tmp_path):
        # Titling is best-effort -- a slot that refuses the write must not take the
        # whole request down -- and an existing slot's project is never written.
        class _Frozen(_Slot):
            _ready = False

            def __setattr__(self, name, value):
                if name in ("project", "title") and self._ready:
                    raise RuntimeError("slot is frozen")
                super().__setattr__(name, value)

        frozen = _Frozen("spec-builder-demo")
        frozen._ready = True
        state = _State(**{"spec-builder-demo": frozen})
        with _no_rehydrate():
            slot = await r._ensure_worker_slot(state, "demo", _worker_entry(tmp_path))
        assert slot is frozen
        assert frozen.title == ""  # the title write aborted
        assert frozen.project is None
        assert state.titles == []


class TestSlotIdentityMoved:
    def test_an_unchanged_mapping_has_not_moved(self):
        r._SLOT_KEYS["demo"] = "spec-builder-demo-0123abcd"
        assert r._slot_identity_moved("demo", "spec-builder-demo-0123abcd") is False

    def test_a_rewritten_mapping_has_moved_and_is_audited(self, _quiet_sel):
        r._SLOT_KEYS["demo"] = "spec-builder-demo-ffffffff"
        assert r._slot_identity_moved("demo", "spec-builder-demo-0123abcd") is True
        ops = [
            c.kwargs["operation"].removeprefix("spec-builder.")
            for c in _quiet_sel.log_api_access.call_args_list
        ]
        assert "spec_slot_replaced_midflight" in ops


class _WatchedSlots(dict):
    """A slot registry that records every write made to it after it is built."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.writes: list[tuple[str, str]] = []

    def __setitem__(self, key, value):
        self.writes.append(("set", key))
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self.writes.append(("del", key))
        super().__delitem__(key)

    def pop(self, key, *default):
        self.writes.append(("pop", key))
        return super().pop(key, *default)

    def setdefault(self, key, default=None):
        self.writes.append(("setdefault", key))
        return super().setdefault(key, default)


def _gateway_close(side_effect):
    """Replace the gateway's slot close (``chat_handlers.close_slot``) the seam's archive runs."""
    return mock.patch(
        "kiro_crew.dashboard.chat_handlers.close_slot", mock.AsyncMock(side_effect=side_effect)
    )


def _pending_turn() -> asyncio.Task:
    """A real turn task that runs until it is cancelled, as ``slot.task`` holds one."""
    return asyncio.ensure_future(asyncio.Event().wait())


class TestTeardownWorkerSlot:
    @pytest.mark.asyncio
    async def test_no_state_is_reported_as_nothing_at_risk(self):
        assert await r._teardown_worker_slot(None, "demo") is True

    @pytest.mark.asyncio
    async def test_a_pinned_caller_that_captured_nothing_tears_nothing_down(self):
        state = _State(**{"spec-builder-demo": _Slot("spec-builder-demo")})
        assert await r._teardown_worker_slot(state, "demo", only_slot=None) is True
        assert "spec-builder-demo" in state._slots

    @pytest.mark.asyncio
    async def test_an_absent_slot_is_nothing_at_risk(self):
        assert await r._teardown_worker_slot(_State(), "demo") is True

    @pytest.mark.asyncio
    async def test_a_slot_replaced_since_capture_is_left_alone(self):
        live = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": live})
        captured = _Slot("spec-builder-demo")
        assert await r._teardown_worker_slot(state, "demo", only_slot=captured) is True
        assert state._slots["spec-builder-demo"] is live

    @pytest.mark.asyncio
    async def test_a_foreign_slot_is_never_deleted_by_name_collision(self):
        state = _State(**{"spec-builder-demo": _Slot("spec-builder-demo", app="issue-radar")})
        assert await r._teardown_worker_slot(state, "demo") is True
        assert "spec-builder-demo" in state._slots

    @pytest.mark.asyncio
    async def test_a_slot_whose_own_key_is_malformed_is_not_ours_to_archive(self):
        # The captured key fails the grammar, so the lookup falls back to the name.
        # The slot found there carries a key that is not one of this app's, so the
        # seam does not count it as ours: nothing is closed and nothing is at risk.
        slot = _Slot("spec-builder-demo")
        slot.key = "not a slot key"  # type: ignore[assignment]
        state = _State(**{"spec-builder-demo": slot})
        with _closed_by_gateway(state) as close:
            assert await r._teardown_worker_slot(state, "demo", only_slot=slot) is True
        close.assert_not_awaited()
        assert state._slots == {"spec-builder-demo": slot}

    @pytest.mark.asyncio
    async def test_queued_work_is_dropped_and_the_turn_cancelled_before_the_gateway_closes(self):
        slot = _Slot("spec-builder-demo", running=True)
        slot._queue = [{"id": "q1", "content": "next prompt"}]
        slot._pending_synthesis = True
        task = _pending_turn()
        slot.task = task
        state = _State(**{"spec-builder-demo": slot})
        at_close: list[tuple] = []

        async def _close(_state, closing, key):
            at_close.append((task.done(), list(closing._queue), closing._pending_synthesis))
            _state._slots.pop(key, None)

        with _gateway_close(_close) as close:
            assert await r._teardown_worker_slot(state, "demo") is True
        assert state._slots == {}
        # _run_chat's end-of-turn block would otherwise start the next prompt.
        assert slot._queue == [] and slot._pending_synthesis is False
        assert task.cancelled()
        # The gateway's own close, which saves the transcript as closed, runs last.
        close.assert_awaited_once_with(state, slot, "spec-builder-demo")
        assert at_close == [(True, [], False)]

    @pytest.mark.asyncio
    async def test_a_failed_archive_is_tolerated_when_it_was_not_required(self):
        # The gateway's close took the slot and its save failed: no conversation of
        # ours is at risk here, and the app puts nothing back itself.
        slot = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": slot})

        async def _pop_then_fail(_state, _slot, key):
            _state._slots.pop(key, None)
            raise OSError("disk full")

        with _gateway_close(_pop_then_fail):
            assert await r._teardown_worker_slot(state, "demo") is True
        assert state._slots == {}

    @pytest.mark.asyncio
    async def test_a_required_archive_that_fails_is_reported_and_the_slot_kept(self, _quiet_sel):
        # The transcript is the user's data: reporting success would discard a
        # conversation that was never written. The gateway's close owns the put-back.
        slot = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": slot})
        with _closed_by_gateway(state, fail=OSError("disk full")):
            assert await r._teardown_worker_slot(state, "demo", require_archive=True) is False
        assert state._slots["spec-builder-demo"] is slot
        ops = [
            c.kwargs["operation"].removeprefix("spec-builder.")
            for c in _quiet_sel.log_api_access.call_args_list
        ]
        assert "spec_slot_archive_failed" in ops

    @pytest.mark.asyncio
    async def test_a_failed_archive_keeps_a_slot_minted_under_the_key_after_the_pop(
        self, _quiet_sel
    ):
        slot = _Slot("spec-builder-demo")
        minted = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": slot})

        async def _mint_then_fail(_state, _slot, key):
            _state._slots.pop(key, None)
            _state._slots[key] = minted
            raise OSError("disk full")

        with _gateway_close(_mint_then_fail):
            assert await r._teardown_worker_slot(state, "demo", require_archive=True) is False
        assert state._slots["spec-builder-demo"] is minted

    @pytest.mark.asyncio
    async def test_a_failed_archive_leaves_the_slot_where_a_tag_delete_reaches_it(
        self, _quiet_sel
    ):
        # A tag delete strips the slots in ``_slots`` and in the close-in-flight
        # registry. The app neither pops nor puts back the slot: the gateway's close
        # registers its own close in flight and owns the put-back. So a close that
        # fails before it takes the slot leaves it registered, where the delete
        # reaches it, and the app writes nothing to the registry and registers no
        # close of its own.
        from kiro_crew.dashboard.snapshot_commit import slots_with_a_close_in_flight

        slot = _Slot("spec-builder-demo")
        slot.tags = ["doomed", "kept"]
        state = _State()
        state._slots = _WatchedSlots({"spec-builder-demo": slot})
        reached: list[str] = []
        in_flight_at_close: list[list] = []

        async def _delete_tag_then_fail(_state, _slot, _key):
            in_flight_at_close.append(slots_with_a_close_in_flight(state))
            for name, s in [*state._slots.items(), *slots_with_a_close_in_flight(state)]:
                if "doomed" in s.tags:
                    s.tags = [t for t in s.tags if t != "doomed"]
                    reached.append(name)
            raise OSError("disk full")

        with _gateway_close(_delete_tag_then_fail) as close:
            assert await r._teardown_worker_slot(state, "demo", require_archive=True) is False
        close.assert_awaited_once()
        assert reached == ["spec-builder-demo"], "the tag delete could not see the slot"
        assert state._slots["spec-builder-demo"] is slot
        assert slot.tags == ["kept"]
        assert state._slots.writes == [], "the app wrote to the slot registry"
        assert in_flight_at_close == [[]], "the app registered a close in flight"
        assert slots_with_a_close_in_flight(state) == []


class TestHaltActiveTurn:
    @pytest.mark.asyncio
    async def test_a_pinned_caller_that_captured_nothing_stops_nothing(self):
        assert await r._halt_active_turn(_State(), "demo", only_slot=None) is False

    @pytest.mark.asyncio
    async def test_no_slot_or_no_running_turn_means_nothing_to_stop(self):
        assert await r._halt_active_turn(_State(), "demo") is False
        state = _State(**{"spec-builder-demo": _Slot("spec-builder-demo", running=False)})
        assert await r._halt_active_turn(state, "demo") is False

    @pytest.mark.asyncio
    async def test_a_slot_replaced_since_capture_is_not_stopped(self):
        live = _Slot("spec-builder-demo", running=True)
        state = _State(**{"spec-builder-demo": live})
        assert await r._halt_active_turn(state, "demo", only_slot=_Slot("x")) is False
        # A capture under the same key that is not the live slot is refused too.
        captured = _Slot("spec-builder-demo", running=True)
        assert await r._halt_active_turn(state, "demo", only_slot=captured) is False
        state.sessions.stop_turn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unscoped_slot_sharing_our_key_is_not_cancelled(self):
        # A plain POST /api/chat conversation that merely shares the key must not
        # lose its turn to this app's Pause button.
        state = _State(**{"spec-builder-demo": _Slot("spec-builder-demo", app=None, running=True)})
        assert await r._halt_active_turn(state, "demo") is False

    @pytest.mark.asyncio
    async def test_the_turn_is_stopped_cooperatively_then_cancelled(self):
        slot = _Slot("spec-builder-demo", running=True)
        slot._queue = [{"id": "q1", "content": "next"}]
        task = _pending_turn()
        slot.task = task
        state = _State(**{"spec-builder-demo": slot})
        done_at_stop: list[bool] = []
        state.sessions.stop_turn.side_effect = lambda *_a, **_kw: done_at_stop.append(task.done())

        assert await r._halt_active_turn(state, "demo") is True
        state.sessions.stop_turn.assert_awaited_once()
        assert state.sessions.stop_turn.await_args.kwargs["force"] is False
        assert done_at_stop == [False]
        assert task.cancelled()
        assert slot._queue == []
        # Pause must LEAVE the slot so the user can resume.
        assert state._slots["spec-builder-demo"] is slot

    @pytest.mark.asyncio
    async def test_a_failing_cooperative_stop_still_cancels(self):
        slot = _Slot("spec-builder-demo", running=True)
        task = _pending_turn()
        slot.task = task
        state = _State(**{"spec-builder-demo": slot})
        state.sessions.stop_turn.side_effect = RuntimeError("no session")
        assert await r._halt_active_turn(state, "demo") is True
        assert task.cancelled()


class TestHaltExecution:
    @pytest.mark.asyncio
    async def test_it_sentinels_then_removes_the_loop_then_stops_the_turn(self, tmp_path):
        order: list[str] = []
        with (
            mock.patch.object(
                r,
                "_write_stop_sentinel_for_spec",
                lambda *a, **k: order.append("sentinel") or True,
            ),
            mock.patch.object(
                r,
                "_remove_nudge_loop",
                mock.AsyncMock(side_effect=lambda *a, **k: order.append("loop")),
            ),
            mock.patch.object(
                r,
                "_halt_active_turn",
                mock.AsyncMock(side_effect=lambda *a, **k: order.append("turn")),
            ),
        ):
            await r._halt_execution(_State(), "demo", tmp_path, reason="user stop")
        assert order == ["sentinel", "loop", "turn"]

    @pytest.mark.asyncio
    async def test_a_missing_sentinel_is_not_fatal_because_the_two_stops_are(
        self, tmp_path, monkeypatch
    ):
        slot = _Slot(r._slot_key("demo"), running=True)
        slot._queue.append("next task")
        # The seam's AutoNudge view lists the loop only while this app's live slot
        # holds its key, read off the gateway's dashboard state.
        state = use_dashboard_state(_State(**{slot.key: slot}))
        async with _real_nudge(tmp_path / "nudge", monkeypatch) as (svc, _loop):
            with mock.patch.object(r, "_write_stop_sentinel_for_spec", return_value=False):
                await r._halt_execution(state, "demo", tmp_path, reason="user stop")
            assert svc.get_by_slot(r._slot_key("demo")) is None
        assert slot._queue == []


# -- transcript relay ---------------------------------------------------------


class TestSerializeMessages:
    @pytest.mark.asyncio
    async def test_the_live_slot_wins_and_system_turns_are_hidden(self):
        slot = _Slot("spec-builder-demo")
        slot.messages = [
            {"role": "system", "content": "internal", "ts": "1"},
            {"role": "user", "content": "hello", "ts": "2"},
            {"role": "assistant", "content": "hi", "ts": "3"},
        ]
        state = _State(**{"spec-builder-demo": slot})
        assert await r._serialize_messages(state, "spec-builder-demo") == [
            {"role": "user", "content": "hello", "ts": "2"},
            {"role": "assistant", "content": "hi", "ts": "3"},
        ]

    @pytest.mark.asyncio
    async def test_a_tool_turn_is_compacted_to_its_first_line(self):
        slot = _Slot("spec-builder-demo")
        slot.messages = [{"role": "tool", "content": "fs_write tasks.md\nmore\nlines", "ts": "1"}]
        state = _State(**{"spec-builder-demo": slot})
        out = await r._serialize_messages(state, "spec-builder-demo")
        assert out == [{"role": "tool", "content": "fs_write tasks.md", "ts": "1"}]

    @pytest.mark.asyncio
    async def test_a_tool_line_credential_straddling_the_cut_is_not_leaked(self):
        """A credential straddling the 200-char cut must not leak.

        The old spelling ``_redact(first[:200])`` sliced first, so a key cut at
        the boundary lost its tail, stopped matching the credential regex, and
        the raw prefix escaped into the embedded-chat payload.
        The fabricated AKIA-shaped literal is inlined rather than bound to a
        ``secret``-named variable, which would trip CodeQL's name-based
        sensitive-source heuristic on this real call path.
        """
        # cut lands 8 chars into the fabricated token (a GitHub token: an AWS
        # key ID is an identifier the redactor keeps visible)
        first = "x" * 192 + github_classic(seed=72) + " trailing"
        slot = _Slot("spec-builder-demo")
        slot.messages = [{"role": "tool", "content": first + "\nmore", "ts": "1"}]
        state = _State(**{"spec-builder-demo": slot})
        out = await r._serialize_messages(state, "spec-builder-demo")
        assert github_classic(seed=72)[:8] not in out[0]["content"]
        assert len(out[0]["content"]) <= 200

    @pytest.mark.asyncio
    async def test_a_plain_tool_line_truncation_unchanged(self):
        """Ordinary path is result-preserving: no secret ⇒ the same 200-char slice."""
        slot = _Slot("spec-builder-demo")
        slot.messages = [{"role": "tool", "content": "t" * 250 + "\nmore", "ts": "1"}]
        state = _State(**{"spec-builder-demo": slot})
        out = await r._serialize_messages(state, "spec-builder-demo")
        assert out[0]["content"] == "t" * 200

    @pytest.mark.asyncio
    async def test_an_empty_tool_turn_does_not_raise_on_the_first_line(self):
        slot = _Slot("spec-builder-demo")
        slot.messages = [{"role": "tool", "content": "", "ts": "1"}]
        state = _State(**{"spec-builder-demo": slot})
        assert await r._serialize_messages(state, "spec-builder-demo") == [
            {"role": "tool", "content": "", "ts": "1"}
        ]

    @pytest.mark.asyncio
    async def test_content_is_redacted_before_it_leaves_the_backend(self):
        slot = _Slot("spec-builder-demo")
        slot.messages = [{"role": "assistant", "content": f"use {CRED_NAME}", "ts": "1"}]
        state = _State(**{"spec-builder-demo": slot})
        out = await r._serialize_messages(state, "spec-builder-demo")
        assert CRED_NAME not in out[0]["content"]

    @pytest.mark.asyncio
    async def test_a_cold_slot_falls_back_to_the_persisted_transcript_off_loop(self):
        state = _State()
        _saved_by_us(state, rows=[{"role": "user", "content": "old", "ts": "9"}])
        assert await r._serialize_messages(state, "spec-builder-demo") == [
            {"role": "user", "content": "old", "ts": "9"}
        ]

    @pytest.mark.asyncio
    async def test_object_shaped_messages_are_read_by_attribute(self):
        state = _State()
        _saved_by_us(state, rows=[SimpleNamespace(role="user", content="old", ts="9")])
        assert await r._serialize_messages(state, "spec-builder-demo") == [
            {"role": "user", "content": "old", "ts": "9"}
        ]

    @pytest.mark.asyncio
    async def test_a_saved_transcript_of_another_owner_is_not_served(self):
        # The seam serves a saved conversation only when its metadata records this
        # app as the owner: one a person or another app left under the key stays put.
        state = _State()
        log = _saved_by_us(state, rows=[{"role": "user", "content": "theirs", "ts": "9"}])
        log.get_metadata.return_value = {"app": "issue-radar"}
        assert await r._serialize_messages(state, "spec-builder-demo") == []
        log.read_messages.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_failing_history_read_yields_an_empty_transcript(self):
        state = _State()
        _saved_by_us(state).read_messages.side_effect = OSError("gone")
        assert await r._serialize_messages(state, "spec-builder-demo") == []

    @pytest.mark.asyncio
    async def test_no_conversation_log_yields_an_empty_transcript(self):
        assert await r._serialize_messages(_State(), "spec-builder-demo") == []


class TestDispatchTurn:
    @pytest.mark.asyncio
    async def test_an_idle_slot_starts_a_turn(self):
        slot = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": slot})
        with mock.patch("kiro_crew.dashboard.chat_runner._run_chat", mock.AsyncMock()):
            r._dispatch_turn(state, slot, "do the thing")
            assert slot.messages == [{"role": "user", "content": "do the thing", "ts": ""}]
            assert slot.task is not None
            assert slot.task in state._background_tasks
            assert state.pushes == 1
            # flake-ok: awaits the turn task _dispatch_turn started above on a mocked _run_chat
            await slot.task

    @pytest.mark.asyncio
    async def test_the_turn_starts_through_the_gateways_guarded_spawn(self):
        # The start /api/chat uses: the session's turn ceiling with the exact-owner
        # native cancel, the task held with the gateway's background work, and a
        # failure card the dashboard shows.
        slot = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": slot})
        seen: dict = {}

        def _capture(state_arg, slot_arg, coro):
            seen["state"] = state_arg
            seen["slot"] = slot_arg
            coro.close()
            finished = asyncio.get_running_loop().create_future()
            finished.set_result(None)
            return finished

        with (
            mock.patch("kiro_crew.dashboard.chat_runner._run_chat", mock.AsyncMock()),
            mock.patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", new=_capture),
        ):
            task = r._dispatch_turn(state, slot, "do the thing")
            # flake-ok: awaits the turn task _dispatch_turn started above; the spawn is a stub
            await slot.task
        assert seen == {"state": state, "slot": slot}
        assert task is slot.task

    @pytest.mark.asyncio
    async def test_a_restored_hold_is_delivered_above_the_user_row(self):
        # A note a restart left held on this idle slot lands before the turn's row.
        slot = _Slot("spec-builder-demo")
        slot._deferred_notes = [{"role": "system", "content": "held note"}]
        slot.turn_running = False  # type: ignore[attr-defined]

        def _flush() -> None:
            slot.messages.extend(slot._deferred_notes)
            slot._deferred_notes = []

        slot.flush_deferred_notes = _flush  # type: ignore[attr-defined]
        state = _State(**{"spec-builder-demo": slot})
        with mock.patch("kiro_crew.dashboard.chat_runner._run_chat", mock.AsyncMock()):
            r._dispatch_turn(state, slot, "do the thing")
            # flake-ok: awaits the turn task _dispatch_turn started above on a mocked _run_chat
            await slot.task
        assert [m["content"] for m in slot.messages] == ["held note", "do the thing"]

    @pytest.mark.asyncio
    async def test_a_gateway_without_restored_holds_still_dispatches(self, monkeypatch):
        slot = _Slot("spec-builder-demo")
        state = _State(**{"spec-builder-demo": slot})
        # The seam reads the gateway's hold flush when it starts a turn, and skips it
        # on a gateway that has none.
        monkeypatch.delattr("kiro_crew.dashboard.slot_buffers.flush_restored_hold")
        with mock.patch("kiro_crew.dashboard.chat_runner._run_chat", mock.AsyncMock()):
            r._dispatch_turn(state, slot, "do the thing")
            # flake-ok: awaits the turn task _dispatch_turn started above on a mocked _run_chat
            await slot.task
        assert [m["content"] for m in slot.messages] == ["do the thing"]

    def test_a_busy_slot_queues_the_turn_and_shows_it_redacted(self):
        slot = _Slot("spec-builder-demo", running=True)
        state = _State(**{"spec-builder-demo": slot})
        r._dispatch_turn(state, slot, f"use {CRED_NAME}")
        assert slot._queue == [f"use {CRED_NAME}"]
        # "queued" is NOT a role the slot suppresses the global SSE push for, so
        # this text reaches every connected dashboard client.
        assert slot.messages[0]["role"] == "queued"
        assert CRED_NAME not in slot.messages[0]["content"]
        assert state.pushes == 1

    def test_a_busy_slot_queues_the_message_meta_with_the_turn(self):
        # The drain stores the queued entry's meta on the user row: the paste chip.
        slot = _Slot("spec-builder-demo", running=True)
        slot.queue_append = mock.Mock()  # type: ignore[method-assign]
        state = _State(**{"spec-builder-demo": slot})
        pastes = [{"id": "p1", "seq": 1, "lines": 4, "content": "a\nb\nc\nd"}]
        r._dispatch_turn(state, slot, "look", message_meta={"pastes": pastes})
        assert slot.queue_append.call_args.kwargs["meta"]["pastes"] == pastes

    def test_a_slot_that_cannot_queue_or_echo_is_tolerated(self):
        slot = _Slot("spec-builder-demo", running=True)
        slot.queue_append = mock.Mock(side_effect=RuntimeError("full"))  # type: ignore
        slot.append = mock.Mock(side_effect=RuntimeError("closed"))  # type: ignore
        state = _State(**{"spec-builder-demo": slot})
        r._dispatch_turn(state, slot, "text")
        assert state.pushes == 1


# -- discovery + spec dir preparation ----------------------------------------


class TestDiscoverFolderSpecs:
    def test_a_spec_shaped_directory_under_a_known_root_is_adopted(self, tmp_path):
        found = _spec_tree(tmp_path, "from-cli", "requirements.md")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        assert r._discover_folder_specs(index) is True
        assert index["from-cli"]["spec_dir"] == str(found)
        assert index["from-cli"]["discovered"] is True
        assert r._owns_slot_key("from-cli", index["from-cli"]["slot_key"])

    def test_nothing_to_add_reports_false(self, tmp_path):
        (tmp_path / ".kiro" / "specs").mkdir(parents=True)
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        assert r._discover_folder_specs(index) is False

    def test_a_directory_without_kiro_markdown_is_not_a_spec(self, tmp_path):
        _spec_tree(tmp_path, "just-notes", "notes.txt")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        assert r._discover_folder_specs(index) is False

    def test_a_deleted_directory_is_not_adopted_back(self, tmp_path):
        found = _spec_tree(tmp_path, "deleted-one", "tasks.md")
        r._remember_deleted(str(found))
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        # Deleting is a decision; the tombstone is what remembers it.
        assert r._discover_folder_specs(index) is False
        assert "deleted-one" not in index

    def test_an_already_indexed_directory_is_not_re_added(self, tmp_path):
        found = _spec_tree(tmp_path, "known", "tasks.md")
        index = {"known": _entry(found, working_dir=str(tmp_path))}
        assert r._discover_folder_specs(index) is False

    def test_a_name_that_fails_the_admission_predicate_is_skipped(self, tmp_path):
        _spec_tree(tmp_path, CRED_NAME, "tasks.md")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        # Admitting on the grammar alone would re-add an entry the next load
        # drops, rediscovering it on every call.
        assert r._discover_folder_specs(index) is False

    def test_a_file_where_a_spec_directory_would_be_is_skipped(self, tmp_path):
        base = tmp_path / ".kiro" / "specs"
        base.mkdir(parents=True)
        (base / "a-file.md").write_text("x")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        assert r._discover_folder_specs(index) is False

    def test_an_unusable_indexed_root_is_not_enumerated(self, tmp_path):
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path / "gone"))}
        assert r._discover_folder_specs(index) is False

    def test_a_sensitive_indexed_root_is_not_enumerated(self, tmp_path):
        _spec_tree(tmp_path, "inside", "tasks.md")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        with mock.patch.object(r, "is_sensitive_path", return_value=True):
            assert r._discover_folder_specs(index) is False

    def test_a_root_with_no_specs_directory_is_skipped(self, tmp_path):
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        assert r._discover_folder_specs(index) is False

    def test_an_unreadable_specs_directory_is_skipped(self, tmp_path):
        _spec_tree(tmp_path, "one", "tasks.md")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        with mock.patch.object(Path, "iterdir", side_effect=OSError("denied")):
            assert r._discover_folder_specs(index) is False

    def test_a_failing_stat_falls_back_to_now(self, tmp_path, monkeypatch):
        _inline_sensitive_gate(monkeypatch)
        _spec_tree(tmp_path, "one", "tasks.md")
        index = {"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))}
        real_stat = Path.stat
        seen: list[str] = []

        def _boom(self, *a, **kw):
            # The product stats the candidate twice: once through is_dir(), then
            # again for created_at. Only the second one is the guarded call.
            if self.name == "one":
                seen.append(str(self))
                if len(seen) > 1:
                    raise OSError("stat failed")
            return real_stat(self, *a, **kw)

        with mock.patch.object(Path, "stat", _boom):
            assert r._discover_folder_specs(index) is True
        assert index["one"]["created_at"] > 0
        assert index["one"]["created_at"] == index["one"]["updated_at"]


class TestLoadIndexWithDiscovery:
    def test_it_returns_the_index_and_every_derived_phase_in_one_hop(self, tmp_path):
        found = _spec_tree(tmp_path, "found", "requirements.md", "design.md")
        _write_index({"seed": _entry(tmp_path / "seed", working_dir=str(tmp_path))})
        index, phases = r._load_index_with_discovery()
        assert set(index) == {"seed", "found"}
        assert phases["found"] == "design"
        assert phases["seed"] == "new"
        # Discovery persists, so the next read does not have to rescan.
        assert "found" in json.loads(r._index_path().read_text())
        assert found.is_dir()


class TestPrepareSpecDir:
    def test_it_creates_the_spec_directory(self, tmp_path):
        spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", False)
        assert refusal == ""
        assert spec_dir == (tmp_path / ".kiro" / "specs" / "demo").resolve()
        assert spec_dir.is_dir()

    def test_a_resolved_path_outside_the_declared_root_is_refused(self, tmp_path):
        outside = tmp_path.parent / "elsewhere"
        with mock.patch.object(r, "_resolve_spec_dir", return_value=outside / "demo"):
            _spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", False)
        assert refusal == "escape"

    def test_the_settings_base_path_becomes_the_declared_root(self, tmp_path):
        store = tmp_path / "store"
        store.mkdir()
        r._save_settings({"base_path": str(store)})
        spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", False)
        assert refusal == ""
        assert spec_dir == (store / "demo").resolve()

    def test_a_destination_that_resolves_somewhere_sensitive_is_refused(self, tmp_path):
        real_sensitive = r.is_sensitive_path
        target = str((tmp_path / ".kiro" / "specs" / "demo").resolve())

        def _sensitive(path: str, *a, **kw) -> bool:
            # Containment only says "under the declared root"; if that root grows a
            # link into a credential tree, BOTH paths resolve through it.
            return path == target or real_sensitive(path, *a, **kw)

        with mock.patch.object(r, "is_sensitive_path", _sensitive):
            _spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", False)
        assert refusal == "escape"

    def test_existing_kiro_documents_are_not_adopted_by_overwrite(self, tmp_path):
        _spec_tree(tmp_path, "demo", "requirements.md", "tasks.md")
        _spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", False)
        assert refusal == "existing:requirements.md, tasks.md"

    def test_opting_in_adopts_them(self, tmp_path):
        _spec_tree(tmp_path, "demo", "requirements.md")
        _spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", True)
        assert refusal == ""

    def test_a_failing_mkdir_is_reported_rather_than_raised(self, tmp_path):
        with mock.patch.object(Path, "mkdir", side_effect=OSError("read-only fs")):
            _spec_dir, refusal = r._prepare_spec_dir(str(tmp_path), tmp_path, "demo", False)
        assert refusal.startswith("mkdir:") and "read-only fs" in refusal
