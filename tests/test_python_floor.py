"""The Python floor shared across the BigFix tools.

Dependencies have started to need 3.11.5: every soupsieve release with the
fixes for its advisories does, for one. A bare ``>=3.11`` floor makes uv keep
an older, vulnerable release for 3.11.0-3.11.4, so the floor is 3.11.5, as in
bigfix-remote-client-relevance and the other tools.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_requires_python_is_3_11_5() -> None:
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)["project"]
    assert project["requires-python"] == ">=3.11.5"
