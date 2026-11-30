"""Every place Spec Builder reaches into the Kiro Crew gateway, in one module.

An installed app's Python runs inside the gateway process. Spec Builder reaches the
gateway through two public surfaces and nothing else:

1. **The App Kit context** handed to ``register_routes`` (``ctx``): the data
   directory (``ctx.data_dir``), outbound redaction (``ctx.scrub``), the audit log
   (``ctx.audit``, with its fail-closed ``record_or_raise``), the owner gate
   (``ctx.require_owner``), the health report (``ctx.health``), the seam level
   (``ctx.sdk_level``) and the app's own chat slots (``ctx.chat_slots``, a
   ``ChatSlotSDK``): a spec's worker is a dashboard chat slot this app opens,
   restores, sends to, reserves, stops, archives and reads through it, and the
   execution phase's AutoNudge loop is armed, found and removed through its
   AutoNudge view.

2. **The backend SDK** (``kiro_crew.apps.backend_sdk``), imported here and nowhere
   else, at App Kit level :data:`REQUIRED_SDK_LEVEL`: the sensitive-path gate, the
   no-follow read, the descriptor's real path, the atomic write, the no-reparse open
   and no-replace rename, the exfiltration-URL check, the fence scanner, the
   platform flag and the sandboxed ``git`` run. Each name is the gateway's own
   control, by reference, so a check the gateway tightens reaches this app with the
   wheel.

``request.app["state"]`` is the one runtime object read off a request, and it is
handed, unread, to the ``ChatSlotSDK`` methods as their ``state`` argument.

**Fail closed.** The package is feature-detected: an import failure, a level below
:data:`REQUIRED_SDK_LEVEL` or a missing name is recorded in :data:`HOST_GAPS`, and
each name gets a stand-in that refuses. :func:`capability_issues` names everything
this gateway lacks, ``register_routes`` reports it through ``ctx.health``, and every
route that needs a missing piece refuses with 503 ``host_unsupported``
(:func:`unsupported`), writing one denial row, rather than running on a weaker path.

``tests/test_no_host_imports.py`` pins that no other backend module names
``kiro_crew``, and that this one names no module but the backend SDK.
"""

from __future__ import annotations

import importlib
import logging
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Awaitable, Callable

logger = logging.getLogger("kirocrew.app.spec-builder")

APP_NAME = "spec-builder"

#: The gateway's public backend SDK, the only gateway module this app names.
BACKEND_SDK = "kiro_crew.apps.backend_sdk"

#: The App Kit seam level this app is written against: level 21 adds the backend
#: SDK's ``open_file_no_reparse``, ``rename_noreplace``,
#: ``RENAME_NOREPLACE_AVAILABLE`` and ``iter_fence_spans``, and ``ChatSlotSDK``'s
#: ``open(..., project=, model=)``, its ``sendId`` check and an ``archive`` that keeps
#: a slot whose turn outlives the cancel registered.
REQUIRED_SDK_LEVEL = 21

#: Every backend SDK name this app uses. Pinned by ``tests/test_no_host_imports.py``.
HOST_NAMES: tuple[str, ...] = (
    "IS_MACOS",
    "RENAME_NOREPLACE_AVAILABLE",
    "atomic_write",
    "contains_exfiltration_url",
    "fd_real_path",
    "is_sensitive_path",
    "iter_fence_spans",
    "open_file_no_reparse",
    "read_bytes_nofollow",
    "rename_noreplace",
    "run_sandboxed_async",
)

#: ``"module.name"`` for every host name that could not be imported, and the backend
#: SDK's level when it is below :data:`REQUIRED_SDK_LEVEL`.
HOST_GAPS: list[str] = []


class HostCapabilityMissing(RuntimeError):
    """The gateway does not provide something this operation requires."""


# ── the backend SDK ─────────────────────────────────────────────────────────


def _load_sdk() -> ModuleType | None:
    """The backend SDK package at :data:`REQUIRED_SDK_LEVEL`, or ``None``; gaps recorded."""
    try:
        mod = importlib.import_module(BACKEND_SDK)
    except Exception:  # noqa: BLE001 - any import failure means "not provided"
        HOST_GAPS.append(BACKEND_SDK)
        return None
    level = getattr(mod, "SDK_LEVEL", None)
    if not isinstance(level, int) or isinstance(level, bool) or level < REQUIRED_SDK_LEVEL:
        # A name an older host spells the same way may not be the control this
        # backend was written against, so the whole package counts as absent.
        HOST_GAPS.append(f"{BACKEND_SDK} at App Kit level {REQUIRED_SDK_LEVEL} (it has {level!r})")
        return None
    for name in HOST_NAMES:
        try:
            present = hasattr(mod, name)
        except Exception:  # noqa: BLE001 - a name whose binding fails is not provided
            present = False
        if not present:
            HOST_GAPS.append(f"{BACKEND_SDK}.{name}")
    return mod


_SDK = _load_sdk()


def _sdk_name(name: str, stand_in: Any) -> Any:
    """The backend SDK's *name*, or *stand_in* when this gateway does not provide it."""
    if _SDK is None or f"{BACKEND_SDK}.{name}" in HOST_GAPS:
        return stand_in
    return getattr(_SDK, name)


def missing() -> list[str]:
    """The backend SDK names this process could not import, sorted."""
    return sorted(HOST_GAPS)


def _refuse(name: str) -> Callable[..., Any]:
    def _refused(*_args: Any, **_kwargs: Any) -> Any:
        raise HostCapabilityMissing(f"this Kiro Crew does not provide {BACKEND_SDK}.{name}")

    _refused.__name__ = f"_no_{name}"
    return _refused


async def _no_run_sandboxed_async(*_args: Any, **_kwargs: Any) -> Any:
    raise HostCapabilityMissing(f"this Kiro Crew does not provide {BACKEND_SDK}.run_sandboxed_async")


def _always_sensitive(_path: str) -> bool:
    """Stand-in: every path is sensitive when the gateway cannot say."""
    return True


def _no_real_path(_fd: int) -> None:
    """Stand-in: no descriptor's real path is known, so every pinned check refuses."""
    return None


def _no_read(*_args: Any, **_kwargs: Any) -> None:
    """Stand-in: nothing is read without the gateway's no-follow reader."""
    return None


def _no_open_no_reparse(*_args: Any, **_kwargs: Any) -> int:
    raise OSError("opening a file without following a link is not available on this gateway")


def _no_rename_noreplace(*_args: Any, **_kwargs: Any) -> None:
    raise NotImplementedError("rename without replace is not available on this gateway")


#: The Darwin case-fold of the turn-lock keys. Without the SDK the flag is read from
#: the interpreter; folding a key only serializes more.
IS_MACOS: bool = bool(_sdk_name("IS_MACOS", sys.platform == "darwin"))
#: Whether the atomic no-replace rename exists here; ``False`` refuses a duplicate.
RENAME_NOREPLACE_AVAILABLE: bool = bool(_sdk_name("RENAME_NOREPLACE_AVAILABLE", False))
atomic_write: Callable[..., Any] = _sdk_name("atomic_write", _refuse("atomic_write"))
#: ``True`` refuses: every path is sensitive without the gateway's gate.
is_sensitive_path: Callable[[str], bool] = _sdk_name("is_sensitive_path", _always_sensitive)
#: ``None`` refuses: no document is served without the gateway's no-follow reader.
read_bytes_nofollow: Callable[..., bytes | None] = _sdk_name("read_bytes_nofollow", _no_read)
#: ``None`` refuses: every descriptor-pinned check fails without it.
fd_real_path: Callable[[int], str | None] = _sdk_name("fd_real_path", _no_real_path)
open_file_no_reparse: Callable[..., int] = _sdk_name("open_file_no_reparse", _no_open_no_reparse)
rename_noreplace: Callable[..., None] = _sdk_name("rename_noreplace", _no_rename_noreplace)
#: ``None`` without it: a long ``tasks.md`` then reads as code, so no task is offered.
iter_fence_spans: Callable[[str], Any] | None = _sdk_name("iter_fence_spans", None)
#: Every ``git`` child, sandboxed at the standard tier and killed on a cancel.
run_sandboxed_async: Callable[..., Awaitable[Any]] = _sdk_name(
    "run_sandboxed_async", _no_run_sandboxed_async
)
contains_exfiltration_url: Callable[[str], bool] = _sdk_name(
    "contains_exfiltration_url", _refuse("contains_exfiltration_url")
)


# ── route records ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Route:
    """One ``hooks.routes`` record, accepted structurally by the gateway.

    A ``RouteRegistry`` takes any record with a str ``method``, a str ``path``
    (relative to ``/api/apps/spec-builder``) and a callable
    ``handler(request, ctx)``.
    """

    method: str
    path: str
    handler: Callable[[Any, Any], Awaitable[Any]]


def sdk_level(ctx: Any) -> int:
    """The seam level the gateway reports; 0 for a gateway that predates the field."""
    level = getattr(ctx, "sdk_level", 0)
    return level if isinstance(level, int) and not isinstance(level, bool) else 0


# ── the bound app context ───────────────────────────────────────────────────

_ctx: Any | None = None
_ctx_lock = threading.Lock()


def bind(ctx: Any) -> None:
    """Remember the context the gateway handed to ``register_routes``.

    Redaction, auditing, the chat slots and the data home are reached from code no
    request passes through (index helpers, the AutoNudge lookups), so the context is
    held here. A later context replaces an earlier one: an update or a re-enable hands
    a fresh one.
    """
    global _ctx
    with _ctx_lock:
        _ctx = ctx


def unbind(ctx: Any | None = None) -> None:
    """Forget the bound context (only *ctx*, when given)."""
    global _ctx
    with _ctx_lock:
        if ctx is None or _ctx is ctx:
            _ctx = None


def bound() -> Any | None:
    with _ctx_lock:
        return _ctx


def config_dir() -> Path:
    """The Kiro Crew data home, read off the bound context's data directory.

    The built-in kept its state under ``<data home>/workspace/spec-builder``; that
    location is kept, so an existing user's specs and settings are found where they
    are. The decision record is in the data directory's ``trust/``
    (``decisions._decisions_path``). The gateway hands an app
    ``ctx.data_dir = <data home>/apps/<app>/data``; a context whose data directory
    does not have that shape is refused, never resolved to some other directory.
    """
    ctx = bound()
    data_dir = getattr(ctx, "data_dir", None)
    if data_dir is None:
        raise HostCapabilityMissing("no app context is bound")
    path = Path(data_dir)
    if path.name != "data" or path.parent.name != APP_NAME or path.parent.parent.name != "apps":
        raise HostCapabilityMissing(f"unexpected app data directory layout: {path}")
    return path.parent.parent.parent


# ── context seams ───────────────────────────────────────────────────────────


def scrub_text(text: str) -> str | None:
    """*text* through the host's outbound redaction, or ``None`` when it cannot be.

    ``ctx.scrub.outbound`` runs the gateway's credential pass and its active policy.
    No context, no scrubber, a scrubber that raises or that returns no text:
    ``None``, and the caller withholds the text.
    """
    scrubber = getattr(bound(), "scrub", None)
    outbound = getattr(scrubber, "outbound", None)
    if not callable(outbound):
        return None
    try:
        result = outbound(text)
    except Exception:  # noqa: BLE001 - a failed scrub withholds, never passes through
        logger.warning("spec-builder: outbound redaction failed; withholding text")
        return None
    out = getattr(result, "text", None)
    return out if isinstance(out, str) else None


def exfil_flagged(text: str) -> bool:
    """Whether the gateway's exfil scan flags a URL in *text*; ``True`` when it cannot tell.

    A gateway that masks only credential values leaves a data-carrying URL as
    written, so a refusal that compares the scrubbed text with its input would pass
    one; the backend SDK's ``contains_exfiltration_url`` decides it too. Fails closed:
    a scan that raises (the edition's exempt hosts could not be read, or the SDK is
    missing) flags the text.
    """
    try:
        return bool(contains_exfiltration_url(text))
    except Exception:  # noqa: BLE001 - fail closed: refuse, never pass unscanned
        logger.warning("spec-builder: the exfil scan failed; refused")
        return True


def audit(operation: str, outcome: str, resources: str = "", *, error: str = "") -> None:
    """One audit row through ``ctx.audit.record`` (best-effort, as the built-in's was)."""
    sink = getattr(bound(), "audit", None)
    record = getattr(sink, "record", None)
    if not callable(record):
        logger.debug("spec-builder: no audit sink for %s", operation)
        return
    try:
        if error:
            record(operation, outcome, resources=resources, error=error)
        else:
            record(operation, outcome, resources=resources)
    except Exception:  # noqa: BLE001 - auditing must not break the operation
        logger.debug("SEL audit failed for %s", operation, exc_info=True)


def audit_or_raise(operation: str, outcome: str, resources: str = "") -> None:
    """One audit row through ``ctx.audit.record_or_raise``, or raise. BLOCKING.

    The row ``record`` writes (``app:spec-builder``, ``spec-builder.<operation>``,
    an ``api_access`` row), written synchronously with the log's ``critical`` flag,
    so a row that did not land raises and the caller refuses the action it gates.
    A context without the fail-closed writer raises :class:`HostCapabilityMissing`.
    """
    sink = getattr(bound(), "audit", None)
    record_or_raise = getattr(sink, "record_or_raise", None)
    if not callable(record_or_raise):
        raise HostCapabilityMissing("the gateway's audit seam has no fail-closed writer")
    record_or_raise(operation, outcome, resources=resources)


def _owner_denied() -> Any:
    """The host owner gate's own refusal, so both paths read the same to a user."""
    from aiohttp import web

    return web.json_response(
        {"code": "owner_only", "error": "owner authorization required"}, status=403
    )


async def require_owner(request: Any, operation: str) -> Any | None:
    """``None`` when the caller is the dashboard owner, else the refusal to return.

    *operation* is bare (``"execute"``): the host prefixes the app's own name when it
    audits a denial. A context without the gate refuses everyone, the owner included,
    with the host gate's own response, and writes the one denial row the host's gate
    would have written for that operation.
    """
    gate = getattr(bound(), "require_owner", None)
    if not callable(gate):
        audit(operation, "denied", "owner_gate_unavailable")
        return _owner_denied()
    return await gate(request, operation)


def chat_slots(ctx: Any | None = None) -> Any | None:
    """``ctx.chat_slots`` when the context carries one, else ``None``.

    The public seam for this app's own chat slots. The gateway hands it to a
    manifest that declares ``permissions.chatSlots``. *ctx* defaults to the bound
    context.
    """
    seam = getattr(bound() if ctx is None else ctx, "chat_slots", None)
    return seam if callable(getattr(seam, "send", None)) else None


def require_chat_slots() -> Any:
    """``ctx.chat_slots`` from the bound context, or :class:`HostCapabilityMissing`."""
    seam = chat_slots()
    if seam is None:
        raise HostCapabilityMissing("the gateway provides no ctx.chat_slots")
    return seam


# ── what this gateway lacks ─────────────────────────────────────────────────


def _sdk_issue() -> str:
    return (
        "the backend SDK Spec Builder needs is missing ("
        + ", ".join(missing())
        + "): no spec can be listed, planned or built"
    )


def capability_issues(ctx: Any) -> list[str]:
    """What this gateway lacks, as the sentences ``ctx.health`` reports."""
    issues: list[str] = []
    if HOST_GAPS:
        issues.append(_sdk_issue())
    if sdk_level(ctx) < REQUIRED_SDK_LEVEL:
        issues.append(
            f"App Kit level {REQUIRED_SDK_LEVEL} is required (this gateway reports "
            f"{sdk_level(ctx)}): no spec can be listed, planned or built"
        )
    if chat_slots(ctx) is None:
        issues.append("no ctx.chat_slots: no spec's worker can be opened, sent to or stopped")
    if not callable(getattr(getattr(ctx, "scrub", None), "outbound", None)):
        issues.append("no outbound scrubber: every document and transcript is withheld")
    if not callable(getattr(ctx, "require_owner", None)):
        issues.append("no owner gate: the execute and stop controls refuse every caller")
    return issues


def missing_for_route(*, needs_chat_slots: bool) -> list[str]:
    """The pieces a route cannot run without that the bound context lacks.

    Every route needs the backend SDK and the App Kit level; a route that reads or
    acts on a spec's worker needs ``ctx.chat_slots`` too. The scrubber and the owner
    gate are not listed: without them a route still runs and withholds its text or
    refuses its caller, which is the stricter answer.
    """
    ctx = bound()
    out: list[str] = []
    if HOST_GAPS:
        out.append("the backend SDK")
    if sdk_level(ctx) < REQUIRED_SDK_LEVEL:
        out.append(f"App Kit level {REQUIRED_SDK_LEVEL}")
    if needs_chat_slots and chat_slots(ctx) is None:
        out.append("app chat slots")
    return out


def unsupported(route: str, lacking: list[str]) -> Any:
    """The refusal for a route this gateway cannot serve, with its one denial row."""
    from aiohttp import web

    audit("host_unsupported", "denied", f"{route}: lacks {', '.join(lacking)}")
    return web.json_response(
        {
            "code": "host_unsupported",
            "error": (
                "This Kiro Crew cannot run Spec Builder: it lacks "
                + ", ".join(lacking)
                + ". Update Kiro Crew."
            ),
        },
        status=503,
    )
