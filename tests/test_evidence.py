"""Per-criterion evidence: parsing criteria and task refs, and joining the ledger."""

from backend.evidence import (
    build_evidence,
    evidence_prompt,
    normalize_ledger,
    parse_criteria,
    parse_task_refs,
    task_evidence_suffix,
)

REQS_HEADINGS = """# Requirements

## Introduction
Hold reminders.

### Requirement 1: Reminder email

**User Story:** As a member, I want a reminder, so that I collect my hold.

#### Acceptance Criteria

1. WHEN a hold is two days from expiry THE SYSTEM SHALL send one email.
2. IF the member has no email THEN THE SYSTEM SHALL skip the reminder.

### Requirement 2: Settings

#### Acceptance Criteria

1. The lead time is a constant of two days.

```
- WHEN this is in a fence THE SYSTEM SHALL be ignored
```
"""

REQS_LIST = """# Goal

1. **Reminder email**
   As a member, I want a reminder.
   - WHEN a hold is close to expiry THE SYSTEM SHALL email the member.
   - 1.5 An explicit id wins.
2. Settings
   - THE SYSTEM SHALL read the lead time from config.
"""

TASKS = """# Tasks

- [x] 1. Add the reminder job
  - _Requirements: 1.1, 1.2_
- [ ] 2. Skip members with no email _Requirements: 1.2_
- [ ] 3. Wire settings
  - _Requirements: 2_
- [ ] 4. Refactor logging
- [ ] 5. Ghost ref
  - _Requirements: 9.9_
"""


def test_parse_criteria_heading_style():
    crits = parse_criteria(REQS_HEADINGS)
    assert [c["id"] for c in crits] == ["1.1", "1.2", "2.1"]
    assert crits[0]["requirement_title"] == "Reminder email"
    assert crits[2]["text"].startswith("The lead time")


def test_parse_criteria_list_style_and_explicit_id():
    crits = parse_criteria(REQS_LIST)
    assert [c["id"] for c in crits] == ["1.1", "1.5", "2.1"]
    assert crits[1]["text"] == "An explicit id wins."


def test_parse_task_refs():
    tasks = parse_task_refs(TASKS)
    assert [t["refs"] for t in tasks] == [["1.1", "1.2"], ["1.2"], ["2"], [], ["9.9"]]
    assert tasks[1]["text"] == "2. Skip members with no email"
    assert tasks[0]["done"] is True


def test_build_evidence_statuses():
    ledger = {
        "criteria": {
            "1.1": {
                "criterion": "WHEN a hold is two days from expiry THE SYSTEM SHALL send one email.",
                "tests": [{"file": "tests/test_r.py", "name": "test_send [req 1.1]", "status": "pass"}],
                "validation": {"verdict": "pass", "reason": "job sends once"},
                "commit": "abc1234",
            },
            "1.2": {
                "criterion": "an older wording of the criterion",
                "tests": [{"file": "t.py", "name": "x", "status": "pass"}],
                "validation": {"verdict": "pass", "reason": "ok"},
            },
            "2.1": {
                "criterion": "The lead time is a constant of two days.",
                "tests": [{"file": "t.py", "name": "y", "status": "fail"}],
            },
        },
        "coverage": {"before": 40, "after": 81.25, "verdict": "good"},
    }
    ev = build_evidence(REQS_HEADINGS, TASKS, ledger)
    by_id = {r["id"]: r for r in ev["criteria"]}
    assert by_id["1.1"]["status"] == "verified"
    assert by_id["1.1"]["execution"]["status"] == "done"
    assert by_id["1.2"]["status"] == "stale"
    assert by_id["1.2"]["execution"] == {
        "status": "partial",
        "done": 1,
        "total": 2,
        "tasks": [
            {"index": 0, "text": "1. Add the reminder job", "done": True},
            {"index": 1, "text": "2. Skip members with no email", "done": False},
        ],
    }
    assert by_id["2.1"]["status"] == "failing"
    assert by_id["2.1"]["execution"]["status"] == "todo"
    assert ev["summary"] == {"total": 3, "verified": 1, "stale": 1, "failing": 1}
    assert ev["coverage"] == {"before": 40.0, "after": 81.2, "verdict": "good"}
    assert ev["unknown_refs"] == ["9.9"]
    assert ev["untraced_tasks"] == [{"index": 3, "text": "4. Refactor logging"}]


def test_build_evidence_without_ledger():
    ev = build_evidence(REQS_HEADINGS, "", None)
    assert {r["status"] for r in ev["criteria"]} == {"unplanned"}


def test_normalize_ledger_drops_bad_shapes():
    out = normalize_ledger(
        {
            "criteria": {
                "bad": {},
                "1.1": {
                    "tests": ["x", {"status": "weird", "file": "f"}],
                    "validation": {"verdict": "maybe"},
                },
            },
            "coverage": {"before": 200, "after": True},
        }
    )
    assert list(out["criteria"]) == ["1.1"]
    assert out["criteria"]["1.1"]["tests"][0]["status"] == "unknown"
    assert out["criteria"]["1.1"]["validation"] is None
    assert out["coverage"] == {"before": None, "after": None, "verdict": ""}
    assert normalize_ledger("nope") == {"criteria": {}, "coverage": None}


def test_prompts():
    p = evidence_prompt("s", "/p/.kiro/specs/s", "/p", "kiro-test-gen", ["1.2"])
    assert "kiro-test-gen coverage /p --json" in p
    assert "Only these criteria: 1.2." in p
    assert ".spec-evidence.json" in p
    assert "No test generation tool" in evidence_prompt("s", "/d", "/p", None)
    assert task_evidence_suffix("/d", []) == ""
    assert "1.1, 1.2" in task_evidence_suffix("/d", ["1.1", "1.2"])
