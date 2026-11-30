"""Route tests: a spec whose worktree was removed or whose branch changed.

The spec used to read as brand new (phase ``new``), its detail failed with a 409
that blamed another app, and the user could not reach Delete. The list and detail
now report ``stale`` (``worktree_missing`` / ``branch_changed``), the detail is
served for a missing worktree, and Delete still works.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.routes_facade import routes

# _never_touch_the_real_state is an autouse fixture: pytest finds it by the name bound here.
from tests.routes_helpers import (  # noqa: F401
    _BASE,
    _make_client,
    _never_touch_the_real_state,
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, env={**os.environ, **_GIT_ENV}
    )


class _Slot:
    _app = routes.APP_NAME
    running = False
    messages: list = []
    project = ""
    _titled = False
    task = None


class _State:
    def __init__(self):
        self._slots: dict = {}

    def get_slot(self, key):
        return self._slots.get(key)

    def get_or_create_slot(self, name, app="", **_kwargs):
        # As the gateway's registry does: the asking app is stamped on the new slot.
        slot = _Slot()
        slot.key = name
        slot._app = app
        self._slots[name] = slot
        return slot

    def push_slot_title(self, *_args):
        pass


def _worktree_spec(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A repo, a linked worktree on ``spec/demo`` holding a committed requirements.md,
    and the index entry for it. Returns ``(repo, worktree, spec_dir)``."""
    root = Path(os.path.realpath(tmp_path))
    repo = root / "repo"
    repo.mkdir()
    _git("init", "-b", "main", cwd=repo)
    (repo / "a").write_text("x")
    _git("add", "a", cwd=repo)
    _git("commit", "-m", "init", cwd=repo)
    wt = root / "wt"
    _git("worktree", "add", "-b", "spec/demo", str(wt), cwd=repo)
    spec_dir = wt / ".kiro" / "specs" / "demo"
    spec_dir.mkdir(parents=True)
    (spec_dir / "requirements.md").write_text("# req\n")
    _git("add", "-A", cwd=wt)
    _git("commit", "-m", "spec", cwd=wt)
    routes._save_index(
        {
            "demo": {
                "working_dir": str(wt),
                "spec_dir": str(spec_dir),
                "spec_type": "feature",
                "status": "planning",
                "slot_key": routes._new_slot_key("demo"),
                "worktree_branch": "spec/demo",
                "repo_root": str(repo),
                "created_at": 1.0,
                "updated_at": 1.0,
            }
        }
    )
    return repo, wt, spec_dir


def _break(mode: str, repo: Path, wt: Path) -> None:
    if mode == "worktree_removed":
        _git("worktree", "remove", "--force", str(wt), cwd=repo)
    elif mode == "branch_changed":
        _git("checkout", "-b", "other", "main", cwd=wt)


async def _fetch(client, monkeypatch):
    async def _closed(state, _slot, key):
        # The gateway's close, which the chat slot seam's archive runs: it drops the
        # slot from the registry and writes nothing here.
        state._slots.pop(key, None)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _closed)
    client.app["state"] = _State()
    await client.start_server()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "stale"),
    [
        ("intact", ""),
        ("worktree_removed", "worktree_missing"),
        ("branch_changed", "branch_changed"),
    ],
)
async def test_list_and_detail_report_why_a_spec_is_stale(tmp_path, monkeypatch, mode, stale):
    client = _make_client(monkeypatch, tmp_path)
    repo, wt, _spec_dir = _worktree_spec(tmp_path)
    _break(mode, repo, wt)
    await _fetch(client, monkeypatch)
    try:
        listed = await (await client.get(f"{_BASE}/specs")).json()
        detail = await client.get(f"{_BASE}/specs/demo")
        body = await detail.json()
    finally:
        await client.close()
    assert listed["specs"][0]["stale"] == stale
    assert detail.status == 200, "detail must be served, not a 409 blaming another app"
    assert body["stale"] == stale
    # An intact or branch-changed spec opens its worker slot, so its chat mounts.
    assert body["chat_slot_owned"] is (stale != "worktree_missing")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["worktree_removed", "branch_changed"])
async def test_a_stale_spec_can_still_be_deleted(tmp_path, monkeypatch, mode):
    client = _make_client(monkeypatch, tmp_path)
    repo, wt, _spec_dir = _worktree_spec(tmp_path)
    _break(mode, repo, wt)
    await _fetch(client, monkeypatch)
    try:
        deleted = await client.delete(f"{_BASE}/specs/demo")
        listed = await (await client.get(f"{_BASE}/specs")).json()
    finally:
        await client.close()
    assert deleted.status == 200
    assert listed["specs"] == []


def test_a_detached_head_is_not_reported_as_a_branch_change(tmp_path):
    _repo, wt, _spec_dir = _worktree_spec(tmp_path)
    _git("checkout", "--detach", cwd=wt)
    meta = routes._load_index()["demo"]
    assert routes._stale_reason(meta) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["another-app", ""])
async def test_a_missing_worktree_still_refuses_a_foreign_slot(tmp_path, monkeypatch, owner):
    """A foreign slot under the spec's key (another app's, or an unscoped main-chat
    tab) is never read, repointed or taken over for a missing worktree.

    The chat slot seam answers only this app's own slots, so with the worktree gone,
    where no slot is opened, a foreign slot reads exactly as no slot: the detail is
    served without anything of it (no running flag, no transcript counters), and it
    says the key names no slot of this app's, so the page mounts no chat on it.
    """

    async def _nothing_restored(*_a, **_k):
        # The gateway's transcript restore: the seam asks it for a key that holds a
        # slot which is not this app's, and this state is a fake it cannot read.
        return None

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence.rehydrate_slot_from_history_async",
        _nothing_restored,
    )
    client = _make_client(monkeypatch, tmp_path)
    repo, wt, _spec_dir = _worktree_spec(tmp_path)
    _break("worktree_removed", repo, wt)
    await _fetch(client, monkeypatch)
    foreign = _Slot()
    foreign._app = owner
    foreign.key = routes._slot_key("demo")
    foreign.project = "/elsewhere"
    # Mid-turn, with a transcript: anything read from it would show in the detail.
    foreign.running = True
    foreign.messages = [{"role": "user", "content": "their private request", "ts": ""}]
    client.app["state"]._slots[foreign.key] = foreign
    try:
        resp = await client.get(f"{_BASE}/specs/demo")
        body = await resp.json()
    finally:
        await client.close()
    # By design: the seam cannot tell a foreign slot from none here, so the detail of
    # the missing worktree is served (it was a 409 slot_owned_by_another_app).
    assert resp.status == 200
    assert body["stale"] == "worktree_missing"
    assert body["chat_slot_owned"] is False, "the page would mount its chat on a foreign key"
    assert body["running"] is False, "the foreign slot's running turn was reported"
    assert body["context"]["turns"] == 0, "the foreign slot's transcript was read"
    assert "their private request" not in json.dumps(body)
    assert client.app["state"]._slots[foreign.key] is foreign, "the foreign slot was replaced"
    assert foreign.project == "/elsewhere", "the foreign slot was repointed"
    assert foreign._app == owner, "the foreign slot was taken over"


@pytest.mark.asyncio
async def test_a_missing_worktree_reads_our_slot_without_scoping_or_creating_one(
    tmp_path, monkeypatch
):
    client = _make_client(monkeypatch, tmp_path)
    repo, wt, _spec_dir = _worktree_spec(tmp_path)
    _break("worktree_removed", repo, wt)
    await _fetch(client, monkeypatch)
    state = client.app["state"]
    try:
        none_yet = await client.get(f"{_BASE}/specs/demo")
        assert none_yet.status == 200
        assert state._slots == {}, "a stale spec must not materialize a worker slot"
        assert (await none_yet.json())["chat_slot_owned"] is False, "no slot of ours to chat in"

        ours = _Slot()
        ours.key = routes._slot_key("demo")
        ours.project = "/kept"
        state._slots[ours.key] = ours
        owned = await client.get(f"{_BASE}/specs/demo")
        body = await owned.json()
    finally:
        await client.close()
    assert owned.status == 200
    assert body["slot_key"] == ours.key
    assert body["chat_slot_owned"] is True
    assert ours.project == "/kept", "the slot was rescoped onto a directory that no longer exists"
