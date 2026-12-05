"""Route tests: tasks.md checkboxes the Kiro IDE writes while it runs a task.

The IDE marks a task it is running ``[-]`` and a queued one ``[~]``, and leaves the
mark in place when a session is closed. Those lines are open tasks: the Tasks tab
lists them, the progress counts them, a single task can be run from them, and a
plan whose only open task carries one can still be built.
"""

from __future__ import annotations

import pytest

from tests.routes_facade import routes

# _never_touch_the_real_state is an autouse fixture: pytest finds it by the name bound here.
from tests.routes_helpers import (  # noqa: F401
    _BASE,
    _make_client,
    _never_touch_the_real_state,
    _seed_spec,
    _spec_identity,
    _state_for,
)

#: (box body, task text) in file order: done, in progress, queued, open.
_IDE_TASKS = [
    ("x", "scaffold the module"),
    ("-", "wire the route"),
    ("~", "write the tests"),
    (" ", "document it"),
]
_IDE_PLAN = "".join(f"- [{mark}] {text}\n" for mark, text in _IDE_TASKS)


@pytest.mark.asyncio
async def test_detail_lists_and_counts_tasks_the_ide_marked_in_progress_or_queued(
    tmp_path, monkeypatch
):
    client = _make_client(monkeypatch, tmp_path)
    _seed_spec(tmp_path, files={"tasks.md": _IDE_PLAN})
    state, _slots = _state_for("live")
    client.app["state"] = state
    await client.start_server()
    try:
        detail = await (await client.get(f"{_BASE}/specs/live")).json()
    finally:
        await client.close()

    assert [t["text"] for t in detail["tasks"]] == [text for _mark, text in _IDE_TASKS]
    assert [t["done"] for t in detail["tasks"]] == [mark == "x" for mark, _text in _IDE_TASKS]
    assert detail["task_progress"] == {
        "done": sum(mark == "x" for mark, _text in _IDE_TASKS),
        "total": len(_IDE_TASKS),
    }


@pytest.mark.asyncio
async def test_a_queued_task_runs_as_the_checklist_item_the_ide_shows(tmp_path, monkeypatch):
    """The run endpoint addresses tasks by the same parse, so the occurrence it names
    to the agent must count the IDE-marked lines above the chosen one."""
    client = _make_client(monkeypatch, tmp_path)
    _seed_spec(tmp_path, files={"tasks.md": _IDE_PLAN})
    state, _slots = _state_for("live")
    sent: list[str] = []
    monkeypatch.setattr(routes, "_dispatch_turn", lambda st, slot, msg: sent.append(msg))
    position = next(i for i, (mark, _text) in enumerate(_IDE_TASKS) if mark == "~")

    client.app["state"] = state
    await client.start_server()
    try:
        detail = await (await client.get(f"{_BASE}/specs/live")).json()
        target = detail["tasks"][position]
        resp = await client.post(
            f"{_BASE}/specs/live/task",
            json={**_spec_identity(), "index": target["index"], "hash": target["hash"]},
        )
        body = await resp.json()
    finally:
        await client.close()

    assert resp.status == 200, body
    assert target["text"] == _IDE_TASKS[position][1]
    assert len(sent) == 1
    assert _IDE_TASKS[position][1] in sent[0]
    assert f"checklist item {position + 1}," in sent[0]


@pytest.mark.parametrize("marker", ["-", "~"])
@pytest.mark.asyncio
async def test_a_plan_whose_only_open_task_is_ide_marked_can_still_be_built(
    tmp_path, monkeypatch, marker
):
    _make_client(monkeypatch, tmp_path)
    spec_dir, _wd = _seed_spec(
        tmp_path, files={"tasks.md": f"- [x] scaffold the module\n- [{marker}] wire the route\n"}
    )
    identity = _spec_identity()

    ready, _sentinel = routes._prepare_handoff(spec_dir, "live", identity["slot_key"])

    assert ready is True
