"""A build whose durable loop outlives a gateway restart is not settled while its slot is cold.

After a restart every chat slot is cold, and the chat slot seam lists only the loops on
live slots, so a build's still-armed AutoNudge loop is invisible until the slot is
restored. The detail read restores the slot first; the list, the archive and the
single-task run read the status with the cold slot and settled the build to ``planning``.
"""

from __future__ import annotations

import types
from unittest import mock

import pytest

from tests.routes_facade import routes
from tests.routes_helpers import (  # noqa: F401
    _BASE,
    _IdleSlot,
    _make_client,
    _never_touch_the_real_state,
    _NoopState,
    _seed_spec,
)

_REHYDRATE = "kiro_crew.dashboard.chat_persistence.rehydrate_slot_from_history_async"


def _loop(key: str, *, active: bool = True):
    return types.SimpleNamespace(
        id="l1", slot_key=key, active=active, message="x", stop_sentinel_path=""
    )


def _arm_service(monkeypatch, loop) -> None:
    class _Svc:
        def get_by_slot(self, k):
            return loop if k == loop.slot_key else None

        def list_all(self):
            return [loop]

    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: _Svc())


def _cold_state(key: str):
    """A restarted gateway: no live slot, and a saved transcript this app owns.

    The gateway's restore puts the saved conversation's slot back into the registry.
    """
    state = _NoopState()
    state.conversation_log = types.SimpleNamespace(
        get_metadata=mock.Mock(return_value={"app": routes.APP_NAME}),
        read_messages=mock.Mock(return_value=[]),
    )

    async def _restore(_state, slot_key, **_kwargs):
        slot = _IdleSlot(slot_key)
        slot.key = slot_key
        _state._slots[slot_key] = slot
        return slot

    return state, mock.patch(_REHYDRATE, _restore)


async def _statuses(client) -> list[str]:
    response = await client.get(f"{_BASE}/specs")
    payload = await response.json()
    assert response.status == 200, payload
    return [s["status"] for s in payload["specs"]]


@pytest.mark.asyncio
async def test_list_keeps_a_build_whose_loop_is_armed_but_slot_is_cold(tmp_path, monkeypatch):
    client = _make_client(monkeypatch, tmp_path)
    _seed_spec(tmp_path, extra={"status": "executing"})
    key = routes._slot_key("live")
    _arm_service(monkeypatch, _loop(key))
    state, restore = _cold_state(key)
    client.app["state"] = state
    await client.start_server()
    try:
        with restore:
            assert await _statuses(client) == ["executing"]
    finally:
        await client.close()
    assert routes._load_index()["live"]["status"] == "executing"


@pytest.mark.asyncio
async def test_list_settles_a_build_whose_loop_ended_while_the_slot_is_cold(tmp_path, monkeypatch):
    """The reported cap case still settles once the restored slot shows no live loop."""
    client = _make_client(monkeypatch, tmp_path)
    _seed_spec(tmp_path, extra={"status": "executing"})
    key = routes._slot_key("live")
    _arm_service(monkeypatch, _loop(key, active=False))
    state, restore = _cold_state(key)
    client.app["state"] = state
    await client.start_server()
    try:
        with restore:
            assert await _statuses(client) == ["planning"]
    finally:
        await client.close()
    assert routes._load_index()["live"]["status"] == "planning"


@pytest.mark.asyncio
async def test_list_restores_no_slot_from_a_transcript_another_app_owns(tmp_path, monkeypatch):
    """The cold-slot read is ownership-only: a foreign transcript is never brought back."""
    client = _make_client(monkeypatch, tmp_path)
    _seed_spec(tmp_path, extra={"status": "executing"})
    key = routes._slot_key("live")
    _arm_service(monkeypatch, _loop(key))
    state, restore = _cold_state(key)
    state.conversation_log.get_metadata.return_value = {"app": routes.APP_NAME + "-other"}
    client.app["state"] = state
    await client.start_server()
    try:
        with restore:
            await _statuses(client)
    finally:
        await client.close()
    assert key not in state._slots


@pytest.mark.asyncio
async def test_list_keeps_a_build_whose_slot_is_live(tmp_path, monkeypatch):
    """The guarded sibling: with the slot live the loop is visible and the build stays."""
    client = _make_client(monkeypatch, tmp_path)
    _seed_spec(tmp_path, extra={"status": "executing"})
    key = routes._slot_key("live")
    _arm_service(monkeypatch, _loop(key))
    idle = _IdleSlot(key)
    idle.key = key
    client.app["state"] = _NoopState(idle)
    await client.start_server()
    try:
        assert await _statuses(client) == ["executing"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_archive_refuses_a_build_whose_slot_is_cold(tmp_path, monkeypatch):
    client = _make_client(monkeypatch, tmp_path)
    spec_dir, _ = _seed_spec(tmp_path, extra={"status": "executing"})
    key = routes._slot_key("live")
    _arm_service(monkeypatch, _loop(key))
    state, restore = _cold_state(key)
    client.app["state"] = state
    await client.start_server()
    try:
        with restore:
            response = await client.post(
                f"{_BASE}/specs/live/archive",
                json={"archived": True, "spec_dir": str(spec_dir), "slot_key": key},
            )
            payload = await response.json()
    finally:
        await client.close()
    assert response.status == 409, payload
    assert payload["code"] == "spec_executing"
    assert routes._load_index()["live"].get("archived") is not True


@pytest.mark.asyncio
async def test_single_task_run_refuses_a_build_whose_slot_is_cold(tmp_path, monkeypatch):
    client = _make_client(monkeypatch, tmp_path)
    spec_dir, _ = _seed_spec(
        tmp_path, extra={"status": "executing"}, files={"tasks.md": "- [ ] first task\n"}
    )
    key = routes._slot_key("live")
    task = routes._parse_tasks("- [ ] first task\n")[0]
    dispatched: list[str] = []
    monkeypatch.setattr(routes, "_dispatch_turn", lambda _st, _slot, msg: dispatched.append(msg))
    _arm_service(monkeypatch, _loop(key))
    state, restore = _cold_state(key)
    client.app["state"] = state
    await client.start_server()
    try:
        with restore:
            response = await client.post(
                f"{_BASE}/specs/live/task",
                json={
                    "index": task["index"],
                    "hash": task["hash"],
                    "spec_dir": str(spec_dir),
                    "slot_key": key,
                },
            )
            payload = await response.json()
    finally:
        await client.close()
    assert response.status == 409, payload
    assert payload["code"] == "already_executing"
    assert dispatched == [], "a second agent turn was started beside the build's loop"
    assert routes._load_index()["live"]["status"] == "executing"
