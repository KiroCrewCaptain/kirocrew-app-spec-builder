"""Serve the app's ``hooks.routes`` records on a test's own aiohttp application.

The gateway's ``RouteRegistry`` calls ``register_routes(ctx)``, matches a request
under ``/api/apps/spec-builder`` against the returned records and calls
``handler(request, ctx)``. ``mount`` does the same on a plain application, so the
route tests drive the built-in's URLs through the app's real registration.

The gateway builds ``ctx.chat_slots`` with its own application, whose ``"state"``
is the dashboard state every route reads off ``request.app``. ``mount`` rebuilds
the bound context's seam over the test's application the same way, so a state the
test sets as ``client.app["state"]`` is the one the seam's AutoNudge views read;
``use_dashboard_state`` does it for a state a test builds without a client.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from backend import _host
from backend import routes as composition

BASE = "/api/apps/spec-builder"


def _seam_over(ctx: Any, http_app: Any) -> None:
    """Point *ctx*'s ``ChatSlotSDK`` at *http_app*, as the gateway's context builder does.

    The SDK object is kept (a patch a test made on it stands); a context without
    the seam, or one a test gave a stand-in, is left as it is.
    """
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

    seam = getattr(ctx, "chat_slots", None)
    if isinstance(seam, ChatSlotSDK):
        seam._http_app = http_app


def use_dashboard_state(state: Any, ctx: Any = None) -> Any:
    """Point the bound context's chat slot seam at *state*; returns *state*.

    For a test that calls the backend with a hand-built dashboard state: the seam's
    AutoNudge views read the state from the gateway's application when the caller
    hands them none, as the backend's loop lookups do.
    """
    _seam_over(ctx if ctx is not None else _host.bound(), {"state": state})
    return state


def mount(app: web.Application, ctx: Any = None) -> list[Any]:
    """Register the app's routes on *app* with *ctx* (default: the bound context)."""
    ctx = ctx if ctx is not None else _host.bound()
    _seam_over(ctx, app)
    records = composition.register_routes(ctx)
    for record in records:

        async def _serve(request: web.Request, _record=record) -> web.StreamResponse:
            return await _record.handler(request, ctx)

        _serve.__name__ = record.handler.__name__
        app.router.add_route(record.method, BASE + record.path, _serve)
    return records
