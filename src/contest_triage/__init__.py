"""contest-triage: scope-to-findings triage for competitive audits."""

from .comments import extract_comment_invariants, merge_comment_invariants
from .diff import Change, ChangeKind, DiffReport, diff_projects
from .invariants import (
    Invariant,
    InvariantKind,
    Language,
    Scope,
    detect_language,
    extract_from_file,
    extract_from_scope,
    extract_rust,
    extract_solidity,
    summarise,
)
from .known import (
    KnownIssue,
    Submission,
    Suppression,
    parse_known_issues,
    parse_submissions,
    suppress,
)
from .llm import LLMPassResult, ModelClaim, run_pass
from .parser import (
    FunctionInfo,
    ParsedFile,
    StateVar,
    parse_file,
    parse_text,
    tree_sitter_available,
)
from .poc import PoC, anchor_poc, foundry_poc, generate
from .project import Project, build_project
from .scan import ScanOptions, ScanResult, scan
from .triage import Candidate, Severity, Status, TriageReport

__version__ = "0.1.0"

__all__ = [
    "Candidate",
    "Change",
    "ChangeKind",
    "DiffReport",
    "FunctionInfo",
    "Invariant",
    "InvariantKind",
    "KnownIssue",
    "LLMPassResult",
    "Language",
    "ModelClaim",
    "ParsedFile",
    "PoC",
    "Project",
    "ScanOptions",
    "ScanResult",
    "Scope",
    "Severity",
    "StateVar",
    "Status",
    "Submission",
    "Suppression",
    "TriageReport",
    "__version__",
    "anchor_poc",
    "build_project",
    "detect_language",
    "diff_projects",
    "extract_comment_invariants",
    "extract_from_file",
    "extract_from_scope",
    "extract_rust",
    "extract_solidity",
    "foundry_poc",
    "generate",
    "merge_comment_invariants",
    "parse_file",
    "parse_known_issues",
    "parse_submissions",
    "parse_text",
    "run_pass",
    "scan",
    "summarise",
    "suppress",
    "tree_sitter_available",
]
