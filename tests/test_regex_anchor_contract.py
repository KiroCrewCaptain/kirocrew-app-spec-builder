r"""Contract: the backend's request-path validators reject trailing newlines.

Python's ``$`` regex anchor matches immediately BEFORE a trailing newline, so a
``$``-anchored pattern used with ``.match`` accepts its own valid input with a
``"\n"`` suffix. For a validator on the request path -- a spec name that becomes a
directory and a session file name, a slot key, a document hash -- that admits a
value the pattern's author never meant to accept. The fix for the class is
anchoring at ``\Z``, which matches only at the true end of the string.

Carried from Kiro Crew's ``test/test_regex_anchor_contract.py``, which listed this
app while its copy shipped in the wheel. Two halves:

* **Behaviorally** -- every registered validator accepts a known valid input and
  rejects the same input with ``"\n"`` appended (``test_trailing_newline.py``
  pins the same refusals through the four validators' callers).
* **Structurally** -- no module-level compiled pattern in any module of the
  ``backend`` package carries an unescaped ``$`` (``re.MULTILINE`` patterns are
  exempt: per-line anchoring is the point of that flag). Modules are discovered
  by walking the package, so a validator added anywhere in it is covered without
  editing this file.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
from types import ModuleType

import pytest

import backend
from backend import parsers

#: (pattern, canonical valid input) for every request-path validator.
_VALIDATORS = (
    pytest.param(parsers._NAME_RE, "my-spec_1", id="spec-builder-spec-name"),
    pytest.param(parsers._SLOT_KEY_RE, "spec-builder-my-spec_1", id="spec-builder-slot-key"),
    pytest.param(parsers._SLOT_SUFFIX_RE, "0123abcd", id="spec-builder-slot-suffix"),
    pytest.param(parsers._SHA256_RE, "0" * 64, id="spec-builder-sha256"),
)

#: A ``$`` that is a real anchor: preceded by an EVEN number of backslashes
#: (``\$`` is a literal dollar; ``\\$`` is an escaped backslash then an anchor).
#: Deliberately a heuristic: a literal ``$`` inside a character class is flagged
#: too, which fails loud with a clear message.
_UNESCAPED_DOLLAR = re.compile(r"(?<!\\)(?:\\\\)*\$")


def _package_modules(package: ModuleType) -> list[ModuleType]:
    """Every module inside *package*, recursively, imported."""
    return [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(package.__path__, prefix=f"{package.__name__}.")
    ]


class TestTrailingNewlineContract:
    @pytest.mark.parametrize("pattern,valid", _VALIDATORS)
    def test_valid_input_is_accepted(self, pattern: re.Pattern[str], valid: str) -> None:
        """Tightening the anchor must not break the accept case."""
        assert pattern.match(valid) is not None

    @pytest.mark.parametrize("pattern,valid", _VALIDATORS)
    def test_valid_input_plus_newline_is_rejected(
        self, pattern: re.Pattern[str], valid: str
    ) -> None:
        assert (
            pattern.match(valid + "\n") is None
        ), f"{pattern.pattern!r} accepts a trailing newline -- anchor with \\Z, not $"

    def test_no_backend_pattern_is_dollar_anchored(self) -> None:
        """The structural half: a ``$``-anchored pattern anywhere in the backend fails
        here even before it has a behavioral entry."""
        offenders = [
            f"{module.__name__}.{name}"
            for module in _package_modules(backend)
            for name, value in sorted(vars(module).items())
            if isinstance(value, re.Pattern)
            and isinstance(value.pattern, str)
            and not value.flags & re.MULTILINE
            and _UNESCAPED_DOLLAR.search(value.pattern)
        ]
        assert not offenders, (
            "request-path validators must anchor with \\Z, not $ (Python's $ "
            f"matches before a trailing newline): {offenders}"
        )

    def test_walk_sees_the_known_validators(self) -> None:
        """Guards the walk itself: if package discovery silently breaks (an import
        error path, a renamed package), the structural test would pass vacuously --
        so assert the walk still reaches the validator module and the subpackage."""
        walked = {m.__name__ for m in _package_modules(backend)}
        assert parsers.__name__ in walked
        assert "backend.orchestration.messages" in walked
        assert "backend._host" in walked
