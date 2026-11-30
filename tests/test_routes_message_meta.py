"""A message from the spec's chat keeps its collapsed pastes and its ``sendId``.

The page hands the embed's ``meta`` to ``POST /specs/<name>/message``; the backend
forwards its ``pastes`` and ``sendId`` and nothing else, and the chat slot seam's
``send`` stores them on the user row (or the queue entry), after checking the
``sendId`` with the dashboard's own rule: one outside its alphabet or length, or one
the credential scan would rewrite, is dropped before anything stores it.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from backend.runtime import _dispatch_turn
from tests.routes_facade import routes
from tests.routes_helpers import (  # noqa: F401
    _BASE,
    _make_client,
    _never_touch_the_real_state,
    _NoopState,
    _seed_spec,
    _state_for,
)


class _RowSlot:
    """A live idle slot of this app that keeps the rows the seam appends."""

    def __init__(self, key: str) -> None:
        self.key = key
        self._app = routes.APP_NAME
        self.running = False
        self.turn_running = False
        self.task = None
        self.messages: list[dict] = []
        self._deferred_notes: list = []
        self.project = ""
        self.model = ""
        self._titled = True
        self.title = "Spec: live"

    def append(self, role, content, cls="", ts="", *, broadcast=True, meta=None):
        self.messages.append({"role": role, "content": content, "meta": meta})


def _quiet_turns(monkeypatch) -> list[str]:
    """The host's chat runner and turn start, kept out: the rows are what is pinned."""
    started: list[str] = []

    async def _run_chat(_state, _slot, message, **_kwargs):
        started.append(message)

    monkeypatch.setattr("kiro_crew.dashboard.chat_runner._run_chat", _run_chat)
    monkeypatch.setattr(
        "kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn",
        lambda _state, _slot, coro: asyncio.ensure_future(coro),
    )
    return started


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra_body", "expected"),
    [
        (
            {"meta": {"sendId": "spec-send_1", "pastes": [{"id": "p1"}], "ignored": "value"}},
            {"sendId": "spec-send_1", "pastes": [{"id": "p1"}]},
        ),
        ({"sendId": "top-level"}, None),
        ({"meta": "not-an-object"}, None),
        ({"meta": {"ignored": "value"}}, None),
        ({"meta": {"sendId": "bad/id"}}, None),
    ],
)
async def test_message_stores_supported_meta_on_the_user_row(
    tmp_path, monkeypatch, extra_body, expected
):
    client = _make_client(monkeypatch, tmp_path)
    spec_dir, _ = _seed_spec(tmp_path)
    key = routes._slot_key("live")
    slot = _RowSlot(key)
    client.app["state"] = _NoopState(slot)
    _quiet_turns(monkeypatch)
    body = {"text": "continue", "spec_dir": str(spec_dir), "slot_key": key}
    body.update(extra_body)

    await client.start_server()
    try:
        response = await client.post(f"{_BASE}/specs/live/message", json=body)
    finally:
        await client.close()

    assert response.status == 200, await response.text()
    assert slot.messages == [{"role": "user", "content": "continue", "meta": expected}]


@pytest.mark.asyncio
async def test_the_send_id_check_is_the_dashboards_own(tmp_path, monkeypatch):
    """The app hands the id to the seam as it arrived; the seam's check, the one every
    dashboard send applies, decides. A rule that refuses every id keeps none."""
    client = _make_client(monkeypatch, tmp_path)
    spec_dir, _ = _seed_spec(tmp_path)
    key = routes._slot_key("live")
    slot = _RowSlot(key)
    client.app["state"] = _NoopState(slot)
    _quiet_turns(monkeypatch)
    seen: list[object] = []

    def _refuse_every_id(value):
        seen.append(value)
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_delivery.normalize_send_id", _refuse_every_id
    )
    forwarded = []
    real_dispatch = routes._dispatch_turn

    def _spy(*args, **kwargs):
        forwarded.append(kwargs.get("message_meta"))
        return real_dispatch(*args, **kwargs)

    monkeypatch.setattr(routes, "_dispatch_turn", _spy)
    body = {
        "text": "continue",
        "spec_dir": str(spec_dir),
        "slot_key": key,
        "meta": {"sendId": "spec-send_1"},
    }

    await client.start_server()
    try:
        response = await client.post(f"{_BASE}/specs/live/message", json=body)
    finally:
        await client.close()

    assert response.status == 200
    assert forwarded == [{"sendId": "spec-send_1"}]
    assert seen == ["spec-send_1"]
    assert slot.messages == [{"role": "user", "content": "continue", "meta": None}]


@pytest.mark.asyncio
async def test_a_message_is_dispatched_with_its_meta(tmp_path, monkeypatch):
    """The handler's own forwarding, apart from what the seam then keeps."""
    client = _make_client(monkeypatch, tmp_path)
    spec_dir, _ = _seed_spec(tmp_path)
    state, _ = _state_for("live")
    forwarded = []
    monkeypatch.setattr(
        routes,
        "_dispatch_turn",
        lambda *_args, **kwargs: forwarded.append(kwargs.get("message_meta")),
    )
    client.app["state"] = state
    body = {
        "text": "continue",
        "spec_dir": str(spec_dir),
        "slot_key": routes._slot_key("live"),
        "meta": {"sendId": "spec-send_1", "pastes": [{"id": "p1"}], "ignored": "value"},
    }

    await client.start_server()
    try:
        response = await client.post(f"{_BASE}/specs/live/message", json=body)
    finally:
        await client.close()

    assert response.status == 200
    assert forwarded == [{"sendId": "spec-send_1", "pastes": [{"id": "p1"}]}]


def test_busy_dispatch_keeps_message_meta_with_containment_precedence(monkeypatch):
    queued = []
    slot = types.SimpleNamespace(
        key=routes._slot_key("busy"),
        _app=routes.APP_NAME,
        running=True,
        task=None,
        queue_append=lambda message, **kwargs: queued.append((message, kwargs["meta"])),
        append=lambda *_args, **_kwargs: None,
    )
    state = _NoopState(slot)
    monkeypatch.setattr(
        "kiro_crew.dashboard.session_control.containment_meta",
        lambda *_args: {"app": True, "shared": "containment"},
    )

    _dispatch_turn(
        state,
        slot,
        "continue",
        message_meta={"spec_decision_delivery_id": "delivery-1", "shared": "message"},
    )

    # The seam stamps the turn actor the drain reads after the caller's meta, so it
    # cannot be overridden.
    assert queued == [
        (
            "continue",
            {
                "spec_decision_delivery_id": "delivery-1",
                "app": True,
                "shared": "containment",
                "turnActor": "app",
            },
        )
    ]
