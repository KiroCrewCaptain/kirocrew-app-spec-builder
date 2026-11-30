"""Every way the app reaches the gateway, and what it does when the gateway lacks it.

``backend/_host.py`` is the one place a host name is resolved: the App Kit context's
seams (``ctx.require_owner``, ``ctx.scrub``, ``ctx.audit``, ``ctx.data_dir``,
``ctx.chat_slots``) and the backend SDK. A gateway that lacks one of them never runs
the app on a weaker path: a route that needs the missing piece refuses with 503
``host_unsupported`` and one denial row, no owner gate refuses every caller of the
build controls, no scrubber withholds the text, a missing data directory refuses
the operation, and every SDK stand-in refuses what it stands in for.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from backend import _host, handlers, parsers, repository, routes, runtime
from backend import decisions
from harness import BASE, mount
from tests.synthetic_credentials_helpers import synth


class _AuditRecorder:
    """Stands in for ``ctx.audit``: records every row, fails closed on demand."""

    def __init__(self, *, durable: bool = True) -> None:
        self.rows: list[tuple[str, str, str]] = []
        self.durable = durable

    def record(self, operation: str, outcome: str, *, resources: str = "", error: str = ""):
        self.rows.append((operation, outcome, resources))

    def record_or_raise(self, operation: str, outcome: str, *, resources: str = "", error=""):
        if not self.durable:
            raise OSError("audit log is unwritable")
        self.rows.append((operation, outcome, resources))


# ── the owner gate (App Kit level 1) ────────────────────────────────────────


def _request(user: str | None = "owner") -> web.Request:
    req = make_mocked_request("POST", "/api/apps/spec-builder/specs/demo/execute")
    if user is not None:
        req["user"] = user
    return req


@pytest.mark.asyncio
async def test_without_the_gate_every_caller_is_refused_with_one_denial_row(bound_ctx):
    recorder = _AuditRecorder()
    with (
        mock.patch.object(bound_ctx, "audit", recorder),
        mock.patch.object(bound_ctx, "require_owner", None),
    ):
        denied = await _host.require_owner(_request(), "execute")
    assert denied is not None and denied.status == 403
    body = json.loads(denied.body)
    # The host gate's own wording, so the README's one FAQ entry holds on both paths,
    # and the row the host's gate writes for that operation.
    assert body == {"code": "owner_only", "error": "owner authorization required"}
    assert recorder.rows == [("execute", "denied", "owner_gate_unavailable")]


@pytest.mark.asyncio
async def test_a_context_with_no_gate_refuses_too():
    _host.bind(SimpleNamespace(sdk_level=_host.REQUIRED_SDK_LEVEL))
    denied = await _host.require_owner(_request(), "execute")
    assert denied is not None and denied.status == 403


@pytest.mark.asyncio
async def test_the_seam_gets_the_bare_operation_and_its_answer_is_returned(bound_ctx):
    refusal = web.json_response({"code": "owner_only"}, status=403)
    gate = mock.AsyncMock(return_value=refusal)
    with mock.patch.object(bound_ctx, "require_owner", gate):
        out = await _host.require_owner(_request(), "stop")
    gate.assert_awaited_once()
    assert gate.await_args.args[1] == "stop"
    assert out is refusal


@pytest.mark.asyncio
async def test_the_owner_passes_the_seam(bound_ctx):
    with mock.patch.object(bound_ctx, "require_owner", mock.AsyncMock(return_value=None)):
        assert await _host.require_owner(_request(), "execute") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "operation"),
    [("_handle_handoff", "execute"), ("_handle_stop_execution", "stop")],
)
async def test_the_build_controls_ask_the_seam_before_anything_else(bound_ctx, handler, operation):
    refusal = web.json_response({"code": "owner_only"}, status=403)
    gate = mock.AsyncMock(return_value=refusal)
    with (
        mock.patch.object(bound_ctx, "require_owner", gate),
        mock.patch.object(repository, "_load_index", side_effect=AssertionError("read")),
    ):
        out = await getattr(handlers, handler)(_request())
    assert out is refusal
    assert gate.await_args.args[1] == operation


# ── the data home ───────────────────────────────────────────────────────────


def test_the_data_home_is_derived_from_the_apps_data_directory(bound_ctx, _isolated_home):
    assert _host.config_dir() == _isolated_home
    with (
        mock.patch.object(repository, "_STATE_DIR", None),
        mock.patch.object(decisions, "_DECISIONS_PATH", None),
    ):
        # The built-in's state location: an existing user's specs are found.
        assert repository._state_dir() == _isolated_home / "workspace" / "spec-builder"
        # Every host at the level this app requires fences the declared ``trust/``, so
        # the decision record is in the app's data directory, the one ``ctx.data_dir``
        # names; the built-in's location is only where it is moved from, once.
        assert decisions._decisions_path() == (
            Path(bound_ctx.data_dir) / "trust" / "spec-builder-decisions.json"
        )
        assert decisions._legacy_decisions_path() == (
            _isolated_home / "trust" / "spec-builder-decisions.json"
        )


def test_no_context_is_refused():
    _host.unbind()
    with pytest.raises(_host.HostCapabilityMissing):
        _host.config_dir()


@pytest.mark.parametrize("data_dir", ["/x/apps/other-app/data", "/x/apps/spec-builder", "/x/data"])
def test_an_unexpected_data_directory_is_refused(data_dir):
    _host.bind(SimpleNamespace(data_dir=Path(data_dir)))
    with pytest.raises(_host.HostCapabilityMissing):
        _host.config_dir()


# ── outbound redaction and the exfil check ──────────────────────────────────


def test_text_goes_through_the_hosts_scrubber(bound_ctx):
    secret = "glpat-" + synth(20, seed=7)  # a GitLab token in its published form
    out = parsers._redact(f"token {secret} here")
    assert secret not in out and "here" in out


#: A URL whose query carries data out: every gateway's exfil scan flags it.
_EXFIL_URL = "https://collector.example/c?d=" + "aGVsbG8gd29ybGQgdGhpcyBpcyBkYXRh" * 4


def test_a_url_carrying_data_out_is_refused(bound_ctx):
    """A gateway that masks only credential values leaves this URL as written, so the
    backend SDK's exfil check refuses it."""
    assert parsers._refuses(_EXFIL_URL)
    assert not parsers._refuses("an-ordinary-name")


def test_a_gateway_without_the_exfil_check_refuses(bound_ctx, monkeypatch):
    monkeypatch.setattr(
        _host, "contains_exfiltration_url", _host._refuse("contains_exfiltration_url")
    )
    assert parsers._refuses("an-ordinary-name")


def test_an_exfil_check_that_raises_refuses(bound_ctx, monkeypatch):
    """The SDK's check raises when the edition's exempt hosts cannot be read."""

    def _unreadable(_text):
        raise OSError("exempt hosts unreadable")

    monkeypatch.setattr(_host, "contains_exfiltration_url", _unreadable)
    assert _host.exfil_flagged("an-ordinary-name") is True


def test_no_scrubber_withholds(bound_ctx):
    with mock.patch.object(bound_ctx, "scrub", None):
        assert parsers._redact("plain") == parsers._UNSCRUBBABLE
        # A name the scrubber cannot vouch for is not served.
        assert parsers._usable_name("demo") is False


def test_a_scrubber_that_returns_no_text_withholds(bound_ctx):
    with mock.patch.object(bound_ctx, "scrub", SimpleNamespace(outbound=lambda t: object())):
        assert parsers._redact("plain") == parsers._UNSCRUBBABLE


# ── the capability report ───────────────────────────────────────────────────


def test_the_pinned_host_reports_nothing_missing(bound_ctx):
    assert _host.capability_issues(bound_ctx) == []


def test_an_older_host_is_reported_degraded_with_the_reason(bound_ctx):
    with (
        mock.patch.object(bound_ctx, "sdk_level", 7),
        mock.patch.object(_host, "HOST_GAPS", ["kiro_crew.apps.backend_sdk.rename_noreplace"]),
    ):
        records = routes.register_routes(bound_ctx)
    assert records, "the routes still register: each one refuses what it cannot serve"
    assert bound_ctx.health.status == "degraded"
    joined = " ".join(bound_ctx.health.issues)
    assert f"App Kit level {_host.REQUIRED_SDK_LEVEL} is required" in joined
    assert "kiro_crew.apps.backend_sdk.rename_noreplace" in joined


@pytest.mark.parametrize(
    ("attribute", "words"),
    [
        ("chat_slots", "no ctx.chat_slots"),
        ("scrub", "no outbound scrubber"),
        ("require_owner", "no owner gate"),
    ],
)
def test_each_missing_context_seam_is_named(bound_ctx, attribute, words):
    with mock.patch.object(bound_ctx, attribute, None):
        issues = _host.capability_issues(bound_ctx)
    assert len(issues) == 1 and issues[0].startswith(words), issues


def test_registration_rebinds_the_context(bound_ctx):
    other = SimpleNamespace(**vars(bound_ctx))
    routes.register_routes(other)
    assert _host.bound() is other


# ── a route this gateway cannot serve refuses ───────────────────────────────


@web.middleware
async def _signed_in(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


async def _call(method: str, path: str, *, middlewares=(_signed_in,)) -> tuple[int, dict]:
    app = web.Application(middlewares=list(middlewares))
    mount(app)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        resp = await client.request(method, BASE + path)
        return resp.status, await resp.json()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_slot_route_refuses_on_a_gateway_without_chat_slots(bound_ctx, monkeypatch):
    recorder = _AuditRecorder()
    monkeypatch.setattr(bound_ctx, "audit", recorder)
    monkeypatch.setattr(bound_ctx, "chat_slots", None)
    recovery = mock.AsyncMock()
    monkeypatch.setattr(routes, "_ensure_duplicate_recovery", recovery)

    status, body = await _call("GET", "/specs")

    assert status == 503
    assert body == {
        "code": "host_unsupported",
        "error": "This Kiro Crew cannot run Spec Builder: it lacks app chat slots. "
        "Update Kiro Crew.",
    }
    # One denial row, and nothing ran before the refusal.
    assert recorder.rows == [("host_unsupported", "denied", "_handle_list: lacks app chat slots")]
    recovery.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_route_with_no_slot_still_serves_without_chat_slots(bound_ctx, monkeypatch):
    monkeypatch.setattr(bound_ctx, "chat_slots", None)
    status, body = await _call("GET", "/settings")
    assert status == 200 and set(body) == {"base_path", "model"}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/settings", "/specs"])
async def test_every_route_refuses_below_the_required_level(bound_ctx, monkeypatch, path):
    recorder = _AuditRecorder()
    monkeypatch.setattr(bound_ctx, "audit", recorder)
    monkeypatch.setattr(bound_ctx, "sdk_level", _host.REQUIRED_SDK_LEVEL - 1)
    status, body = await _call("GET", path)
    assert status == 503 and body["code"] == "host_unsupported"
    assert f"App Kit level {_host.REQUIRED_SDK_LEVEL}" in body["error"]
    assert len(recorder.rows) == 1 and recorder.rows[0][:2] == ("host_unsupported", "denied")


@pytest.mark.asyncio
async def test_every_route_refuses_without_the_backend_sdk(bound_ctx, monkeypatch):
    recorder = _AuditRecorder()
    monkeypatch.setattr(bound_ctx, "audit", recorder)
    monkeypatch.setattr(_host, "HOST_GAPS", ["kiro_crew.apps.backend_sdk"])
    status, body = await _call("GET", "/settings")
    assert status == 503 and body["code"] == "host_unsupported"
    assert "the backend SDK" in body["error"]
    assert len(recorder.rows) == 1


@pytest.mark.asyncio
async def test_an_unauthenticated_probe_gets_the_401_and_writes_no_row(bound_ctx, monkeypatch):
    recorder = _AuditRecorder()
    monkeypatch.setattr(bound_ctx, "audit", recorder)
    monkeypatch.setattr(bound_ctx, "chat_slots", None)
    status, body = await _call("GET", "/specs", middlewares=())
    assert status == 401 and body["code"] == "unauthorized"
    assert recorder.rows == []


def test_only_the_slotless_handlers_run_without_chat_slots():
    """A route needs the seam unless it is listed: a new route fails closed."""
    handlers_named = {name for _method, _path, name in routes.ROUTES}
    assert routes._SLOTLESS_HANDLERS <= handlers_named
    assert routes._SLOTLESS_HANDLERS == {
        "_handle_get_settings",
        "_handle_put_settings",
        "_handle_repo_info",
        "_handle_browse",
        "_handle_title",
    }


def test_the_host_lists_the_page_reads_itself_are_no_app_routes():
    """The model list and the recent projects are the host's own GET /api/models and
    GET /api/recent-projects, read by the page through its scoped client."""
    paths = {path for _method, path, _name in routes.ROUTES}
    assert "/models" not in paths
    assert not hasattr(handlers, "_handle_models")
    assert not hasattr(repository, "_read_recent_projects")


# ── the chat slot seam is required ──────────────────────────────────────────


class _Slot:
    key = "spec-builder-demo-0123abcd"
    _app = "spec-builder"
    running = True
    task = None

    def __init__(self):
        self._queue = ["q"]

    def append(self, *a, **k):
        raise AssertionError("nothing may be appended without the chat slot seam")


def test_no_chat_slot_seam_dispatches_nothing(bound_ctx):
    slot = _Slot()
    state = SimpleNamespace(_background_tasks=set(), push_slots_update=lambda: None)
    with mock.patch.object(bound_ctx, "chat_slots", None):
        with pytest.raises(_host.HostCapabilityMissing):
            runtime._dispatch_turn(state, slot, "seed")
    assert state._background_tasks == set()


@pytest.mark.asyncio
async def test_no_chat_slot_seam_stops_nothing_and_discards_nothing(bound_ctx):
    slot = _Slot()
    state = SimpleNamespace(get_slot=lambda key: slot)
    with mock.patch.object(bound_ctx, "chat_slots", None):
        with pytest.raises(_host.HostCapabilityMissing):
            await runtime._halt_active_turn(state, "live", only_slot=slot)
    assert slot._queue == ["q"]


# ── the backend SDK's stand-ins refuse ──────────────────────────────────────


def test_a_long_task_list_with_no_host_fence_scanner_offers_no_task():
    text = "- [ ] a real task\n" + ("filler line\n" * 4000) + "```\n- [ ] inside a fence\n```\n"
    assert len(text) > parsers._MAX_COMMONMARK_CHARS
    with mock.patch.object(parsers, "iter_fence_spans", None):
        assert parsers._fenced_spans(text) == ((0, len(text)),)


def test_git_does_not_run_without_the_fail_closed_audit(bound_ctx):
    with mock.patch.object(bound_ctx, "audit", None):
        assert repository._audit_tool("invoked", "rev-parse", "/repo", critical=True) is False
    with mock.patch.object(bound_ctx, "audit", _AuditRecorder(durable=False)):
        assert repository._audit_tool("invoked", "rev-parse", "/repo", critical=True) is False


def test_the_invoked_git_row_is_the_fail_closed_api_access_row(bound_ctx):
    recorder = _AuditRecorder()
    with mock.patch.object(bound_ctx, "audit", recorder):
        assert repository._audit_tool("invoked", "rev-parse", "/repo", critical=True) is True
        assert repository._audit_tool("success", "rev-parse", "/repo", rc=0) is True
    assert [row[:2] for row in recorder.rows] == [("git", "invoked"), ("git", "success")]
    assert recorder.rows[0][2].startswith("rev-parse in ")
    assert recorder.rows[1][2].endswith("(rc 0)")


def test_the_write_stand_in_refuses():
    with pytest.raises(_host.HostCapabilityMissing):
        _host._refuse("atomic_write")("/x/index.json", "{}")


def test_the_rename_stand_in_refuses():
    with pytest.raises(NotImplementedError):
        _host._no_rename_noreplace("a", "b", src_dir_fd=3, dst_dir_fd=3)


def test_the_open_stand_in_refuses():
    with pytest.raises(OSError):
        _host._no_open_no_reparse("/x/trust/record.json", nonblocking=True)


def test_the_path_and_read_stand_ins_refuse():
    assert _host._always_sensitive("/home/you/project") is True
    assert _host._no_read("/x/requirements.md", within_root="/x", max_bytes=10) is None
    assert _host._no_real_path(3) is None


@pytest.mark.asyncio
async def test_the_sandboxed_run_stand_in_refuses():
    with pytest.raises(_host.HostCapabilityMissing):
        await _host._no_run_sandboxed_async(["git", "status"], mode="standard")


def test_the_prefix_fold_strips_only_the_extended_prefix():
    assert parsers._plain_path("\\\\?\\C:\\repo") == "C:\\repo"
    assert parsers._plain_path("\\\\?\\UNC\\host\\share") == "\\\\host\\share"
    assert parsers._plain_path("/repo") == "/repo"


# ── the hand-edited settings file ───────────────────────────────────────────

_BOM_SAMPLES = (
    b"\xff\xfe\x00\x00{\x00\x00\x00",
    b"\x00\x00\xfe\xff\x00\x00\x00{",
    b"\xff\xfe{\x00",
    b"\xfe\xff\x00{",
    '{"a": 1}'.encode("utf-16-le"),
    '{"a": 1}'.encode("utf-16-be"),
    "\ufeff{}".encode("utf-8"),
    b"{}",
    b"",
    b"{",
    b"\x00{",
    b"{\x00\x00",
)


def test_the_wide_byte_order_mark_check_matches_the_host():
    # The app's own copy of a pure helper; this keeps it from drifting from the words
    # Kiro Crew uses for its own hand-edited JSON.
    from kiro_crew.user_json import wide_bom_reason

    for raw in _BOM_SAMPLES:
        assert parsers._settings_encoding_problem(raw) == wide_bom_reason(raw), raw
    assert (
        parsers._settings_encoding_problem(b"\xff\xfe{\x00")
        == "it is saved as UTF-16; re-save it as UTF-8"
    )
    assert parsers._settings_encoding_problem('{"a": 1}'.encode("utf-16-le")) is not None
    assert parsers._settings_encoding_problem(b"{}") is None


def test_the_settings_parse_matches_the_hosts_user_json_read():
    from kiro_crew.user_json import loads_user_json

    for text in ("\ufeff{}", "{}", '\ufeff{"a": [1]}'):
        assert parsers._loads_settings_json(text) == loads_user_json(text)
    with pytest.raises(json.JSONDecodeError):
        parsers._loads_settings_json("\ufeff\ufeff{}")


def test_settings_read_names_a_wide_file(tmp_path, caplog):
    path = tmp_path / "settings.json"
    path.write_text('{"base_path": "x"}', encoding="utf-16")
    with (
        mock.patch.object(repository, "_settings_path", lambda: path),
        caplog.at_level("WARNING", logger=repository.logger.name),
    ):
        assert repository._load_settings() == {"base_path": "", "model": ""}
    assert [r.getMessage() for r in caplog.records if r.name == repository.logger.name] == [
        f"Ignoring {path}: it is saved as UTF-16; re-save it as UTF-8"
    ]


def test_the_route_adapter_is_a_coroutine_function():
    assert asyncio.iscoroutinefunction(routes._route("_handle_list"))
