"""Tests for known-issue ingestion and suppression."""

from __future__ import annotations

import json

from contest_triage.invariants import Invariant, InvariantKind
from contest_triage.known import (
    KnownIssue,
    Submission,
    _keywords,
    match_known_issues,
    match_submissions,
    parse_known_issues,
    parse_submissions,
    suppress,
)
from contest_triage.triage import Candidate, Status

README = """
# Contest

## Scope

`src/Vault.sol`

## Known issues

- Reentrancy in `deposit()` is acknowledged by the team.
- `src/Vault.sol:42` gas griefing on batch transfer is out of scope.
- The owner can pause the vault at any time; this is intended.

## Judging

Nothing here.
"""


def cand(title: str, location: str = "", expr: str = "") -> Candidate:
    inv = None
    if location or expr:
        inv = Invariant(expr or "x", InvariantKind.BOUND, location.split(":")[0] if location else "src/A.sol",
                        int(location.split(":")[1]) if ":" in location else 1)
    return Candidate(title, invariant=inv)


class TestKeywordExtraction:
    def test_drops_path_fragments(self):
        kws = _keywords("`src/Vault.sol:42` gas griefing on batch transfer")
        assert "src" not in kws
        assert "vault" not in kws
        assert "sol" not in kws

    def test_keeps_distinctive_words(self):
        kws = _keywords("liquidation threshold can be bypassed via twap manipulation")
        assert "liquidation" in kws
        assert "twap" in kws
        assert "manipulation" in kws

    def test_drops_audit_boilerplate(self):
        kws = _keywords("possible violation of access control in function withdraw")
        assert "possible" not in kws
        assert "violation" not in kws
        assert "function" not in kws

    def test_drops_english_stopwords(self):
        kws = _keywords("the value is not what it should be")
        assert "the" not in kws
        assert "not" not in kws


class TestParseKnownIssues:
    def test_finds_the_section(self):
        issues = parse_known_issues(README)
        assert len(issues) == 3

    def test_extracts_bullet_text(self):
        issues = parse_known_issues(README)
        assert any("Reentrancy" in i.text for i in issues)

    def test_extracts_location_when_present(self):
        issues = parse_known_issues(README)
        located = [i for i in issues if i.location]
        assert located[0].location == "src/Vault.sol:42"

    def test_ignores_content_after_the_section(self):
        issues = parse_known_issues(README)
        assert not any("Nothing here" in i.text for i in issues)

    def test_recognises_out_of_scope_heading(self):
        text = "## Out of scope\n\n- gas optimisations\n"
        assert len(parse_known_issues(text)) == 1

    def test_recognises_do_not_report_heading(self):
        text = "## Do not report\n\n- centralisation risks\n"
        assert len(parse_known_issues(text)) == 1

    def test_empty_when_no_section(self):
        assert parse_known_issues("# Nothing\n\njust prose\n") == []

    def test_handles_numbered_lists(self):
        text = "## Known issues\n\n1. reentrancy in deposit\n2. oracle staleness\n"
        assert len(parse_known_issues(text)) == 2


class TestParseSubmissions:
    def test_parses_a_bare_list(self):
        subs = parse_submissions([{"title": "reentrancy in deposit"}])
        assert subs[0].title == "reentrancy in deposit"

    def test_parses_a_wrapped_list(self):
        subs = parse_submissions({"findings": [{"title": "a"}, {"title": "b"}]})
        assert len(subs) == 2

    def test_parses_plain_strings(self):
        subs = parse_submissions(["reentrancy in deposit"])
        assert subs[0].title == "reentrancy in deposit"

    def test_keeps_location_and_severity(self):
        subs = parse_submissions([{"title": "x", "location": "src/A.sol:1", "severity": "high"}])
        assert subs[0].location == "src/A.sol:1"
        assert subs[0].severity == "high"

    def test_skips_entries_without_a_title(self):
        assert parse_submissions([{"severity": "high"}, {"title": "ok"}]) == [
            Submission(title="ok", source="submissions")
        ]

    def test_returns_empty_for_garbage(self):
        assert parse_submissions("not a list") == []


class TestMatching:
    def test_suppresses_on_exact_location(self):
        issues = parse_known_issues(README)
        c = cand("something", location="src/Vault.sol:42")
        sups = match_known_issues([c], issues)
        assert len(sups) == 1
        assert "location" in sups[0].reason

    def test_suppresses_on_strong_keyword_overlap(self):
        issues = [KnownIssue(text="reentrancy in deposit", keywords=("reentrancy", "deposit"))]
        c = cand("reentrancy in deposit allows draining")
        sups = match_known_issues([c], issues)
        assert len(sups) == 1

    def test_does_not_suppress_on_boilerplate_only(self):
        """The bug that motivated the vocabulary filter."""
        issues = parse_known_issues(README)
        c = cand("Possible violation of bound at src/Vault.sol:15", location="src/Vault.sol:15")
        sups = match_known_issues([c], issues)
        assert sups == []

    def test_does_not_suppress_unrelated_findings(self):
        issues = [KnownIssue(text="reentrancy in deposit", keywords=("reentrancy", "deposit"))]
        c = cand("oracle staleness in price feed")
        assert match_known_issues([c], issues) == []

    def test_suppresses_against_submissions(self):
        subs = [Submission(title="reentrancy in deposit")]
        c = cand("reentrancy in deposit drains funds")
        assert match_submissions([c], subs)

    def test_one_suppression_per_candidate(self):
        issues = parse_known_issues(README)
        c = cand("reentrancy in deposit", location="src/Vault.sol:42")
        sups = match_known_issues([c], issues)
        assert len(sups) == 1


class TestApplySuppressions:
    def test_marks_status_known(self):
        issues = parse_known_issues(README)
        c = cand("x", location="src/Vault.sol:42")
        suppress([c], issues)
        assert c.status is Status.KNOWN

    def test_records_the_reason_in_notes(self):
        issues = parse_known_issues(README)
        c = cand("x", location="src/Vault.sol:42")
        suppress([c], issues)
        assert "suppressed" in c.notes

    def test_leaves_unmatched_candidates_alone(self):
        issues = parse_known_issues(README)
        c = cand("oracle staleness in price feed")
        suppress([c], issues)
        assert c.status is Status.NEW

    def test_returns_what_was_suppressed(self):
        issues = parse_known_issues(README)
        c = cand("x", location="src/Vault.sol:42")
        assert len(suppress([c], issues)) == 1

    def test_suppressed_candidate_drops_from_actionable(self):
        from contest_triage.triage import TriageReport

        issues = parse_known_issues(README)
        c = cand("x", location="src/Vault.sol:42")
        report = TriageReport("s", candidates=[c])
        suppress([c], issues)
        assert report.actionable() == []


class TestFileLoading:
    def test_parses_a_readme_file(self, tmp_path):
        from contest_triage.known import parse_known_issues_file

        p = tmp_path / "README.md"
        p.write_text(README)
        assert len(parse_known_issues_file(p)) == 3

    def test_parses_a_submissions_file(self, tmp_path):
        from contest_triage.known import parse_submissions_file

        p = tmp_path / "subs.json"
        p.write_text(json.dumps({"findings": [{"title": "reentrancy"}]}))
        assert len(parse_submissions_file(p)) == 1

    def test_missing_file_returns_empty(self, tmp_path):
        from contest_triage.known import parse_submissions_file

        assert parse_submissions_file(tmp_path / "nope.json") == []
