"""Spec worker session binding: slot scoping, turn relay, stop, transcript.

The single place a spec's chat slot is materialized and scoped to this app and
its validated project, the relay that starts or queues a turn in it with its
structural provenance, the stops that end a turn or archive the slot, and the
redacted transcript served to the embedded chat. Every one of them goes through
``ctx.chat_slots`` (``_host.require_chat_slots``), the gateway's public door to
this app's own chat slots: it checks that a slot is this app's before it acts on
it, and runs the gateway's own turn, stop and close paths.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

from . import _host
from .parsers import _SLOT_KEY_RE, _redact, _redact_and_truncate, _usable_name
from .repository import _audit, _load_settings, _safe_dir, _slot_key

logger = logging.getLogger("kirocrew.app.spec-builder")


def _slots() -> Any:
    """The bound context's ``ctx.chat_slots``; ``HostCapabilityMissing`` without one."""
    return _host.require_chat_slots()


def _live_slot(state: Any, slot_key: str) -> Any | None:
    """This app's live slot under *slot_key*, or ``None``.

    ``None`` also for a slot under the key that is not this app's: the seam answers
    only this app's own, so a foreign slot is never read, driven or stopped here. A
    key the seam refuses as not one of this app's is ``None`` too.
    """
    if state is None:
        return None
    try:
        return _slots().get(state, slot_key)
    except ValueError:
        return None


async def _restore_worker_transcript(state: Any, name: str, *, adopt_closed: bool) -> None:
    """Bring this spec's persisted conversation back into a cold worker slot.

    Slots are in-memory: a gateway restart or idle cleanup drops the worker's chat
    while its transcript remains on disk. Read endpoints must rehydrate before
    materializing an empty slot because core's resume returns early once a slot
    exists.

    ``adopt_closed`` is the CALLER's decision, not a constant. For a spec already
    in the index it is True: the worker is not a tab the user closed, its lifecycle
    belongs to the spec, and idle-slot cleanup marks it closed on idleness alone.
    For a spec being CREATED it must be False -- a delete leaves the archived
    transcript on disk under a key derived from the name, so creating a new spec
    with an already-used name would hand the fresh agent the deleted spec's
    conversation.

    Best-effort by design. A missing, malformed or foreign transcript must leave
    the app working: the caller falls through to opening a fresh slot. The seam
    restores only a transcript this app owns; a foreign one stays under the key,
    where ``open`` then refuses it.
    """
    try:
        restored = await _slots().restore(state, _slot_key(name), adopt_closed=adopt_closed)
    except Exception:
        logger.warning("spec %s: restoring the worker transcript failed", name, exc_info=True)
        return
    if restored is not None:
        _audit("spec_transcript_restored", name)


def _slot_identity_moved(name: str, slot_key: str) -> bool:
    """True when ``name`` does not resolve to the key this request captured.

    ``_slot_key`` reads the module-global ``_SLOT_KEYS``, which a delete +
    same-name recreate rewrites to a fresh per-creation key. Any resolution taken
    AFTER an await can therefore name a different spec than the one the request
    began with, so the captured key is the identity and this is the check that it
    still holds. A moved mapping means our spec was replaced while we waited: the
    request must touch nothing rather than adopt the replacement's slot and stamp
    its own project onto it.
    """
    if _slot_key(name) == slot_key:
        return False
    _audit("spec_slot_replaced_midflight", name, outcome="denied")
    logger.warning(
        "spec %s was replaced while its slot was being acquired — refusing the stale request",
        name,
    )
    return True


async def _ensure_worker_slot(
    state: Any, name: str, meta: dict, *, adopt_closed: bool = True, scope: bool = True
) -> Any:
    """Materialize this spec's worker slot, SCOPED, and return it.

    ``scope=False`` is the ownership-only read used when the spec's working directory
    is gone: it never opens a slot and never stamps a project, model or title. It
    returns this app's existing slot (restored from its transcript when it is cold),
    or ``None``.

    The single place a spec slot comes into existence. A spec discovered on disk
    (created by the Kiro CLI/IDE) has no slot until something makes one, and if the
    embedded chat's ``POST /api/chat`` got there first the slot came up unscoped (no
    app, so it surfaced in the main sidebar, and no project, so approved tools ran
    from the gateway's own working directory instead of the user's project).
    Opening it HERE, from the indexed metadata, means the first thing that touches a
    spec's slot always scopes it.

    Refuses a slot that is not this app's. The seam's ``open`` refuses a slot under
    the key that someone else holds (another app, or an unscoped chat a person
    opened under that name) and a saved transcript another owner records, and
    leaves it untouched: opening it would rewrite its ownership and pull its
    transcript into this app.
    """
    if state is None:
        return None
    # The NAME is untrusted here for the same reason the indexed working_dir is:
    # handlers reach this with a key read back from index.json, which is app state
    # on disk that the agent this app runs can be talked into rewriting. From here
    # the name becomes a slot key and then a history key. Re-assert the same
    # grammar and redaction-stability predicate creation and discovery enforce.
    if not _usable_name(name):
        _audit("spec_slot_name_denied", _redact_and_truncate(name, 64), outcome="denied")
        logger.warning("refusing a spec slot for a name that fails the grammar")
        return None
    slots = _slots()
    # Resolve once before any await so a same-name recreation cannot swap the
    # identity mid-flight.
    slot_key = _slot_key(name)
    existing = _live_slot(state, slot_key)
    if existing is None:
        # Pull the transcript back before anything opens an empty slot under this
        # key. The seam restores only a transcript this app owns.
        await _restore_worker_transcript(state, name, adopt_closed=adopt_closed)
        if _slot_identity_moved(name, slot_key):
            return None
        existing = _live_slot(state, slot_key)
    if not scope:
        return existing
    # The indexed working_dir is NOT trusted input. It is app state on disk, and
    # the agent this app runs can be talked into rewriting files -- so a rewritten
    # index entry would become the worker's cwd, and relative reads from a
    # credential directory would sidestep every per-path check this app makes.
    # Re-validate through the same chokepoint every caller-supplied directory
    # passes, off the event loop, and REFUSE the slot if it does not hold: a spec
    # whose working dir is unusable must not run at all.
    #
    # ABSENT counts as unusable, which is why this is not gated on `wd` being
    # truthy. `create` rejects an empty or relative working_dir with a 400 and
    # discovery always stamps the root it scanned, so no legitimate entry reaches
    # here without one -- but deleting the key is exactly the edit the agent can
    # make, and skipping the check for it left the slot with no project at all.
    # An unscoped slot is worse than a mis-scoped one: the chat runner starts the
    # worker's CLI in the slot's project, so with none it would inherit the
    # GATEWAY's working directory and run every approved relative tool from there.
    wd = str(meta.get("working_dir", ""))
    safe_wd = await asyncio.to_thread(_safe_dir, wd) if wd else None
    if safe_wd is None:
        _audit("spec_working_dir_denied", f"{name}: {_redact(wd)}", outcome="denied")
        logger.warning("spec %s has no usable indexed working_dir — refusing", name)
        return None
    # The app-wide default model, for a slot this call opens anew: a per-slot model
    # set through the chat API stays authoritative, and an existing slot restored
    # across a gateway restart keeps running exactly as it was -- the help copy
    # promises a changed default applies to spec sessions started AFTER the change.
    # The seam stamps project and model on a NEW slot only. '' = inherit: the
    # session layer's resolution chain applies unchanged, and a concrete pick that
    # stops being served keeps its pin and runs the turn on the backend default
    # with a notice.
    default_model = ""
    if existing is None:
        default_model = str((await asyncio.to_thread(_load_settings)).get("model", "") or "")
    # Second window: _safe_dir ran off-loop, so re-assert the identity before the
    # slot is opened with this spec's project.
    if _slot_identity_moved(name, slot_key):
        return None
    try:
        # The seam judges the project with the new-chat route's own check (a
        # directory, not sensitive, not overlapping the data home), stamps it and
        # the model on a NEW slot, and reads a restored sidebar row's rows in, off
        # the event loop, before anything sends to it.
        slot, _created = await slots.open(
            state, slot_key, project=str(safe_wd), model=default_model
        )
    except PermissionError:
        # Someone else's slot or saved conversation under our key.
        _audit("spec_slot_foreign_denied", f"{name}: held by another owner", outcome="denied")
        logger.warning("spec slot %s is held by another owner — refusing to take it over", name)
        return None
    except ValueError as exc:
        # The new-chat route's check refused the project. The seam audits that
        # refusal itself (its ``code`` names it), so no second row is written.
        if getattr(exc, "code", None) is None:
            _audit("spec_slot_open_refused", name, outcome="denied")
        logger.warning("spec %s: the worker slot was refused: %s", name, exc)
        return None
    # Opening awaits (the saved-transcript and project checks run off the loop).
    if _slot_identity_moved(name, slot_key):
        return None
    # A title the user set is kept.
    _title_slot(state, slot, f"Spec: {name}", only_untitled=True)
    return slot


def _title_slot(state: Any, slot: Any, title: str, *, only_untitled: bool = False) -> None:
    """Title this app's *slot* in the sidebar through the seam (``set_title``). Best-effort.

    The seam stores the title redacted, marks the slot for its periodic save and
    pushes it to every connected dashboard; it withholds a title it cannot redact.
    """
    try:
        _slots().set_title(state, slot, title, only_untitled=only_untitled)
    except Exception:
        logger.debug("title set failed", exc_info=True)


#: Distinguishes "caller did not capture an identity" (legacy, unpinned) from
#: "caller captured NOTHING, so there is nothing of ours to act on". Passing
#: ``None`` for a pin must not silently degrade to unpinned.
_UNPINNED: Any = object()


async def _teardown_worker_slot(
    state: Any, name: str, *, only_slot: Any = _UNPINNED, require_archive: bool = False
) -> bool:
    """Remove this spec's worker slot, cancelling any in-flight turn.

    Through the seam's ``archive``, which is the gateway's own close: queued work
    is dropped first (the chat runner's end-of-turn block would otherwise start the
    next prompt, so the agent would keep writing into a spec directory this request
    is about to archive), a running turn is cancelled and waited for before the
    close, and the close retires the slot's AutoNudge loop, saves the transcript as
    closed and tears the session down. The gateway owns the races on the way: a
    failed save puts the slot back only onto a free key, a tag or folder deleted
    while the slot is out of the registry is stripped from it too, and a turn that
    outlives its cancel keeps the slot registered and open, untouched by the close.

    Only ever touches a slot this app owns: the seam answers only those, so a
    foreign or unscoped slot is left alone rather than deleted by name collision.

    ``only_slot`` pins it to the exact slot OBJECT the caller captured. The
    registry is keyed by name, so an abort path that tears down "by name" would
    destroy the slot of a same-name spec created while the request was in flight.

    Returns False ONLY when ``require_archive`` was asked for and the archive did
    not commit. Every refusal path returns True: there is no transcript of OURS at
    risk (no slot, a replacement, or a foreign owner), so a caller must not treat it
    as data loss and abort.
    """
    if state is None:
        return True
    if only_slot is None:
        return True  # pinned, but nothing was captured -> nothing of ours to tear down
    # The captured slot's own key wins when the caller pinned one: recomputing from
    # the name would look up a DIFFERENT slot once keys are per-creation.
    slot_key = getattr(only_slot, "key", None) or _slot_key(name)
    if not isinstance(slot_key, str) or not _SLOT_KEY_RE.match(slot_key):
        slot_key = _slot_key(name)
    slots = _slots()
    slot = _live_slot(state, slot_key)
    if slot is None:
        return True
    if only_slot is not _UNPINNED and slot is not only_slot:
        logger.warning("refusing to tear down slot %s: replaced since capture", slot_key)
        return True
    if not await slots.archive(state, slot):
        # The close did not commit, or the cancelled turn outlived its wait: the
        # slot stays with the gateway, where its flush retries the save, so a caller
        # that does not require the archive loses no conversation. One that does
        # (delete) keeps the spec so the user can retry.
        _audit("spec_slot_archive_failed", name, outcome="denied")
        return not require_archive
    _audit("spec_slot_teardown", name)
    return True


async def _halt_active_turn(state: Any, name: str, *, only_slot: Any = _UNPINNED) -> bool:
    """Stop the spec slot's in-flight turn, keeping the slot and its transcript.

    Unlike ``_teardown_worker_slot`` (used by DELETE) this does not remove the
    slot -- Pause must leave the conversation intact so the user can resume.
    Returns True when a running turn was stopped.

    Through the seam's ``stop_turn``: queued work is dropped before both stops (the
    cooperative stop also ends the turn, so clearing after it would race the chat
    runner's end-of-turn block into starting the next queued prompt), the
    cooperative stop is skipped while a compaction holds the session (it would be
    declined), and the worker task is cancelled either way.
    """
    if only_slot is None:
        return False  # pinned, but nothing was captured
    slot_key = getattr(only_slot, "key", None) or _slot_key(name)
    # Ownership is EXACT: the seam answers only this app's own slot. Tolerating an
    # unscoped owner here meant a plain `POST /api/chat` on slot
    # `spec-builder-<name>` -- somebody else's conversation that merely shares the
    # key -- could be cancelled mid-turn by this app's Stop button.
    slot = _live_slot(state, slot_key)
    if slot is None or not getattr(slot, "running", False):
        return False
    if only_slot is not _UNPINNED and slot is not only_slot:
        logger.warning("refusing to stop slot %s: replaced since capture", slot_key)
        return False
    await _slots().stop_turn(state, slot)
    return True


# ── slot turn relay (embedded chat) ──────────────────────────────────────────


def _dispatch_turn(
    state: Any,
    slot: Any,
    message: str,
    *,
    message_meta: dict[str, Any] | None = None,
    append_user: bool = True,
    directive_user_origin: bool = False,
    message_is_typed: bool = True,
    on_consumed: Callable[[bool], None] | None = None,
    on_irreversibly_consumed: Callable[[], Awaitable[None] | None] | None = None,
    reservation: asyncio.Task[Any] | None = None,
) -> asyncio.Task[Any] | None:
    """Relay a turn into the spec's agent slot with its structural provenance.

    The seam starts the gateway's bounded turn, or queues behind the running one
    with the containment stamp and a redacted ``queued`` row (the queued text is
    pushed to every connected dashboard). A ``sendId`` in *message_meta* is checked
    by the dashboard's own rule there and dropped when it fails it. *reservation*
    is what :func:`_reserve_slot_turn` returned: while the slot still holds it, the
    seam releases it and starts this turn in the same synchronous step.
    """
    return _slots().send(
        state,
        slot,
        message,
        meta=message_meta,
        append_user=append_user,
        user_origin=directive_user_origin,
        typed=message_is_typed,
        on_consumed=on_consumed,
        on_irreversibly_consumed=on_irreversibly_consumed,
        reservation=reservation,
    )


def _reserve_slot_turn(state: Any, slot: Any) -> asyncio.Task[Any] | None:
    """Make every ordinary turn starter observe this slot as busy across awaits.

    The request task is a temporary turn owner. A dashboard chat request that passed
    its first idle check before this reservation may still overwrite ``slot.task``;
    callers therefore pass the returned identity through to the final dispatch gate.
    The seam's done callback only clears its own reservation, cannot erase such a
    turn, and hands a queue that built up behind a refused reservation to the
    gateway's queue drain.
    """
    return _slots().reserve(state, slot)


def _track_task(state: Any, task: asyncio.Task[Any]) -> None:
    """Hold *task* with the gateway's background work until it finishes (``track``)."""
    _slots().track(state, task)


async def _transcript_rows(state: Any, slot_key: str) -> list[Any]:
    """The raw rows of this app's slot *slot_key*, live or saved; ``[]`` when unreadable.

    Raw, as the slot holds them: redact before serving them anywhere.
    """
    slots = _slots()
    try:
        return list(await slots.transcript(state, slot_key))
    except Exception:
        logger.debug("read_messages failed for %s", slot_key, exc_info=True)
        return []


async def _serialize_messages(state: Any, slot_key: str) -> list[dict]:
    """Return the spec slot's transcript for the embedded chat view. The seam prefers
    the live in-memory slot (includes in-progress turns) and falls back to the
    persisted session log, read off the event loop. Content is redacted before
    leaving the backend.
    """
    msgs = await _transcript_rows(state, slot_key)
    out: list[dict] = []
    for m in msgs:
        if isinstance(m, dict):
            role, content, ts = m.get("role", ""), m.get("content", ""), m.get("ts", "")
        else:
            role = getattr(m, "role", "")
            content = getattr(m, "content", "")
            ts = getattr(m, "ts", "")
        if role == "system":
            continue
        if role == "tool":
            # Mirror the main chat: surface tool activity as a compact line
            # (first line, bounded) so the embedded chat shows the agent working.
            first = (content or "").strip().splitlines()[0] if content else ""
            out.append({"role": "tool", "content": _redact_and_truncate(first, 200), "ts": ts})
            continue
        out.append({"role": role, "content": _redact(content or ""), "ts": ts})
    return out
