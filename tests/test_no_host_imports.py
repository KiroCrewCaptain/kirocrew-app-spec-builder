"""Only the host shim reaches Kiro Crew, and only through its public backend SDK.

The gateway's public surface for an app is the ``AppContext`` its hooks get (the
data directory, redaction, the audit log, the owner gate, the app's own chat slots)
and the public backend SDK package ``kiro_crew.apps.backend_sdk``. No backend module
but ``backend/_host.py`` names ``kiro_crew`` in any form, and the shim names no
module but the backend SDK, imported through ``importlib`` so a gateway without it
still loads the app (which then refuses, see ``tests/test_host_seams.py``). Every SDK
name it uses is in ``_host.HOST_NAMES``, the pinned host provides each, and each is
published at the App Kit level the app requires, never a later one: the adoption pin
tool counts every non-test source's whole-word use of a later name at that name's
level.
"""

from __future__ import annotations

import ast
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_ROOT = Path(__file__).resolve().parents[1]
BACKEND = APP_ROOT / "backend"
_SHIM = BACKEND / "_host.py"

#: Every non-test Python source the adoption pin tool scans (it skips ``tests/``,
#: ``test_*`` files and ``conftest.py``).
_NON_TEST_SOURCES = sorted(
    path
    for root in (BACKEND, APP_ROOT / "capture")
    for path in root.rglob("*.py")
    if "__pycache__" not in path.parts
    and not path.name.startswith("test_")
    and path.name != "conftest.py"
)

#: The context members a later App Kit level adds (the pin tool's ``_CONTEXT_SEAMS``
#: above the level this app requires).
_LATER_CONTEXT_SEAMS = ("skills_dir", "is_restricted_session", "refresh_agents")


def _host_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.split(".")[0] == "kiro_crew"]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module.split(".")[0] == "kiro_crew":
                found.append(node.module)
        elif isinstance(node, ast.Call):
            # importlib.import_module("kiro_crew...") / __import__("kiro_crew...")
            name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
            if name in {"import_module", "__import__"} and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    if arg.value.split(".")[0] == "kiro_crew":
                        found.append(arg.value)
    return found


def _host_strings(path: Path) -> set[str]:
    """String literals naming a ``kiro_crew`` module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.fullmatch(r"kiro_crew(\.[a-z_]+)*", node.value)
    }


def _sdk_name_calls(path: Path) -> list[str]:
    """The names handed to ``_sdk_name("<name>", ...)`` in *path*."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_sdk_name"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    ]


class TestNoHostImports(unittest.TestCase):
    def test_no_backend_module_but_the_shim_names_kiro_crew(self) -> None:
        files = sorted(BACKEND.rglob("*.py"))
        self.assertTrue(files, "no backend modules found")
        for path in files:
            if path == _SHIM:
                continue
            with self.subTest(module=path.relative_to(APP_ROOT).as_posix()):
                self.assertEqual(_host_imports(path), [])
                self.assertNotIn("kiro_crew", path.read_text(encoding="utf-8"))

    def test_the_shim_names_only_the_backend_sdk(self) -> None:
        from backend import _host

        self.assertEqual(_host.BACKEND_SDK, "kiro_crew.apps.backend_sdk")
        self.assertEqual(_host_strings(_SHIM), {_host.BACKEND_SDK})
        # No import statement names the host: the one import is importlib's, of the
        # backend SDK, so a gateway without it still loads this module.
        tree = ast.parse(_SHIM.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                self.assertFalse(any(n.split(".")[0] == "kiro_crew" for n in names), names)
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and getattr(node.func, "attr", getattr(node.func, "id", None)) == "import_module"
        ]
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0].args[0], ast.Name)
        self.assertEqual(calls[0].args[0].id, "BACKEND_SDK")

    def test_every_sdk_name_bound_is_listed_and_every_listed_name_is_bound(self) -> None:
        from backend import _host

        bound = _sdk_name_calls(_SHIM)
        self.assertTrue(bound, "no SDK bindings found; the scan is broken")
        self.assertEqual(sorted(bound), sorted(_host.HOST_NAMES))
        self.assertEqual(len(set(_host.HOST_NAMES)), len(_host.HOST_NAMES))

    def test_the_pinned_host_provides_every_name(self) -> None:
        """The Kiro Crew commit the suite is pinned to provides the SDK at the level."""
        from backend import _host

        self.assertEqual(_host.missing(), [])
        import kiro_crew.apps.backend_sdk as sdk

        for name in _host.HOST_NAMES:
            with self.subTest(name=name):
                self.assertIs(getattr(_host, name), getattr(sdk, name))

    def test_every_name_is_published_at_the_required_level(self) -> None:
        """A name a later level publishes would make the pin ask a host newer than 21."""
        from backend import _host
        from kiro_crew.apps import backend_sdk

        self.assertEqual(_host.REQUIRED_SDK_LEVEL, 21)
        for name in _host.HOST_NAMES:
            with self.subTest(name=name):
                level = backend_sdk._EXPORT_LEVELS.get(name, backend_sdk.BACKEND_SDK_LEVEL)
                self.assertLessEqual(level, _host.REQUIRED_SDK_LEVEL)

    def test_no_non_test_source_names_a_later_level_sdk_name(self) -> None:
        """The pin tool counts each SDK name as a WHOLE WORD in every non-test source
        once any file names the package, comments and docstrings included, at that
        name's level. A later-level word anywhere would raise the pin above 21."""
        from backend import _host
        from kiro_crew.apps import backend_sdk

        later = sorted(
            name
            for name, level in {
                **backend_sdk._EXPORT_LEVELS,
                **backend_sdk._KEYWORD_LEVELS,
            }.items()
            if level > _host.REQUIRED_SDK_LEVEL
        )
        self.assertTrue(later, "the pinned SDK publishes nothing later; the scan proves nothing")
        words = re.compile(r"\b(" + "|".join(map(re.escape, [*later, *_LATER_CONTEXT_SEAMS])) + r")\b")
        self.assertTrue(_NON_TEST_SOURCES)
        for path in _NON_TEST_SOURCES:
            with self.subTest(path=path.relative_to(APP_ROOT).as_posix()):
                self.assertEqual(words.findall(path.read_text(encoding="utf-8")), [])

    def test_a_backend_sdk_below_the_level_counts_as_missing(self) -> None:
        """A gateway whose backend SDK is older than the names used is refused, not half-used."""
        from backend import _host

        names = {name: object() for name in _host.HOST_NAMES}
        older = SimpleNamespace(SDK_LEVEL=_host.REQUIRED_SDK_LEVEL - 1, **names)
        with (
            mock.patch.object(_host, "HOST_GAPS", []),
            mock.patch.object(_host.importlib, "import_module", lambda name: older),
        ):
            self.assertIsNone(_host._load_sdk())
            self.assertEqual(
                _host.missing(),
                [
                    f"kiro_crew.apps.backend_sdk at App Kit level {_host.REQUIRED_SDK_LEVEL} "
                    f"(it has {_host.REQUIRED_SDK_LEVEL - 1})"
                ],
            )

    def test_a_backend_sdk_name_the_host_lacks_is_named(self) -> None:
        from backend import _host

        names = {name: object() for name in _host.HOST_NAMES}
        del names["run_sandboxed_async"]
        host = SimpleNamespace(SDK_LEVEL=_host.REQUIRED_SDK_LEVEL, **names)
        with (
            mock.patch.object(_host, "HOST_GAPS", []),
            mock.patch.object(_host.importlib, "import_module", lambda name: host),
        ):
            self.assertIs(_host._load_sdk(), host)
            self.assertEqual(_host.missing(), ["kiro_crew.apps.backend_sdk.run_sandboxed_async"])

    def test_a_host_without_the_package_is_named(self) -> None:
        from backend import _host

        def _absent(name):
            raise ModuleNotFoundError(name)

        with (
            mock.patch.object(_host, "HOST_GAPS", []),
            mock.patch.object(_host.importlib, "import_module", _absent),
        ):
            self.assertIsNone(_host._load_sdk())
            self.assertEqual(_host.missing(), ["kiro_crew.apps.backend_sdk"])

    def test_the_scan_sees_each_import_form(self) -> None:
        """The detector itself: every spelling it must catch is caught."""
        source = (
            "import kiro_crew\n"
            "import kiro_crew.apps as a\n"
            "from kiro_crew.executors import run_in_embed_pool\n"
            "import importlib\n"
            "importlib.import_module('kiro_crew.embeddings')\n"
            "__import__('kiro_crew')\n"
            "from . import kiro_crew_like\n"
            "import kiro_crewish\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probe.py"
            path.write_text(source, encoding="utf-8")
            self.assertEqual(
                _host_imports(path),
                [
                    "kiro_crew",
                    "kiro_crew.apps",
                    "kiro_crew.executors",
                    "kiro_crew.embeddings",
                    "kiro_crew",
                ],
            )


if __name__ == "__main__":
    unittest.main()
