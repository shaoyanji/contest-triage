"""Shared test configuration.

The engine has two extraction backends: tree-sitter grammars, and a regex
fallback for machines without them. Most of the suite exercises structure the
regexes cannot recover — modifier resolution, inheritance, storage layout,
function visibility — so those tests only mean anything on the tree-sitter
path.

Rather than weaken the assertions or let the fallback job fail, tests that
genuinely require a grammar are marked ``requires_tree_sitter`` and skip
cleanly when it is absent. The fallback job then proves what it should prove:
that the tool still runs, still extracts guards, and still produces a report,
just with less structure.

Apply the marker with ``@pytest.mark.requires_tree_sitter`` on a class or a
function.
"""

from __future__ import annotations

import pytest

from contest_triage.parser import tree_sitter_available

TREE_SITTER = tree_sitter_available()

requires_tree_sitter = pytest.mark.skipif(
    not TREE_SITTER,
    reason="needs a tree-sitter grammar; the regex fallback cannot recover this structure",
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "requires_tree_sitter: test needs a tree-sitter grammar, skipped on the regex fallback path",
    )
