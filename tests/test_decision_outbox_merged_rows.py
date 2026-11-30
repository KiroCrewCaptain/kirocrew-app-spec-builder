"""The outbox finds a relayed decision answer on a merged queue-drain row.

A decision answer that arrives while the spec's worker is busy is queued with
``meta.spec_decision_delivery_id``. The host's queue drain can fold two queued
answers into one user row; the scalar then keeps only the last id, and the row
lists every folded id under ``spec_decision_delivery_ids``. The outbox's
already-relayed scan reads both, so an earlier folded answer is not dispatched
again. The drain half of this contract is the host's own
(``test/test_queue_drain_preserve_decision_id.py`` in Kiro Crew).

The scan reads the slot's rows through the chat slot seam's ``transcript``: the
live slot's rows, else the saved transcript this app owns.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.orchestration.decision_outbox import _row_carries_delivery_id
from tests.routes_facade import routes

# _never_touch_the_real_state is an autouse fixture: pytest finds it by the name bound here.
from tests.routes_helpers import (  # noqa: F401
    _decision_spec,
    _never_touch_the_real_state,
    _redirect_state,
    _slot_stub,
)

_ID_A = "delivery-a"
_ID_B = "delivery-b"


def test_matcher_reads_both_scalar_and_list():
    # Scalar match (single-entry row, the common case).
    assert _row_carries_delivery_id({"meta": {"spec_decision_delivery_id": _ID_A}}, _ID_A)
    # List match: the earlier id on a merged row, which the scalar lost.
    assert _row_carries_delivery_id(
        {
            "meta": {
                "spec_decision_delivery_id": _ID_B,
                "spec_decision_delivery_ids": [_ID_A, _ID_B],
            }
        },
        _ID_A,
    )
    # No false positive.
    assert not _row_carries_delivery_id({"meta": {"spec_decision_delivery_id": _ID_B}}, _ID_A)
    assert not _row_carries_delivery_id({"meta": {"spec_decision_delivery_ids": "a"}}, "a")
    assert not _row_carries_delivery_id({"meta": {}}, _ID_A)
    assert not _row_carries_delivery_id({"meta": "x"}, _ID_A)
    assert not _row_carries_delivery_id({}, _ID_A)
    assert not _row_carries_delivery_id("row", _ID_A)


class _SavedTranscript:
    """A conversation log whose saved transcript, under any key, records this app."""

    def __init__(self, rows):
        self._rows = rows

    def get_metadata(self, _history_key):
        return {"app": routes.APP_NAME}

    def read_messages(self, _history_key):
        return list(self._rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["live", "saved"])
async def test_the_outbox_reads_a_folded_answer_from_the_slots_transcript(
    tmp_path, monkeypatch, where
):
    """A merged row in the slot's transcript, live or saved, proves the earlier folded
    answer was shown, so its delivery re-runs without a second user row."""
    _redirect_state(monkeypatch, tmp_path)
    spec_dir, slot_key = _decision_spec(tmp_path)
    decision, usable = routes._current_decision(Path(spec_dir), "transport")
    assert usable and decision is not None
    outcome, _held = await routes._claim_decision(
        "s",
        "transport",
        "HTTPS",
        expect_spec_dir=spec_dir,
        expect_slot_key=slot_key,
        fingerprint=routes._decision_fingerprint(decision),
        message="Decision - Inbound transport: HTTPS",
        delivery_id=_ID_A,
    )
    assert outcome == routes._CLAIM_RECORDED
    pending = (await routes._pending_decisions(spec_dir))[0]

    merged = {
        "role": "user",
        "content": "Decision - Inbound transport: HTTPS",
        "meta": {
            "spec_decision_delivery_id": _ID_B,
            "spec_decision_delivery_ids": [_ID_A, _ID_B],
        },
    }
    state, slot = _slot_stub()
    # The seam answers the rows of this app's own slot only: register it as the
    # gateway would.
    assert state.get_or_create_slot(slot_key, app=routes.APP_NAME) is slot
    if where == "live":
        slot.messages = [merged]
    else:
        # Nothing in memory: the seam falls back to the transcript saved under the key.
        slot.messages = []
        state.conversation_log = _SavedTranscript([merged])
    appended: list[bool] = []
    monkeypatch.setattr(
        routes, "_dispatch_turn", lambda *_a, **kw: appended.append(kw["append_user"])
    )

    assert await routes._deliver_pending_decision(state, slot, spec_dir, pending) is True
    assert appended == [False], "the folded answer was appended to the chat a second time"
