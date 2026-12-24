"""Per-criterion evidence: which tasks, tests and checks back each requirement.

The unit is one acceptance criterion in ``requirements.md`` (``1.2`` is the second
criterion of requirement 1). Three kinds of evidence attach to it:

- execution: derived from ``tasks.md`` (``_Requirements: 1.2_`` refs plus checkboxes),
  so it needs no agent and cannot drift from the file the IDE and CLI read;
- tests and validation: written by the agent into ``.spec-evidence.json`` after it
  runs the test generation tool and a high-level check of the criterion.

The agent-written ledger is untrusted. It is projected onto a fixed shape here, and
an entry whose recorded criterion text no longer matches the document is stale.
"""

from __future__ import annotations

import re
from typing import Any

from .parsers import _TASK_LINE_RE, _clean_str, _redact

EVIDENCE_FILE = ".spec-evidence.json"

_MAX_CRITERIA = 200
_MAX_TESTS = 20
_MAX_TEXT = 400

_REQ_HEADING_RE = re.compile(
    r"^#{2,4}[ \t]+(?:Requirement[ \t]+)?(\d+)\b[.:)]?[ \t]*(.*)\Z", re.IGNORECASE
)
_REQ_ITEM_RE = re.compile(r"^(\d+)[.)][ \t]+(.*)\Z")
_LIST_ITEM_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+(.*)\Z")
_EXPLICIT_ID_RE = re.compile(r"^\**(\d+\.\d+)\**[.:)]?[ \t]+(.*)\Z")
_EARS_RE = re.compile(r"\b(?:SHALL|WHEN|WHILE|IF|WHERE|MUST)\b")
_REFS_RE = re.compile(r"_?Requirements?:[ \t]*([0-9][0-9., \t]*)_?", re.IGNORECASE)
_HEADING_RE = re.compile(r"^#{1,6}[ \t]")

_TEST_STATUSES = ("pass", "fail")
_VERDICTS = ("pass", "partial", "fail")


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[*_`]", "", text).split()).lower()


def parse_criteria(text: str) -> list[dict]:
    """Acceptance criteria in document order, each with a stable ``id``.

    A requirement starts at a ``## Requirement N`` style heading, or at a top-level
    ``N.`` item when the document numbers requirements as a list. Criteria are the
    list items inside it that read as EARS statements (WHEN/IF/SHALL...), or that
    carry an explicit ``N.M`` id.
    """
    lines = (text or "").splitlines()
    by_heading = any(_REQ_HEADING_RE.match(line) for line in lines)
    criteria: list[dict] = []
    req_id: str | None = None
    req_title = ""
    count = 0
    in_fence = in_ac = False
    for raw in lines:
        line = raw.rstrip()
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence or not line.strip():
            continue
        heading = _REQ_HEADING_RE.match(line)
        top_item = None if by_heading else _REQ_ITEM_RE.match(line)
        if heading or (top_item and not _EARS_RE.search(top_item.group(2))):
            match = heading or top_item
            assert match is not None
            req_id, req_title, count = match.group(1), match.group(2).strip(" *#:"), 0
            in_ac = False
            continue
        if _HEADING_RE.match(line) or line.lstrip().startswith("**"):
            in_ac = "acceptance criteria" in line.lower()
            continue
        item = _LIST_ITEM_RE.match(line)
        if not item or req_id is None:
            continue
        body = item.group(1).strip()
        explicit = _EXPLICIT_ID_RE.match(body)
        if explicit:
            cid, body = explicit.group(1), explicit.group(2).strip()
        elif in_ac or _EARS_RE.search(body):
            count += 1
            cid = f"{req_id}.{count}"
        else:
            continue
        criteria.append(
            {
                "id": cid,
                "requirement": req_id,
                "requirement_title": _redact(req_title)[:_MAX_TEXT],
                "text": _redact(body)[:_MAX_TEXT],
                "_norm": _norm(body),
            }
        )
        if len(criteria) >= _MAX_CRITERIA:
            break
    return criteria


def parse_task_refs(text: str) -> list[dict]:
    """Tasks with the criterion ids they reference, in ``_parse_tasks`` order.

    A ref line belongs to the nearest task line above it. A ref on a parent task
    counts for its sub-tasks too only through the parent itself; the parent is
    done when its own box is checked.
    """
    tasks: list[dict] = []
    in_fence = False
    for raw in (text or "").splitlines():
        if raw.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        task = _TASK_LINE_RE.match(raw)
        if task and (task.group(2) or "").strip():
            body = task.group(2).strip()
            refs = _refs(body)
            label = _REFS_RE.sub("", body).strip()
            tasks.append(
                {
                    "index": len(tasks),
                    "text": _redact(label)[:_MAX_TEXT],
                    "done": task.group(1).strip().lower() == "x",
                    "refs": refs,
                }
            )
            continue
        if tasks:
            for ref in _refs(raw):
                if ref not in tasks[-1]["refs"]:
                    tasks[-1]["refs"].append(ref)
    return tasks


def _refs(text: str) -> list[str]:
    out: list[str] = []
    for match in _REFS_RE.finditer(text):
        for part in re.split(r"[,\s]+", match.group(1)):
            part = part.strip(" .")
            if re.fullmatch(r"\d+(?:\.\d+)?", part) and part not in out:
                out.append(part)
    return out


def _normalize_entry(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    tests: list[dict] = []
    for t in raw.get("tests") or []:
        if not isinstance(t, dict):
            continue
        status = _clean_str(t.get("status")).lower()
        tests.append(
            {
                "file": _redact(_clean_str(t.get("file")))[:_MAX_TEXT],
                "name": _redact(_clean_str(t.get("name")))[:_MAX_TEXT],
                "status": status if status in _TEST_STATUSES else "unknown",
                "generated": t.get("generated") is True,
            }
        )
        if len(tests) >= _MAX_TESTS:
            break
    validation = None
    v = raw.get("validation")
    if isinstance(v, dict):
        verdict = _clean_str(v.get("verdict")).lower()
        if verdict in _VERDICTS:
            validation = {
                "verdict": verdict,
                "reason": _redact(_clean_str(v.get("reason")))[:_MAX_TEXT],
            }
    return {
        "criterion": _clean_str(raw.get("criterion")),
        "tests": tests,
        "validation": validation,
        "commit": _redact(_clean_str(raw.get("commit")))[:40],
        "at": _redact(_clean_str(raw.get("at")))[:40],
    }


def normalize_ledger(raw: Any) -> dict:
    """Project the agent-written ledger onto ``{criteria: {id: entry}, coverage}``."""
    out: dict = {"criteria": {}, "coverage": None}
    if not isinstance(raw, dict):
        return out
    crits = raw.get("criteria")
    if isinstance(crits, dict):
        for cid, entry in list(crits.items())[:_MAX_CRITERIA]:
            if not isinstance(cid, str) or not re.fullmatch(r"\d+\.\d+", cid):
                continue
            norm = _normalize_entry(entry)
            if norm is not None:
                out["criteria"][cid] = norm
    cov = raw.get("coverage")
    if isinstance(cov, dict):
        def _pct(key: str) -> float | None:
            val = cov.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= val <= 100:
                return round(float(val), 1)
            return None

        out["coverage"] = {
            "before": _pct("before"),
            "after": _pct("after"),
            "verdict": _redact(_clean_str(cov.get("verdict")))[:40],
        }
    return out


def _execution(cid: str, tasks: list[dict]) -> dict:
    linked = [t for t in tasks if cid in t["refs"] or cid.split(".")[0] in t["refs"]]
    done = sum(1 for t in linked if t["done"])
    if not linked:
        status = "unplanned"
    elif done == len(linked):
        status = "done"
    elif done:
        status = "partial"
    else:
        status = "todo"
    return {
        "status": status,
        "done": done,
        "total": len(linked),
        "tasks": [{"index": t["index"], "text": t["text"], "done": t["done"]} for t in linked],
    }


def _overall(execution: dict, entry: dict | None, stale: bool) -> str:
    tests = entry["tests"] if entry else []
    verdict = (entry or {}).get("validation") or {}
    verdict = verdict.get("verdict") if isinstance(verdict, dict) else None
    if stale:
        return "stale"
    if any(t["status"] == "fail" for t in tests) or verdict == "fail":
        return "failing"
    tests_pass = bool(tests) and all(t["status"] == "pass" for t in tests)
    if execution["status"] == "done" and tests_pass and verdict == "pass":
        return "verified"
    if execution["status"] == "unplanned" and not entry:
        return "unplanned"
    if execution["status"] in ("done", "partial") or entry:
        return "in_progress"
    return "todo"


def build_evidence(requirements_text: str, tasks_text: str, ledger_raw: Any) -> dict:
    """Join criteria, task refs and the ledger into one per-criterion view."""
    criteria = parse_criteria(requirements_text)
    tasks = parse_task_refs(tasks_text)
    ledger = normalize_ledger(ledger_raw)
    rows: list[dict] = []
    for c in criteria:
        entry = ledger["criteria"].get(c["id"])
        stale = bool(entry and entry["criterion"] and _norm(entry["criterion"]) != c["_norm"])
        execution = _execution(c["id"], tasks)
        rows.append(
            {
                "id": c["id"],
                "requirement": c["requirement"],
                "requirement_title": c["requirement_title"],
                "text": c["text"],
                "execution": execution,
                "tests": entry["tests"] if entry else [],
                "validation": entry["validation"] if entry else None,
                "commit": entry["commit"] if entry else "",
                "at": entry["at"] if entry else "",
                "stale": stale,
                "status": _overall(execution, entry, stale),
            }
        )
    known = {c["id"] for c in criteria} | {c["requirement"] for c in criteria}
    unknown_refs = sorted({r for t in tasks for r in t["refs"] if r not in known})
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {
        "criteria": rows,
        "summary": {"total": len(rows), **counts},
        "coverage": ledger["coverage"],
        "unknown_refs": unknown_refs[:50],
        "untraced_tasks": [
            {"index": t["index"], "text": t["text"]} for t in tasks if not t["refs"]
        ][:50],
    }


def evidence_prompt(
    name: str,
    spec_dir: str,
    working_dir: str,
    test_gen: str | None,
    only: list[str] | None = None,
) -> str:
    """One agent turn that collects tests and a validation verdict per criterion."""
    scope = (
        f"Only these criteria: {', '.join(only)}."
        if only
        else "Every criterion whose linked tasks are checked off in tasks.md."
    )
    if test_gen:
        tool = (
            f"Test generation tool: `{test_gen}`.\n"
            f"  1. Run `{test_gen} coverage {working_dir} --json` and note the total.\n"
            f"  2. Run `{test_gen} plan {working_dir}` for the uncovered lines in the "
            f"files the criterion's tasks changed, and write tests for the ones that "
            f"implement the criterion.\n"
            f"  3. After writing tests, run `{test_gen} review {working_dir} --json` and "
            f"record its coverage before/after and verdict under `coverage`."
        )
    else:
        tool = (
            "No test generation tool is installed: write the tests yourself with the "
            "project's own framework and record no `coverage`."
        )
    return (
        f"EVIDENCE PASS for spec '{name}'. Do not change product code. For each acceptance "
        f"criterion in {spec_dir}/requirements.md (ids: requirement N, criterion M -> "
        f"`N.M`, as listed in order under each requirement), collect evidence that the code "
        f"in {working_dir} meets it. {scope}\n\n"
        f"For each criterion:\n"
        f"- Find existing tests that check it, or generate new ones. Put the criterion id "
        f"in each new test's name or a comment as `[req N.M]` so it can be traced later.\n"
        f"- Run those tests and record pass/fail for each.\n"
        f"- Do a high-level validation: read the criterion and the code that implements it "
        f"and give a verdict `pass`, `partial` or `fail` with one sentence of reason. A "
        f"criterion that tests cannot check (performance, UX) gets validation only.\n\n"
        f"{tool}\n\n"
        f"Write the results to {spec_dir}/{EVIDENCE_FILE}, merging with what is already "
        f"there. Shape:\n"
        f'  {{"criteria": {{"1.1": {{"criterion": "<the criterion text, copied exactly>", '
        f'"tests": [{{"file": "<path relative to the project>", "name": "<test name>", '
        f'"status": "pass|fail", "generated": true}}], '
        f'"validation": {{"verdict": "pass|partial|fail", "reason": "<one sentence>"}}, '
        f'"commit": "<git rev-parse --short HEAD>", "at": "<ISO time>"}}}}, '
        f'"coverage": {{"before": 42.4, "after": 88.0, "verdict": "good"}}}}\n'
        f"This file is app plumbing: never list it as a deliverable. When done, STOP and "
        f"summarize in a short table: criterion, tests, verdict."
    )


def task_evidence_suffix(spec_dir: str, refs: list[str]) -> str:
    """Appended to a single-task run so the task leaves evidence for what it touched."""
    if not refs:
        return ""
    return (
        f"\n\nAfter the task is done, record evidence for criteria {', '.join(refs)} in "
        f"{spec_dir}/{EVIDENCE_FILE} (shape: criteria.<id> with criterion text, tests with "
        f"pass/fail, validation verdict pass|partial|fail with a reason, commit, at). Tag "
        f"any test you add with `[req N.M]`."
    )
