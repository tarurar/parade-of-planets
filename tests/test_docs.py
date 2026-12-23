"""Usage instructions never pass private entries on the command line."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = ["README.md", "mise.toml"]
OBSOLETE = [
    "--constant",
    "--constellation",
    "--body",
    "--phase",
    "--epoch",
    "--cycle",
    "--format",
    "--ephemeris",
    "--no-color",
    "hex key",
    "my-gravitational-constant",
]
OBSERVATION = re.compile(r"parade (?:observe|interpret|chart|read)\b[^\n\"`#]*")


@pytest.mark.parametrize("document", DOCUMENTS)
def test_no_obsolete_option_or_example(document):
    text = (ROOT / document).read_text().lower()

    assert [phrase for phrase in OBSOLETE if phrase in text] == []


@pytest.mark.parametrize("document", DOCUMENTS)
def test_observation_commands_appear_without_arguments(document):
    text = (ROOT / document).read_text()

    invocations = {invocation.strip() for invocation in OBSERVATION.findall(text)}

    assert invocations == {"parade observe", "parade interpret", "parade chart", "parade read"}
