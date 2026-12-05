"""Shared pytest markers.

This lives in its own module rather than in ``conftest.py`` on purpose. pytest
imports every conftest file under the top-level module name ``conftest``, so
``apps/conftest.py`` and ``tests/conftest.py`` collide in ``sys.modules`` and
whichever loads last wins. Importing ``requires_tree_sitter`` from a conftest
therefore resolves to the wrong file depending on collection order.

A plain module has no such problem.
"""

from __future__ import annotations

import pytest

from contest_triage.parser import tree_sitter_available

TREE_SITTER = tree_sitter_available()

requires_tree_sitter = pytest.mark.skipif(
    not TREE_SITTER,
    reason="needs a tree-sitter grammar; the regex fallback cannot recover this structure",
)
