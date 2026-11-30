"""A spec's worker runs on ``ctx.chat_slots``, the gateway's public chat slot seam.

The seam (App Kit level 7, with the level-21 ``open(..., project=, model=)``,
``sendId`` check and still-running ``archive``) is Kiro Crew's one public door to a
spec worker's chat slot: open and restore it, title it, start or queue its turns,
reserve, stop and archive it, read its transcript, track a follow-up task, and arm,
find and remove its AutoNudge loop. These tests bind a recording stand-in for the
seam and check that every one of those operations goes through it with the
arguments the app means, and that the app's own identity checks still run first.
The rest of the suite runs on the real ``ChatSlotSDK``.
"""

from __future__ import annotations

import asyncio
import contextlib
import types
from typing import Any

import pytest

from backend import _host, runtime
from backend.orchestration import execution_state
from tests.routes_facade import routes
from tests.routes_helpers import _BASE, _make_client
from tests.synthetic_credentials_helpers import github_classic

APP = routes.APP_NAME


class _Nudges:
    def __init__(self) -> None:
        self.loops: dict[str, types.SimpleNamespace] = {}
        self.removed: list[tuple[str, str]] = []

    def get_by_slot(self, key: str) -> types.SimpleNamespace | None:
        return self.loops.get(key)

    def list_all(self) -> list[types.SimpleNamespace]:
        return list(self.loops.values())

    async def remove(self, loop_id: str, *, stop_reason: str = "") -> bool:
        self.removed.append((loop_id, stop_reason))
        self.loops = {k: v for k, v in self.loops.items() if v.id != loop_id}
        return True


class _ProjectRefused(ValueError):
    """Shaped like the seam's ``ChatSlotProjectRefused``: a ``ValueError`` with a ``code``."""

    def __init__(self, code: str) -> None:
        super().__init__(f"project refused: {code}")
        self.code = code


class _Seam:
    """Records every call; answers the way Kiro Crew's ``ChatSlotSDK`` does."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.nudge_view: _Nudges | None = _Nudges()
        self.maintenance_view = _Nudges()
        self.restored: Any = None
        self.archived = True
        self.rows: list[dict[str, Any]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def named(self, name: str) -> list[tuple[tuple, dict]]:
        return [(a, k) for n, a, k in self.calls if n == name]

    def get(self, state, key):
        self._record("get", state, key)
        slot = state.slots.get(key)
        return slot if getattr(slot, "_app", None) == APP else None

    def send(self, state, slot, message, **kwargs):
        self._record("send", state, slot, message, **kwargs)
        return None

    def reserve(self, state, slot):
        self._record("reserve", state, slot)
        return "reservation"

    def track(self, state, task):
        self._record("track", state, task)

    def set_title(self, state, slot, title, *, only_untitled=False):
        self._record("set_title", state, slot, title, only_untitled=only_untitled)
        if only_untitled and slot._titled:
            return False
        slot.title, slot._titled = title, True
        return True

    async def stop_turn(self, state, slot):
        self._record("stop_turn", state, slot)
        return True

    async def archive(self, state, slot):
        self._record("archive", state, slot)
        return self.archived

    async def transcript(self, state, key):
        self._record("transcript", state, key)
        return list(self.rows)

    async def restore(self, state, key, *, adopt_closed):
        self._record("restore", state, key, adopt_closed=adopt_closed)
        return self.restored

    async def open(self, state, key, *, project=None, model=None):
        self._record("open", state, key, project=project, model=model)
        if (existing := state.slots.get(key)) is not None:
            if getattr(existing, "_app", None) != APP:
                raise PermissionError("that chat slot is not one of this app's own")
            return existing, False
        # A NEW slot is stamped with the project and model, as the seam stamps one.
        slot = types.SimpleNamespace(
            key=key, _app=APP, project=project or "", model=model or "", _titled=False, title=""
        )
        slot.running = False
        state.slots[key] = slot
        return slot, True

    def nudges(self, state=None):
        self._record("nudges")
        return self.nudge_view

    @contextlib.asynccontextmanager
    async def nudge_maintenance(self, state=None):
        self._record("nudge_maintenance", state)
        yield self.maintenance_view

    async def arm_nudge(self, state, slot, **kwargs):
        self._record("arm_nudge", state, slot, **kwargs)
        assert self.nudge_view is not None
        self.nudge_view.loops[slot.key] = types.SimpleNamespace(
            id="loop-1", slot_key=slot.key, active=True
        )
        return self.nudge_view.loops[slot.key], None, 200


@pytest.fixture
def seam(bound_ctx):
    real = bound_ctx.chat_slots
    stand_in = _Seam()
    bound_ctx.chat_slots = stand_in
    yield stand_in
    bound_ctx.chat_slots = real


def _refuse_named(monkeypatch, *names: str) -> None:
    """Make the gateway functions behind the seam raise: only the seam may reach them."""

    def _never(*_a, **_k):
        raise AssertionError("reached a gateway function the seam stands in front of")

    for module, name in (
        ("kiro_crew.dashboard.chat_runner", "_run_chat"),
        ("kiro_crew.dashboard.chat_persistence", "save_slot_off_loop"),
        ("kiro_crew.dashboard.chat_persistence", "rehydrate_slot_from_history_async"),
        ("kiro_crew.dashboard.chat_handlers", "close_slot"),
    ):
        if name in names:
            monkeypatch.setattr(f"{module}.{name}", _never)


class _State:
    def __init__(self, *slots: Any) -> None:
        self.slots = {slot.key: slot for slot in slots}

    def get_slot(self, key: str) -> Any:  # pragma: no cover - the app never reads it
        raise AssertionError("the app read the dashboard state's slot registry itself")

    def get_or_create_slot(self, *_a, **_k):  # pragma: no cover - must not be reached
        raise AssertionError("created a slot without the seam")


def _own_slot(name: str = "seamed", *, running: bool = False) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        key=routes._slot_key(name),
        _app=APP,
        running=running,
        task=None,
        messages=[],
        project="",
        model="",
        _titled=False,
        title="",
    )


def test_the_seam_is_read_off_the_bound_context(bound_ctx):
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

    real = bound_ctx.chat_slots
    assert isinstance(real, ChatSlotSDK) and real.app_name == APP
    assert _host.chat_slots() is real
    try:
        bound_ctx.chat_slots = types.SimpleNamespace(send=None)
        assert _host.chat_slots() is None, "a seam without a callable send is not one"
        with pytest.raises(_host.HostCapabilityMissing):
            _host.require_chat_slots()
        bound_ctx.chat_slots = None
        assert _host.chat_slots() is None
    finally:
        bound_ctx.chat_slots = real


def test_the_capability_report_needs_nothing_else_with_the_seam(seam, bound_ctx):
    assert _host.capability_issues(bound_ctx) == []


def test_a_turn_goes_through_the_seam_with_its_provenance(seam, monkeypatch):
    _refuse_named(monkeypatch, "_run_chat")
    slot = _own_slot()
    state = _State(slot)
    consumed = []
    assert (
        runtime._dispatch_turn(
            state,
            slot,
            "build it",
            message_meta={"files": "a"},
            append_user=False,
            directive_user_origin=True,
            message_is_typed=False,
            on_consumed=consumed.append,
        )
        is None
    )
    ((args, kwargs),) = seam.named("send")
    assert args == (state, slot, "build it")
    assert kwargs == {
        "meta": {"files": "a"},
        "append_user": False,
        "user_origin": True,
        "typed": False,
        "on_consumed": consumed.append,
        "on_irreversibly_consumed": None,
        "reservation": None,
    }


def test_a_reservation_hands_off_through_the_seams_send(seam):
    """The reserved turn starts in the seam's ``send``, which releases the
    reservation and publishes the turn in one step; the app writes no ``slot.task``."""
    slot = _own_slot()
    state = _State(slot)
    reservation = runtime._reserve_slot_turn(state, slot)
    assert reservation == "reservation"
    assert seam.named("reserve") == [((state, slot), {})]
    runtime._dispatch_turn(state, slot, "answer", reservation=reservation)
    ((_args, kwargs),) = seam.named("send")
    assert kwargs["reservation"] == "reservation"
    assert slot.task is None


def test_a_follow_up_task_is_tracked_by_the_seam(seam):
    state = _State()
    task = object()
    runtime._track_task(state, task)
    assert seam.named("track") == [((state, task), {})]


@pytest.mark.asyncio
async def test_pause_checks_ownership_then_stops_through_the_seam(seam):
    slot = _own_slot(running=True)
    state = _State(slot)
    assert await runtime._halt_active_turn(state, "seamed", only_slot=slot) is True
    assert seam.named("stop_turn") == [((state, slot), {})]
    foreign = types.SimpleNamespace(key=slot.key, _app="other-app", running=True)
    assert await runtime._halt_active_turn(_State(foreign), "seamed") is False
    assert len(seam.named("stop_turn")) == 1, "a foreign slot reached the seam"


@pytest.mark.asyncio
async def test_delete_archives_through_the_seam_and_reports_a_failed_archive(seam, monkeypatch):
    _refuse_named(monkeypatch, "save_slot_off_loop", "close_slot")
    slot = _own_slot()
    state = _State(slot)
    assert await runtime._teardown_worker_slot(state, "seamed", only_slot=slot, require_archive=True)
    assert seam.named("archive") == [((state, slot), {})]
    seam.archived = False
    assert (
        await runtime._teardown_worker_slot(state, "seamed", only_slot=slot, require_archive=True)
        is False
    )
    # A failed archive leaves the slot with the gateway, so a best-effort caller goes on.
    assert await runtime._teardown_worker_slot(state, "seamed", only_slot=slot) is True
    replaced = _own_slot()
    assert await runtime._teardown_worker_slot(state, "seamed", only_slot=replaced) is True
    assert len(seam.named("archive")) == 3, "a replaced slot reached the seam"


@pytest.mark.asyncio
async def test_the_transcript_is_read_through_the_seam_and_redacted(seam):
    secret = github_classic(seed=91)
    seam.rows = [
        {"role": "system", "content": "hidden"},
        {"role": "user", "content": f"token {secret}", "ts": "1"},
    ]
    state = _State()
    out = await runtime._serialize_messages(state, routes._slot_key("seamed"))
    assert seam.named("transcript") == [((state, routes._slot_key("seamed")), {})]
    assert [row["role"] for row in out] == ["user"]
    assert secret not in out[0]["content"]


@pytest.mark.asyncio
async def test_a_cold_worker_is_restored_then_opened_with_its_project_and_model(
    seam, monkeypatch, tmp_path
):
    _refuse_named(monkeypatch, "rehydrate_slot_from_history_async")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(runtime, "_safe_dir", lambda wd: project)
    monkeypatch.setattr(runtime, "_load_settings", lambda: {"model": "picked-model"})
    state = _State()
    slot = await runtime._ensure_worker_slot(state, "seamed", {"working_dir": str(project)})
    key = routes._slot_key("seamed")
    assert slot is not None and slot.key == key
    # The seam stamps the validated project and the app-wide default model on the
    # NEW slot; the app writes neither itself.
    assert (slot.project, slot.model) == (str(project), "picked-model")
    assert seam.named("restore") == [((state, key), {"adopt_closed": True})]
    assert seam.named("open") == [((state, key), {"project": str(project), "model": "picked-model"})]
    assert seam.named("set_title") == [((state, slot, "Spec: seamed"), {"only_untitled": True})]


@pytest.mark.asyncio
async def test_a_live_worker_is_opened_through_the_seam_and_keeps_its_own_model(
    seam, monkeypatch, tmp_path
):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(runtime, "_safe_dir", lambda wd: project)

    def _no_settings_read():  # pragma: no cover - must not be reached
        raise AssertionError("the default model was read for a slot that already exists")

    monkeypatch.setattr(runtime, "_load_settings", _no_settings_read)
    live = _own_slot()
    live.project, live.model, live._titled, live.title = "", "", True, "Spec: seamed"
    state = _State(live)
    slot = await runtime._ensure_worker_slot(state, "seamed", {"working_dir": str(project)})
    assert slot is live
    # Opened so its rows are read in; an existing slot keeps its own project and model.
    assert seam.named("open") == [((state, live.key), {"project": str(project), "model": ""})]
    assert seam.named("restore") == []
    # A title the user set is kept.
    assert live.title == "Spec: seamed"


@pytest.mark.asyncio
async def test_a_slot_opened_elsewhere_under_the_key_is_refused(seam, monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(runtime, "_safe_dir", lambda wd: project)
    rows: list[tuple] = []
    monkeypatch.setattr(runtime, "_audit", lambda *a, **k: rows.append((a, k)))

    async def _refused(state, key, **_kw):
        raise PermissionError("someone else's slot")

    monkeypatch.setattr(seam, "open", _refused)
    assert (
        await runtime._ensure_worker_slot(_State(), "seamed", {"working_dir": str(project)}) is None
    )
    assert rows[-1] == (
        ("spec_slot_foreign_denied", "seamed: held by another owner"),
        {"outcome": "denied"},
    )


@pytest.mark.asyncio
async def test_a_project_the_seam_refuses_opens_nothing_and_writes_no_second_row(
    seam, monkeypatch, tmp_path
):
    """The seam audits a refused project itself (the new-chat route's own check)."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(runtime, "_safe_dir", lambda wd: project)
    rows: list[tuple] = []
    monkeypatch.setattr(runtime, "_audit", lambda *a, **k: rows.append((a, k)))

    async def _refused(state, key, **_kw):
        raise _ProjectRefused("sensitive_path")

    monkeypatch.setattr(seam, "open", _refused)
    assert (
        await runtime._ensure_worker_slot(_State(), "seamed", {"working_dir": str(project)}) is None
    )
    assert rows == []


@pytest.mark.asyncio
async def test_a_missing_worktree_opens_no_slot(seam):
    state = _State()
    assert (
        await runtime._ensure_worker_slot(state, "seamed", {"working_dir": ""}, scope=False)
        is None
    )
    assert seam.named("open") == []


@pytest.mark.asyncio
async def test_the_nudge_loop_is_found_and_removed_through_the_seam(seam):
    key = routes._slot_key("seamed")
    seam.nudge_view.loops[key] = types.SimpleNamespace(id="loop-1", slot_key=key, active=True)
    assert execution_state._exec_loop_id_for_slot(key) == "loop-1"
    assert execution_state._exec_loop_active_for_slot(key) is True
    await execution_state._remove_nudge_loop_for_slot(key, only_loop_id="loop-1", stop_reason="x")
    assert seam.nudge_view.removed == [("loop-1", "x")]
    seam.nudge_view = None
    assert execution_state._exec_loop_id_for_slot(key) is None


@pytest.mark.asyncio
async def test_orphan_cleanup_runs_inside_the_seams_maintenance_view(seam, monkeypatch):
    seen: list[Any] = []

    async def _with_service(state, service, **_kwargs):
        seen.append(service)
        return set()

    monkeypatch.setattr(execution_state, "_remove_orphaned_executions_with_service", _with_service)
    state = _State()
    assert await execution_state._remove_orphaned_executions(state) == set()
    assert seen == [seam.maintenance_view]
    assert seam.named("nudge_maintenance") == [((state,), {})]


@pytest.mark.asyncio
async def test_a_handoff_arms_its_loop_through_the_seam(seam, monkeypatch, tmp_path):
    async def _never(**_kw):  # pragma: no cover - must not be reached
        raise AssertionError("armed past the seam")

    monkeypatch.setattr("kiro_crew.autonudge_authz.authorize_and_add_nudge", _never)
    client = _make_client(monkeypatch, tmp_path)
    spec_dir = tmp_path / "wd" / ".kiro" / "specs" / "armed"
    spec_dir.mkdir(parents=True)
    (spec_dir / "tasks.md").write_text("- [ ] task")
    routes._save_index(
        {
            "armed": {
                "spec_dir": str(spec_dir),
                "working_dir": str(tmp_path / "wd"),
                "slot_key": routes._slot_key("armed"),
            }
        }
    )
    slot = types.SimpleNamespace(
        key=routes._slot_key("armed"),
        _app=APP,
        project="",
        model="",
        _titled=True,
        title="",
        running=False,
        task=None,
        messages=[],
    )
    client.app["state"] = _State(slot)
    await client.start_server()
    try:
        resp = await client.post(f"{_BASE}/specs/armed/handoff")
        status = resp.status
    finally:
        await client.close()
    assert status == 200, status
    ((args, kwargs),) = seam.named("arm_nudge")
    assert args[1] is slot
    assert "source" not in kwargs, "the seam names the source itself"
    assert kwargs["idle_secs"] == 120 and kwargs["max_cycles"] == execution_state._EXEC_MAX_CYCLES
    assert kwargs["stop_sentinel_path"].endswith("STOP")
    assert [a[2] for a, _ in seam.named("send")], "the build turn was not sent"


def test_the_seam_path_runs_on_the_event_loop_it_was_given():
    """``_dispatch_turn`` is synchronous, so callers keep their order."""
    assert not asyncio.iscoroutinefunction(runtime._dispatch_turn)
    assert not asyncio.iscoroutinefunction(runtime._reserve_slot_turn)
