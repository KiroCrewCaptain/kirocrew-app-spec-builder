"""A prompt's paths read the same in the chat as in the text the agent gets.

The chat renders a prompt as markdown. A Windows path puts a backslash before
``.kiro``, and markdown takes that pair as an escaped dot, so an unquoted
``C:\\my-project\\.kiro`` was shown as ``C:\\my-project.kiro``.
"""

from __future__ import annotations

from pathlib import PureWindowsPath

import pytest
from markdown_it import MarkdownIt

from tests.routes_facade import routes

_PROMPTS = {
    "seed": lambda spec, wd: routes._seed_prompt("feature", "demo", spec, wd, "an idea"),
    "task": lambda spec, wd: routes._task_prompt("demo", spec, wd, "do it", 0),
    "execution": lambda spec, wd: routes._exec_prompt("demo", spec, wd),
    "duplicate": lambda spec, wd: routes._duplicate_prompt("demo", "source", spec),
}


def _rendered_text(markdown: str) -> str:
    """The text a reader sees: every text and code token, markup removed."""
    out: list[str] = []
    for token in MarkdownIt("commonmark").parse(markdown):
        for child in token.children or [token]:
            out.append("\n" if child.type == "softbreak" else child.content)
    return "".join(out)


@pytest.mark.parametrize("project", ["C:\\my-project", "C:\\.work\\_app"])
@pytest.mark.parametrize("kind", sorted(_PROMPTS))
def test_a_windows_path_keeps_its_separators_in_the_rendered_prompt(kind, project):
    working_dir = PureWindowsPath(project)
    spec_dir = working_dir / ".kiro" / "specs" / "demo"
    prompt = _PROMPTS[kind](spec_dir, str(working_dir))
    shown = _rendered_text(prompt)

    for path in (str(spec_dir), str(working_dir)):
        assert shown.count(path) == prompt.count(path)
    assert str(spec_dir) in shown
