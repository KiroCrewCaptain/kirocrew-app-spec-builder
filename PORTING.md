# Porting notes: built-in → external app

This repository was ported from Kiro Crew's built-in Spec Builder at KiroCrew
`main` `55439d8770`:

- the backend, `src/kiro_crew/apps/builtins/spec_builder/` (`app.json`,
  `backend/*.py`, `backend/orchestration/*.py`, `skills/spec-workflow/SKILL.md`,
  and its own `tests/`);
- the dashboard page, `website/src/apps/spec-builder/` (`SpecBuilderPage.tsx`,
  `api.ts`, `prompts.ts`, `inlineStyles.ts`, `components/*.tsx`), and its store
  art, `website/public/app-assets/spec-builder/`;
- the `apps.specBuilder.*` strings of `website/src/i18n/locales/*.json`;
- the tests: the 27 files of the app's own `tests/`, the four
  `test/test_spec_builder_routes_coverage*.py` files with
  `test/spec_builder_routes_coverage_helpers.py`, the Spec Builder cases of five
  core test files (below), the 25 `website/src/test/SpecBuilder*.test.ts(x)` /
  `specBuilder*.test.ts` files, and the project-picker cases of
  `website/src/test/windowsProjectNameSites.test.tsx` and
  `windowsBasenameSites.test.tsx`.

Paths with a line number below refer to that commit. A **gap** was something the
built-in got from Kiro Crew that an external app had no public way to get;
closing one was a Kiro Crew change (a generic, app-agnostic App Kit seam), not a
change here. Since release 0.1.3 every gap in the app's code is closed: the
backend reaches Kiro Crew only through the App Kit context and the public backend
SDK ([Every host surface is public](#every-host-surface-is-public)). Nothing here
invents an SDK API.

## What carried over unchanged

- `app.json` `name` (`spec-builder`), `version` (`0.1.0` at the port, released
  here since; see below), `author`,
  `permissions` (`api: ["/api/apps/spec-builder", "/api/apps/spec-builder/*",
  "/api/chat", "/api/chat/*"]`, `storage: true`, and `chatSlots: true` and the
  exact entries `"=/api/models"` and `"=/api/recent-projects"`, which the
  built-in's manifest declares too), `skills`, `platform`,
  `defaultEnabled: false`, `tags`, `displayName`, `description`, `useCases` and
  `configuration`. `tests/test_manifest_contract.py` compares them with the
  built-in's manifest (`tests/fixtures/builtin-app.json`), because adoption
  refuses a manifest that widens a grant or forces the app off.
- `skills/spec-workflow/SKILL.md`, byte for byte.
- The whole backend: every route's method, path, validation, status codes and
  response shape; the spec index, its tombstones and its abandoned-duplicate
  recovery; the per-spec turn lock, the decision ledger and its outbox, the
  execution claims and stop barrier, the STOP sentinel written through a pinned
  directory descriptor, the sandboxed `git` worktree calls and their audit
  trail. `backend/*.py` and `backend/orchestration/*.py` are the built-in's
  files with their imports changed (and the few call sites below).
- Where a user's data lives: specs' documents in the project folder
  (`<project>/.kiro/specs/<name>/`, or under the settings' base path), the
  app's state under `<data home>/workspace/spec-builder/` (`index.json`,
  `deleted.json`, `settings.json`), the decision record at
  `<data home>/apps/spec-builder/data/trust/spec-builder-decisions.json` (moved
  there once from the built-in's `<data home>/trust/spec-builder-decisions.json`),
  and each spec's conversation
  in the chat slot `spec-builder-<name>-<8 hex>` with app provenance
  `spec-builder`. All of these are outside the app's install directory, so an
  update or an adoption keeps them. The data home is derived from
  `ctx.data_dir` (`_host.config_dir`), never guessed.
- The page's markup, class strings and behaviour (`ui/src/`), its 184 strings
  in all 12 dashboard locales, and its local-storage keys (`spec-builder:*`).

## What changed, and why

| Built-in | Here | Why |
|---|---|---|
| `"backend": {"routes": "backend.routes:register_routes"}` (`app.json:31-33`) | `"backend": {"hooks": {"routes": "backend.routes:register_routes"}}` | Top-level `backend.routes` is read only by the built-in boot loop (`BUILTIN_NAMES`, `apps/builtins/__init__.py:20`). An installed app's routes go through the gateway's `RouteRegistry`. |
| `register_routes(app: web.Application)` adding 21 absolute routes with `app.router.add_*` (`backend/routes.py:63-104`) | `register_routes(ctx) -> list[Route]` (`routes.ROUTES`, relative paths); each record's handler is an adapter that runs the first-use duplicate recovery and then calls the built-in handler, looked up by name | The `hooks.routes` contract. `Route` is the app's own frozen dataclass (`backend/_host.py`), accepted structurally from App Kit level 1. The registry serves the records under `/api/apps/spec-builder/`, the built-in's URLs. |
| `_require_enabled` on every route (`backend/routes.py:43-60`, private `apps.manager.is_app_enabled`) | Removed | The registry takes a disabled app's routes down, so a disabled app answers 404 there instead of the built-in's 403 `app_disabled`. The page never branched on that code. |
| The duplicate-recovery task on the aiohttp application (`app[_DUPLICATE_RECOVERY_STATE]`, `backend/repository.py:92-95`, `backend/routes.py:75-76`) | A module-level holder, reset by every `register_routes` | The gateway's application is frozen once it serves; an app must not write to it. A re-enable or an update recovers again, which the recovery already tolerates. |
| GET routes answered HEAD too (aiohttp's `add_get`) | GET only | The registry dispatches the methods a record names. Nothing in the page sends HEAD. |
| `require_owner_dashboard_request(request, "spec_builder_execute")` / `"spec_builder_stop"` (`backend/orchestration/execution.py:19`, `:74`, `:592`) | `_host.require_owner(request, "execute")` / `"stop"` over `ctx.require_owner` | The level-1 owner gate. The host prefixes the app's name, so a denial is now audited as `spec-builder.execute` / `spec-builder.stop`. A context without the gate refuses every caller of Start building and Pause, the owner included, with the gate's own 403 `owner_only` and the one denial row the gate writes for that operation (resources `owner_gate_unavailable`). |
| `sel().log_api_access(caller="spec-builder", operation=…)` in `_audit` (`backend/repository.py:111-119`) | `ctx.audit.record(operation, outcome, resources=…)` (`_host.audit`) | The level-0 audit seam. Rows now read caller `app:spec-builder` and operation `spec-builder.<verb>` (the built-in wrote `spec-builder` / `<verb>`). Best-effort, as before. |
| `kiro_crew.security.{redact_credentials, redact_exfiltration_urls, redact_and_truncate}` with an import-failure flag (`backend/parsers.py:21-33`, `:64-95`) | `ctx.scrub.outbound(text).text` (`_host.scrub_text`), truncated after scrubbing | The level-0 scrub seam: the same baseline passes plus the gateway's active policy. No context, no scrubber, a scrubber that raises or returns no text: the text is withheld (`[unavailable: redaction is not available]`), as the built-in did without its security module. |
| `config_dir()` from `kiro_crew.config.paths` (`backend/repository.py:19`, `backend/decisions.py:13`) | `_host.config_dir()`, derived from `ctx.data_dir` | `ctx.data_dir` is `<data home>/apps/spec-builder/data`; a context of any other shape is refused. The built-in's state and decision record stay where they were (see above). |
| `kiro_crew.atomic_write.atomic_write` (`backend/repository.py:18`, `backend/decisions.py:12`) | The backend SDK's `atomic_write` (level 7) | The gateway's own durability helper, by reference. |
| `kiro_crew.messaging.split.iter_fence_spans` (`backend/parsers.py:15`) | The backend SDK's `iter_fence_spans` (level 21); without it a `tasks.md` over 32 KiB reads as code (no task is addressable) | The scanner is pure; the stand-in fails toward "nothing to run". |
| `sel().log_tool_invocation(..., critical=True)` for every `git` child (`backend/repository.py:37`, `:152-169`) | `ctx.audit.record_or_raise("git", "invoked", ...)` before the spawn, off the event loop, and `ctx.audit.record("git", <outcome>, ...)` after it (`repository._audit_tool`) | The level-17 fail-closed audit write. The row type changes from `tool_invocation` to `api_access`: operation `spec-builder.git`, caller `app:spec-builder`, source `app`, the lifecycle step (`invoked`, `success`, `failure`, `error`) as the outcome and `<subcommand> in <cwd>` (plus `rc`) as the resources, never the full argv. The invocation row is still written durably before git runs, and git is refused when it does not land. |
| Absolute imports `kiro_crew.apps.builtins.spec_builder.*` in the tests | `backend.*` | Hook files load into a synthetic package named after the app; relative imports are the documented form. `tests/test_manifest_contract.py` loads the hooks through the gateway's own module loader. |
| `iconUrl` / `heroImage*` / `heroImageDetail*` as `/app-assets/spec-builder/*.svg`, `screenshots` `/app-assets/…` (`app.json:55-63`) | `iconPath` / `heroImage*` / `heroImageDetail*` / `screenshots` as repo-relative PNGs under `assets/` | A registry app's art is repo-relative, and the catalog's publish step refuses SVG for a non-builtin source. The PNGs were rendered from the built-in SVGs (kept beside them): the icon at 512×512 on an opaque tile with `--ico-a` / `--ico-b` fixed to `#a78bfa` / `#7c3aed`, the heroes at 1200×675 and the detail heroes at 1200×288. |
| `ui.pages` `[{"route": "/spec-builder", "label": "Spec Builder", "icon": "ClipboardList"}]`, page compiled into the dashboard (`app.json:43-51`, `website/src/apps/builtinRegistry.ts`) | `ui.entry: "dist/index.mjs"` (a committed ESM bundle built from `ui/src/`), `ui.pages` `[{"route": "/apps/spec-builder", "label": "Spec Builder"}]`, no `icon` | An installed app ships its page as a bundle AppHost loads. The legacy `/spec-builder` route and the `ClipboardList` glyph of an adopted record come from Kiro Crew's adoption pin, never from this manifest. |
| App Store copy keys in the dashboard catalogs (`website/src/components/appstore/appManifest.ts`) | `l10n` block in `app.json` for the 11 non-English locales | The listing copy travels with the app. It is the `apps.specBuilder.manifest` subtree of `ui/i18n/<locale>.json`, kept equal by a test. |
| No `minKiroCrewVersion`, no `license` | `"minKiroCrewVersion": "0.15.0"`, `"license": "Apache-2.0"` | 0.15.0 is the first release line at App Kit level 21 (0.14.x is at level 20). An older Kiro Crew refuses to install or update to this release and keeps the release it runs, instead of updating into a backend whose every route answers 503 `host_unsupported` there (see [Fail closed](#fail-closed)); the adoption pin's `minAppSdkLevel` 21 holds a builtin-owned record the same way. The 503 refusal stays for a host that reports 0.15.0 without the level. The license is the repository's. |
| The settings dialog's model list through the dashboard's `useAvailableModels()` (`GET /api/models`, `SettingsModal.tsx:22`, `:34`), and the folder picker's recent projects read by the backend from `<data home>/recent_projects.json` into the browse response's `recents` (`backend/repository.py:1103-1112`, `backend/handlers.py:190`) | The page reads `GET /api/models` and `GET /api/recent-projects` itself, through its scoped client; `permissions.api` declares them as the exact entries `=/api/models` and `=/api/recent-projects`. No `GET /models` app route and no `recents` field | Two parity declarations: the built-in page already read both lists (the model list from that very path), and the wheel copy declares the same two entries, so adoption carries them as no widening. An exact entry grants nothing below its path. Until 0.1.2 the app served the model list from the gateway's private handler (`dashboard.handlers.api_models`, gap 5) and read the recents file itself. |

## Every host surface is public

Since release 0.1.3 the backend reaches Kiro Crew through two public surfaces
and nothing else: the App Kit context handed to `register_routes`
(`ctx.chat_slots`, `ctx.audit`, `ctx.scrub`, `ctx.require_owner`, `ctx.data_dir`,
`ctx.health`, `ctx.sdk_level`), and the backend SDK package
`kiro_crew.apps.backend_sdk`. `request.app["state"]` is handed, unread, to the
`ChatSlotSDK` methods as their `state` argument. `backend/_host.py` is the one
module that names `kiro_crew`, and it names only the backend SDK
(`tests/test_no_host_imports.py` pins both, that the pinned Kiro Crew provides
every name in `_host.HOST_NAMES`, and that each is published at App Kit level
21 or earlier). The fallback 0.1.1 and 0.1.2 kept for a gateway without
`ctx.chat_slots` (the same gateway functions resolved by name through
`importlib`, with `HOST_FUNCTIONS` listing them) is gone: such a gateway gets the
refusal below. Each private name the app reached until 0.1.2 is closed:

| Private name (0.1.2) | Use | Now |
|---|---|---|
| `atomic_write.atomic_write` | the index, tombstones, settings and decision record | `backend_sdk.atomic_write` (level 7) |
| `platform_compat.IS_MACOS`, `IS_WINDOWS` | the Darwin case-fold of the turn-lock keys | `backend_sdk.IS_MACOS` (level 7); the `IS_WINDOWS` lookup is dropped, nothing read it |
| `security.is_sensitive_path` | refusing a project folder, spec directory or file that is a credential store, the data home or a policy file | `backend_sdk.is_sensitive_path` (level 7) |
| `security.scan_exfiltration_urls` | refusing a spec name or model id that carries a URL sending data out | `backend_sdk.contains_exfiltration_url` (level 17); a check that raises refuses |
| `hooks.safe_read_file_bytes_nolink` | the no-follow reads of the spec documents | `backend_sdk.read_bytes_nofollow` (level 7), the same `within_root` and `max_bytes` |
| `pinned_fs.fd_real_path` | the descriptor-pinned directory checks | `backend_sdk.fd_real_path` (level 14) |
| `sandbox.sandboxed_spawn_argv`, `create_subprocess_limited`, `shielded_prepare_off_loop` | every `git` child | `backend_sdk.run_sandboxed_async` (level 7) at the standard tier, the built-in's: prepared off the event loop and shielded, killed with its process group on a cancel |
| `platform_compat.rename_noreplace`, `RENAME_NOREPLACE_AVAILABLE` | Duplicate's atomic no-replace publish | the backend SDK names of the same spelling (level 21) |
| `platform_compat.open_file_no_reparse` | the one-time move of the decision record an earlier release left in the data home's gated `trust/`, which `read_bytes_nofollow` refuses as a sensitive path | `backend_sdk.open_file_no_reparse` (level 21) |
| `messaging.split.iter_fence_spans` | the fence scan of a `tasks.md` over 32 KiB | `backend_sdk.iter_fence_spans` (level 21) |
| `platform_compat.strip_extended_length_prefix` | Windows path containment | the app's own `parsers._plain_path`, the same lexical fold; no lookup |
| `sel.sel().log_tool_invocation(critical=True)` | the fail-closed record before each `git` | `ctx.audit.record_or_raise` (level 17) for the invocation row and `ctx.audit.record` for the outcome rows; the rows are `api_access` rows now (see the table above) |
| `chat_runner._run_chat`, `_start_next_queued_turn`; `turn_dispatch.bounded_chat_turn`; `constants.CHAT_TURN_TIMEOUT`; `session_control.containment_meta`; `chat_persistence.rehydrate_slot_from_history_async`, `save_slot_off_loop`; `chat_utils._history_key_for`; `session_lifecycle.compaction_in_flight`; `slot_buffers.flush_restored_hold`; `snapshot_commit.close_in_flight`; `autonudge.AutoNudgeService`, `get_instance`; `autonudge_authz.authorize_and_add_nudge` | the spec worker's whole lifecycle: relaying a seed, decision, task or handoff turn, queueing behind a running one, restoring a cold transcript, Pause, delete's archive, the transcript, and the build's AutoNudge loop | `ctx.chat_slots` (level 7): `restore`, `open`, `send`, `reserve`, `stop_turn`, `archive`, `transcript`, `nudges`, `nudge_maintenance` and `arm_nudge`, which run those same gateway functions |
| `request.app["state"]` internals: `get_slot`, `_slots`, `get_or_create_slot`, `push_slot_title`, `_background_tasks`, `sessions`, `conversation_log`; writes of `slot._app`, `slot.project`, `slot.model`, `slot.title`, `slot._titled`, `slot.task`, `slot.queue_append`, `slot._pending_synthesis` | slot lookups and ownership checks, the title, follow-up tasks, the reservation hand-off, the queued-work discard | `ctx.chat_slots.get` (this app's own live slot, or none), `set_title(..., only_untitled=True)` (redacted, marked for the periodic save), `track`, `send(..., reservation=)` and the seam's own discard inside `stop_turn` and `archive`; a slot's `key`, `running`, `task` and `_turn_generation` are only read |
| the worker's project and model stamped on the slot | scoping the worker to the validated project folder and the app-wide default model | `ctx.chat_slots.open(..., project=, model=)` (level 21), which judges the project with the new-chat route's own check and audits a refusal itself (the app writes no second row) |
| the archived slot put back into `state._slots` when its cancelled turn outlived the wait | keeping a still-running orphan addressable for a retry | removed: level 21's `archive` keeps such a slot registered and open and answers `False`, and the orphan cleanup refuses Create until the turn ends |
| `dashboard.chat_delivery.normalize_send_id` | checking the chat embed's `sendId` before it is stored on the user row | `ChatSlotSDK.send`'s own check (level 21); the app hands the id over as it arrived |
| `apps.agent_readonly_dirs.MANIFEST_KEY` (a seam probe) | telling whether the host fences `agentReadOnlyDirs` | removed: every host at level 21 fences it, so the decision record is always in `<data dir>/trust/` |
| `dashboard.handlers.api_models` | the app's own `GET /models` | removed: the page reads `GET /api/models` (`=/api/models`) |
| (a plain read of `<data home>/recent_projects.json`) | the browse response's `recents` | removed: the page reads `GET /api/recent-projects` (`=/api/recent-projects`) |
| two sets the app kept on the gateway's dashboard state (`_spec_decision_deliveries_inflight`, `_consumed`) | the decision outbox's process-local claims | the app's own module sets (`decision_outbox._DELIVERIES_INFLIGHT`, `_DELIVERIES_CONSUMED`), as `routes.py` holds the duplicate recovery |

### Fail closed

`backend/_host.py` imports the backend SDK through `importlib`, requires its
`SDK_LEVEL` to be 21 or more and checks that it has every name; a gap is
recorded in `_host.HOST_GAPS` and the name gets a stand-in that refuses (every
path sensitive, no read, no descriptor path, no write, no open, no rename, no
`git`, every URL flagged). `_host.capability_issues(ctx)` names what the gateway
lacks (the SDK or its level, `ctx.sdk_level` below 21, no `ctx.chat_slots`, no
scrubber, no owner gate) and `register_routes` reports it through `ctx.health`.
No route runs on a weaker path: a signed-in request on a gateway without the SDK
or the level, and one to any route but settings, repo-info, browse and the title
without `ctx.chat_slots` (`routes._SLOTLESS_HANDLERS`), answers 503
`{"code": "host_unsupported", "error": "This Kiro Crew cannot run Spec Builder: it
lacks <what>. Update Kiro Crew."}` before anything runs, and writes one
`spec-builder.host_unsupported` denial row naming the route and what it lacks. A
context without the owner gate refuses Start building and Pause with the gate's
own response and denial row, and one without the scrubber withholds every text.

### What the seam changes

- **An existing worker keeps its project and model.** The seam stamps them on a
  NEW slot only, and an existing one (restored from its transcript after a
  restart, say) runs as it was; the built-in re-stamped the project on every
  read.
- **Only this app's own slots are seen.** The seam answers no other: a slot that
  someone else opened under one of this app's keys is never read, sent to,
  stopped or archived, `open` refuses it (`spec_slot_foreign_denied`), and the
  directory busy checks no longer count it. For a spec whose worktree is gone
  (where no slot is opened) the detail read therefore cannot tell such a slot
  from no slot, so it answers `chat_slot_owned: false` and the page mounts no
  chat on the key; Delete still has the identity it sends back.
- **AutoNudge loops are this app's view.** The live view lists the loops on
  this app's live slots; the maintenance view adds the ones whose saved
  transcript records this app, for the orphan cleanup.

## Remaining gaps

1. **Closed in 0.1.3: the private gateway names.** Every one is replaced by a
   public surface ([Every host surface is public](#every-host-surface-is-public));
   a gateway that lacks one gets the app's refusal, never a weaker path.
2. **Execution trust.** A built-in's in-gateway Python is exempt from the
   third-party execution gate (`apps/execution.py`, `is_builtin_app`). This
   copy's hooks load only when the operator trusts it. For an existing user
   Kiro Crew's adoption writes that grant for this repository; a fresh install
   goes through the normal trust dialog.
3. **The decision record is agent-unwritable through the app's own manifest.**
   The built-in put `spec-builder-decisions.json` under the data home's `trust/`
   so an agent cannot erase or forge a recorded answer. `app.json` declares
   `trust` in `agentReadOnlyDirs` (App Kit seam level 7, App Kit spec §39), so the
   record lives in `<data dir>/trust/` and is moved there once from the old
   location (copy first, remove after, through the backend SDK's
   `open_file_no_reparse`). Every host at App Kit level 21 fences the key, so
   0.1.3 dropped the seam probe it carried for a level-7 host that might not.
4. **Slot-mode and sidebar.** Spec slots are created with `app="spec-builder"`
   and the default mode, exactly as the built-in did; they show in the chat
   sidebar's app grouping as before. No core literal names this app's mode.
5. **Closed in 0.1.3: the model list and the recent projects.** The built-in
   settings dialog read the dashboard's shared `useAvailableModels()`
   (`GET /api/models`, `SettingsModal.tsx:22`, `:34`), and its folder picker the
   recent projects. Until 0.1.2 that path was outside this app's API grant, so the
   page asked an app route answering with the gateway's private handler, and the
   backend read `<data home>/recent_projects.json` itself. Now the app and the wheel
   copy declare `=/api/models` and `=/api/recent-projects`, and the page reads both
   through its scoped client.
6. **Styles.** The page keeps the built-in's Tailwind utility class strings and
   the dashboard's CSS custom properties (`var(--accent)`, …). They render
   because the dashboard's stylesheet carries them while the compiled built-in
   page ships with Kiro Crew; nothing in the App Kit documents them as a stable
   surface yet.
7. **Store listing localization.** The catalog's publish step does not carry
   `l10n` yet, so a store row that is not installed shows English.
8. **Sidebar icon on a fresh install.** The `ClipboardList` glyph and the
   `/spec-builder` route are shown only for an adopted record (from Kiro Crew's
   pin). A fresh install lives at `/apps/spec-builder` with the `iconPath` image.
9. **Author.** `app.json` keeps `"author": "kirocrew"`, the built-in's value; the
   catalog's publish step refuses a manifest-asserted reserved author, so
   attribution goes on the catalog row.
10. **Core still names the app.** `src/kiro_crew/apps/builtins/__init__.py:20`
    (`BUILTIN_NAMES`), `security_posture.py:1245-1251`,
    `security/paths_lists.py:392` (comment), `docs/apps.md:61`,
    `website/src/apps/builtinRegistry.ts`,
    `website/src/components/appstore/appManifest.ts`, the
    `apps.specBuilder.*` catalog keys, the dashboard's capture scripts
    (`website/capture/spec-*.tsx`, `website/scripts/capture-spec-builder*.mjs`),
    and the core ratchet rows that list the built-in's files
    (`test/test_lenient_read_rewrite_ratchet.py:88`,
    `test/test_transcript_derivation_seam.py:69`,
    `test/requires-real-symlinks.txt`, `website/src/i18n/countSingularForms.test.ts:64`,
    `website/src/test/hoverVariantPolicy.test.ts:127`,
    `website/src/test/RadioChipGroup.test.tsx:173`). They stay while the
    built-in ships and go when it does.
11. **Uninstall's purge does not reach this app's data.** `kirocrew app
    uninstall --purge-data` deletes only
    `<data home>/apps/spec-builder/data` (`apps/manager_uninstall.py:176-183`).
    Its state stays in `<data home>/workspace/spec-builder/`, the built-in's
    location, so an existing user's specs survive adoption, and a purge leaves
    it behind; the README says so and names the path to delete by hand. The
    decision record is in the data directory (gap 3), so a purge removes it.
    Moving the state into `ctx.data_dir` would lose an adopted user's data; the
    generic fix is an App Kit seam through which an app declares the data paths
    it owns outside `ctx.data_dir`, so a purge removes them too.

## Built-in fixes carried over after the port

Fixes kept landing in the built-in after the commit this was ported from, and an
adopted user runs this repository, not the built-in, so each one is carried here.
Up to Kiro Crew `main` `ec12d79877` (2026-11-30):

| Kiro Crew change | Here |
|---|---|
| kirodotdev/KiroCrew#44292: a hand-edited `settings.json` saved with a UTF-8 byte-order mark is read (the mark is dropped before the parse), and one saved as UTF-16 or UTF-32 reads as no settings with one warning naming the file and the re-save repair, instead of both reading silently as "no settings". The wheel copy calls the gateway's `user_json` helpers, which are private, so the two pure helpers are this app's own (`parsers._settings_encoding_problem`, `parsers._loads_settings_json`), pinned equal to the gateway's words by a test | `backend/parsers.py`, `backend/repository.py`, `tests/test_host_seams.py`, `tests/test_spec_builder_routes_coverage.py`, `tests/test_spec_builder_windows.py` |
| kirodotdev/KiroCrew#41587: a tag deleted while a worker teardown holds the slot out of the registry stays off the put-back slot. Here the teardown is the chat slot seam's `archive`: the gateway's own close registers the slot as a close in flight and owns the put-back, and a slot whose cancelled turn outlives its wait is never taken out of the registry at all, so a tag delete always reaches it. The app writes nothing to the registry | `backend/runtime.py`, `backend/orchestration/execution_state.py`, `tests/test_spec_builder_routes_coverage_workers.py`, `tests/test_routes_create.py` |
| kirodotdev/KiroCrew#37408, kirodotdev/KiroCrew#41597, kirodotdev/KiroCrew#44565 (tests only, for this app): credentials in their published formats, the sensitive-path gate answered inline in two load-flaky tests (`tests/routes_helpers._inline_sensitive_gate`), and URL queries built from a mapping so a `+` in the temporary folder reaches the handler | `tests/test_routes_egress.py`, `tests/test_routes_artifacts.py`, `tests/test_spec_builder_routes_coverage_workers.py`, `tests/test_spec_builder_routes_coverage_http.py`, `tests/test_spec_builder_routes_coverage_lifecycle.py`, `tests/test_routes_identity_pinning.py`, `tests/test_routes_paths.py` |
| Kiro Crew's `test/test_regex_anchor_contract.py` listed this app's backend while its copy shipped in the wheel: no module-level pattern carries an unescaped `$`, and the four request-path validators refuse a trailing newline | `tests/test_regex_anchor_contract.py` |

Up to Kiro Crew `main` `af94fac51f` (2026-11-14):

| Kiro Crew change | Here |
|---|---|
| kirodotdev/KiroCrew#31829: a delete whose transcript archive fails, and Create's recovery of a worker that outlives its cancel, put the slot back only while its key is still free, so a slot opened under that key since is kept | `backend/orchestration/execution_state.py` (the archive half was already here), `tests/test_routes_create.py`, `tests/test_spec_builder_routes_coverage_workers.py` |
| kirodotdev/KiroCrew#31799, kirodotdev/KiroCrew#23167: a message sent from the spec's chat keeps its collapsed pastes (the paste chips) and its `sendId` on the stored user row, queued or not, so the transcript folds each paste back into its chip and the chat matches an ambiguous send by identity; the id goes through the host's send-id check | `backend/orchestration/messages.py`, `backend/runtime.py`, `backend/_host.py`, `tests/test_routes_message_meta.py`, `tests/test_spec_builder_routes_coverage_lifecycle.py`, `tests/test_spec_builder_routes_coverage_workers.py` |
| kirodotdev/KiroCrew#33324: a decision answer the host's queue drain folded into one row with another is found by every folded id (`spec_decision_delivery_ids`), so the earlier answer is not dispatched a second time | `backend/orchestration/decision_outbox.py`, `tests/test_decision_outbox_merged_rows.py` |
| kirodotdev/KiroCrew#34740: a spec name, slot key or approved document hash that ends in a newline is refused instead of read as a second spelling of the same value | `backend/parsers.py`, `tests/test_trailing_newline.py` |
| kirodotdev/KiroCrew#36128: on a gateway without `ctx.chat_slots`, a note a restart left held on an idle spec slot is delivered above the next turn's row (the seam does it on a gateway that has one) | `backend/runtime.py`, `tests/test_spec_builder_routes_coverage_workers.py` |
| kirodotdev/KiroCrew#33589: the decision record an earlier release left under the data home's `trust/` is moved only as a regular file with one name, never through a link planted there, and with no earlier record an empty one is written at the new location, so a file planted at the old one later is never imported | `backend/decisions.py`, `backend/_host.py`, `tests/test_routes_decision_ledger.py` |
| kirodotdev/KiroCrew#31799, kirodotdev/KiroCrew#23167 (the page): the spec chat's send hands the embed's collapsed pastes and `sendId` to `POST /specs/<name>/message` as `meta`, and nothing else from it | `ui/src/api.ts`, `ui/src/components/ChatColumn.tsx`, `ui/src/components/SpecDetail.tsx`, `ui/src/kirocrew-sdk.d.ts`, `ui/tests/SpecBuilderSpecDetailCoverage.test.tsx` |
| kirodotdev/KiroCrew#33001, kirodotdev/KiroCrew#33808: every write button (Pause, Start building, approve, Send all, Run, Start, Save, Cancel and Delete in the remove dialog) keeps keyboard focus while its own request runs: it reads `aria-disabled` and ignores the press instead of turning natively disabled, and a structural reason it cannot be pressed stays native `disabled` | `ui/src/components/shared.tsx` (`Btn` `busy`), `ui/src/components/SpecDetail.tsx`, `ui/src/components/TaskList.tsx`, `ui/src/components/NewSpecView.tsx`, `ui/src/components/SettingsModal.tsx`, `ui/tests/SpecBuilderBusyFocus.test.tsx` and the cases added to five existing page tests |
| kirodotdev/KiroCrew#30091, kirodotdev/KiroCrew#31863, kirodotdev/KiroCrew#36019 (tests only, for this app) | `tests/test_repository_duplicate.py`, `tests/test_spec_builder_routes_coverage_workers.py`, `tests/test_routes_delete.py`, `backend/orchestration/decision_outbox.py` (a comment) |

The rest of kirodotdev/KiroCrew#30091 moves the built-in's cases of core tests into
the built-in's own suite; `tests/test_host_cases_ported.py` already carries them.
The suite's Kiro Crew test dependency is `ec12d79877` (App Kit level 23), a host
with every level-21 name this release uses.

## Releases

| Release | What it carries |
|---|---|
| `0.1.1` | Every built-in fix above, the chat slot seam (`ctx.chat_slots`) and the decision record in the manifest-declared read-only `trust/`, both feature-detected. It needs App Kit seam level 7 on the host that adopts it (`minAppSdkLevel` 7), and the wheel copy moves to `0.1.1` with the pin |
| `0.1.2` | kirodotdev/KiroCrew#37408: a gateway that masks only credential values inside a link leaves a URL that carries data out as written, so the settings model id (PUT and load) and `parsers._usable_name` now also ask the gateway's exfil scan (`_host.exfil_flagged`, `parsers._refuses`) and fail closed when the scan is missing or raises. Test fixtures use credentials in their published formats. Same `minAppSdkLevel` (7) |
| `0.1.3` | Every host surface is public: the backend reaches Kiro Crew only through the App Kit context and the backend SDK, the pre-`ctx.chat_slots` path is gone, and a gateway without a piece gets the app's 503 `host_unsupported` refusal and a denial row. The `git` audit rows are `api_access` rows (`spec-builder.git`) through `ctx.audit`. The page reads `GET /api/models` and `GET /api/recent-projects` itself (`=/api/models`, `=/api/recent-projects`, declared by the wheel copy too); the app's `GET /models` route and the browse `recents` field are gone. The built-in fixes up to Kiro Crew `ec12d79877` above. It needs App Kit seam level 21 (`minAppSdkLevel` 21), and the wheel copy moves to `0.1.3` with the pin |
| `0.1.4` | `minKiroCrewVersion` moves from 0.16.0 to 0.15.0. 0.1.3 named 0.16.0 because 0.15.0 was then at App Kit level 20; the 0.15.0 release line was later cut again from a newer Kiro Crew and is at level 35, so it has every level-21 name this release uses. On 0.15.0, 0.1.3 was refused both as an adoption pin (`host_too_old`) and as an install or update. No code change; same `minAppSdkLevel` (21) |
| `0.1.5` | The fixes merged since 0.1.4: a worktree beside a local branch named like the remote one (#14), tasks the Kiro IDE marks `[-]` or `[~]` (#19), a quick plan that goes from its requirements to the tasks (#21), a running build after a restart (#23), and the Enter that confirms an input method (#25). Same `minKiroCrewVersion` and `minAppSdkLevel` (21) |
| `0.1.6` | kirodotdev/KiroCrew#51128: the prompts put their paths in code spans, so the chat no longer shows `C:\my-project\.kiro` as `C:\my-project.kiro`. Same `minKiroCrewVersion` and `minAppSdkLevel` (21) |

## UI

The page is `ui/src/`, ported from `website/src/apps/spec-builder/` with the
same markup, class strings and behaviour. `npm run build` in `ui/` writes the
committed `ui/dist/index.mjs`; CI rebuilds it and fails on a difference. Every
request to this app's routes goes through the host's scoped client
(`useAppApi().raw`, handed to `setTransport` by the root), so a path outside
`permissions.api` is refused in the browser; the backend's `error` sentence and
`code` are read back out of the client's refusal. The embedded chat is the
SDK's `ChatEmbed`, which reads the same client and the host's slot-change
signal from the provider AppHost renders. The bundle imports only the seven
modules the dashboard provides; the level-1 names (`Select`, `guideCaution`)
are read off a namespace import with a fallback.

| Built-in | Here |
|---|---|
| `AppScopedApiProvider` with `allowedApiPaths: ['/api/chat']`, `useAppSlotPush('spec-builder')`, `react-router-dom`'s `useNavigate` (`SpecBuilderPage.tsx:12-22`, `:131-144`) | Nothing: AppHost renders `AppApiProvider` with the manifest's `permissions.api`, the app's slot push and navigation |
| `app-sdk/ChatEmbed` | `ChatEmbed` from `@kirocrew/app-sdk` |
| Plain same-origin `fetch` to `/api/apps/spec-builder` (`api.ts:174-195`) | The host's scoped client (`ui/src/api.ts`, `setTransport`) |
| `components/ui` `Btn`, `Input`, `SearchInput`, `EmptyState`; `MarkdownRenderer`, `Clickable`, `ErrorNotice`, `Modal`, `SegmentedControl` | The same components from `@kirocrew/app-sdk/ui` |
| `components/ui` `FilteredEmpty` | `ui/src/host/FilteredEmpty.tsx`, copied |
| `components/SimpleSelect` with `triggerFallback` | `Select` from `@kirocrew/app-sdk/ui` (a native `<select>` on an older host, `ui/src/hostSdk.ts`); a retained model pin the host no longer lists is kept as an option, so the control still shows it |
| `guide/trustRoot.guideCaution` | `guideCaution` from `@kirocrew/app-sdk/ui` (nothing on an older host) |
| `components/ui/dropdown-menu` (Radix) | `ui/src/host/Menu.tsx`: trigger, `role="menu"`, Escape and outside press close, arrow keys move |
| `framer-motion` pulse (`PULSE_MOTION`) | `ui/src/host/Pulse.tsx`: the same opacity loop through `Element.animate`; still under reduced motion |
| `tailwind-merge` | `ui/src/host/cn.ts`, a plain join (no caller passes a conflicting pair) |
| `hooks/usePointerDrag`, `hooks/useColumnResize`, `components/ResizeHandle`, `components/RadioChipGroup`, `utils/pathBasename`, `utils/selectionContainment`, `utils/thunkError.errMessage` | `ui/src/host/`, copied |
| `hooks/useIsMobile` | `ui/src/host/useIsMobile.ts`: the same breakpoint, without the dashboard's view transition and IDE-embed override |
| `utils/safeStorage.safeSetItem` | `ui/src/host/safeStorage.ts`: a non-fatal write (the dashboard's cache reclaim is the host's) |
| `hooks/useAvailableModels` | `ui/src/models.ts`, over the host's `GET /api/models`, read through the scoped client (`=/api/models`) |
| The folder picker's recent projects, which the built-in's backend added to the first browse response | the host's `GET /api/recent-projects`, read through the scoped client (`specApi.recentProjects`, `=/api/recent-projects`) |
| `hooks/useImeGuard`, `i18n/format.fmtNumber` | The same from `@kirocrew/app-sdk` |
| `i18n/format.fmtPercent` | `ui/src/format.ts`, the same over the SDK's `fmtNumber` |
| `i18n/t.i18nT` with `apps.specBuilder.*` keys | `t()` in `ui/src/i18n.ts` over `ui/i18n/<locale>.json` (all 12 dashboard locales): the subtree, plus the five shared keys the page reads (`apps.issueRadar.components.detailOverflowMenu.more_actions`, `components.ui.*`, `components.resizeHandle.drag_to_resize`) under the same paths. The archived section's label is the app's own `apps.specBuilder.components.specRail.archived`, as kirodotdev/KiroCrew#43922 made it in the wheel copy. Exact locale, then base language, then English |

## Tests

| Built-in test | Here | Change |
|---|---|---|
| The app's `tests/` (27 files) and `test/test_spec_builder_routes_coverage*.py` with their helpers | `tests/`, same names | Module paths are `backend.*` and `tests.*`. Registration goes through `tests/harness.py` (`mount`), which serves `register_routes(ctx)`'s records under `/api/apps/spec-builder` the way the registry does and points the context's chat slot seam at the test's application (`use_dashboard_state` for a hand-built state). `tests/conftest.py` pins the data home, isolates the security event log, provides the floor's own `MonkeyPatch` and binds the host's own `AppContext` built for a manifest that declares `chatSlots` (real scrubber, audit sink, owner gate and `ChatSlotSDK`). Kiro Crew (one pinned public commit) is a test dependency, so the chat slot seam, the chat runner behind it, AutoNudge, the sandbox and the security log are the real ones; a test stubs one at its own host module. The Windows gap list and the real-symlink list are the built-in suite's. |
| `test_routes.py::test_disabled_app_denies`, `TestRequireEnabled` | `test_registration_returns_relative_records_for_the_registry`, `TestRouteAdapter` | The registry, not the app, takes a disabled app's routes down. |
| `TestRegisterRoutes` (gate identity, HEAD twins) | the adapter identity; no HEAD twins | See above. (0.1.0 to 0.1.2 also served `GET /models`; 0.1.3 dropped it.) |
| `TestAudit` (API rows through `sel`) | API rows through `ctx.audit` | Caller `app:spec-builder`, operation `spec-builder.<verb>`. Since 0.1.3 the git rows are `api_access` rows too (`spec-builder.git`), and the cases read them there. |
| `TestSecurityModuleUnavailable` | the same two cases, on a host with no sensitive-path predicate and a context with no scrubber; plus a scrubber that raises | Redaction is the seam's. |
| `test_routes_paths.py::test_gateway_helpers_are_imported_at_module_scope` | same | No function imports `kiro_crew`, the one call-time lookup is the shim's import of the backend SDK, and every backend module binds the shim's own SDK objects at module scope. |
| `test_orchestration_composition_contract.py` | same | `_host` is the bottom layer; 18 route entry points. |
| Kiro Crew's `test/test_regex_anchor_contract.py` (this app's rows) | `tests/test_regex_anchor_contract.py` | The structural walk over the `backend` package and the four validators' accept and trailing-newline cases. |
| Spec Builder cases of `test/test_compaction_stop_declined_surfaces.py`, `test/test_session_directive_self_arm_provenance.py`, `test/test_chat_runner_mcp_sign_in_ask.py`, `test/test_pinned_staging_helper_contract.py`, `test/test_windows_extended_prefix_containment.py` | `tests/test_host_cases_ported.py` | The two that drove a real runner turn through Kiro Crew's runner fixtures check the same contract at the seam this app owns: the keyword arguments its dispatch hands the host's `_run_chat`. |
| (none) | `tests/test_host_seams.py`, `tests/test_no_host_imports.py`, `tests/test_chat_slot_seam.py`, `tests/test_manifest_contract.py` | Every fail-closed path above (the 503 `host_unsupported` refusals and their one denial row, the owner gate's, the stand-ins), the capability report, the data-home derivation; only the shim names `kiro_crew`, only the backend SDK, every name pinned and published at level 21 or earlier, and no later-level word in any non-test source; every slot operation through `ctx.chat_slots` with the arguments the app means; manifest parity (the two exact entries included), the host parser, the bundle's imports, the hooks loading through the gateway's module loader, no hardcoded model id, an adoptable tree. |
| `website/src/test/SpecBuilder*.test.tsx`, `specBuilder*.test.ts` (25 files) | `ui/tests/`, same names | Run by vitest with stand-ins for the host SDK (`ui/tests/stubs/`): the SDK components with the roles and labels the host renders, `MarkdownRenderer` over micromark (CommonMark), `ChatEmbed` as a marker. The router wrapper is gone (the page needs none); `ChatEmbed` and `Select` are mocked on the SDK and `hostSdk` modules. |
| Project-picker cases of `windowsProjectNameSites.test.tsx` and `windowsBasenameSites.test.tsx` | `ui/tests/SpecBuilderProjectPickerWindowsPaths.test.tsx` | Same cases, over this copy's `ProjectPicker` and `host/pathBasename`. |
| (none) | `ui/tests/externalSeams.test.tsx` | Catalog coverage and fallback, plural forms, the scoped transport and its error mapping, the model list, the older-host `Select` and caution marker, the pulse and menu stand-ins. |

Kiro Crew tests that use `spec-builder` only as a sample app name or slot key
(`test/test_chat_folder_icons.py`, `test/test_chat_folder_app_isolation.py`,
`test/test_mcp_dashboard_folders.py`, `website/src/test/appSlotPush.test.ts`
and the other slot-scoping tests) stay in Kiro Crew with a neutral fixture.

## What Kiro Crew keeps doing

The release that adds adoption still ships the built-in. A user's built-in
record moves onto this repository at the commit Kiro Crew pins, on the restart
after the tree is fetched and verified; a record that cannot move keeps running
the built-in copy, unchanged.

## Release handoff: one commit for both pins

The adoption pin and the catalog row must name the same commit, and that
commit must be the ported tree.

1. Call the full 40-hex SHA of this repository's `main` `C`
   (`git rev-parse HEAD`).
2. In the Kiro Crew release PR that adds adoption, run
   `python3 scripts/adoption_pin.py compute <this URL> C` and add the row it
   prints (commit, `treeSha256`, `archiveSha256`, `legacyNav`) to
   `src/kiro_crew/apps/adoption-pins.json`; then
   `python3 scripts/adoption_pin.py verify`. Until that row exists the release
   adopts nothing, and the catalog row must not switch.
3. The KiroCrewApps row for `spec-builder` switches to `"type": "git"`, this
   URL, `"ref": "C"`. Never a branch name or a placeholder.
4. Check that both files name the same `C`, and that GitHub serves it: in a
   fresh clone, `git fetch origin C` succeeds and `git cat-file -t C` prints
   `commit`.
5. The catalog PR stays a draft, labelled hold-for-release, until the Kiro Crew
   release that ships adoption and the App Kit level-1 seams is published.
