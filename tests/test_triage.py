from __future__ import annotations

import pytest

from contest_triage.invariants import Invariant, InvariantKind
from contest_triage.triage import Candidate, Severity, Status, TriageReport


def inv(kind: InvariantKind = InvariantKind.REQUIRE) -> Invariant:
    return Invariant("x > 0", kind, "src/A.sol", 10, "f")


class TestScoring:
    def test_severity_dominates(self):
        crit = Candidate("a", severity=Severity.CRITICAL)
        low = Candidate("b", severity=Severity.LOW)
        assert crit.score()[0] > low.score()[0]

    def test_confidence_helps(self):
        hi = Candidate("a", confidence=0.9)
        lo = Candidate("b", confidence=0.1)
        assert hi.score()[0] > lo.score()[0]

    def test_easy_beats_hard(self):
        easy = Candidate("a", difficulty=0.1)
        hard = Candidate("b", difficulty=0.9)
        assert easy.score()[0] > hard.score()[0]

    def test_poc_is_a_big_bonus(self):
        with_poc = Candidate("a", poc="pocs/x.t.sol")
        without = Candidate("b")
        assert with_poc.score()[0] - without.score()[0] == pytest.approx(12.0)

    def test_privileged_penalty(self):
        priv = Candidate("a", privileged=True)
        plain = Candidate("b")
        assert priv.score()[0] < plain.score()[0]

    def test_conditional_penalty(self):
        cond = Candidate("a", conditional=True)
        plain = Candidate("b")
        assert cond.score()[0] < plain.score()[0]

    def test_known_is_effectively_zero(self):
        c = Candidate("a", severity=Severity.CRITICAL, status=Status.KNOWN)
        assert c.score()[0] < 0

    def test_rejected_is_effectively_zero(self):
        c = Candidate("a", severity=Severity.CRITICAL, status=Status.REJECTED)
        assert c.score()[0] < 0

    def test_confirmed_gets_a_bump(self):
        conf = Candidate("a", status=Status.CONFIRMED)
        new = Candidate("b", status=Status.NEW)
        assert conf.score()[0] - new.score()[0] == pytest.approx(10.0)

    def test_access_invariant_scores_higher_than_require(self):
        access = Candidate("a", invariant=inv(InvariantKind.ACCESS))
        require = Candidate("b", invariant=inv(InvariantKind.REQUIRE))
        assert access.score()[0] > require.score()[0]

    def test_breakdown_sums_to_total(self):
        c = Candidate("a", severity=Severity.HIGH, confidence=0.7, poc="x")
        total, parts = c.score()
        assert total == pytest.approx(sum(p for _, p in parts), abs=0.01)

    def test_breakdown_names_every_contribution(self):
        c = Candidate("a", severity=Severity.HIGH, privileged=True, poc="x")
        reasons = [r for r, _ in c.score()[1]]
        assert any("severity" in r for r in reasons)
        assert any("privileged" in r for r in reasons)
        assert any("PoC" in r for r in reasons)


class TestTriageReport:
    def test_ranked_orders_by_score(self):
        r = TriageReport("s")
        r.candidates = [
            Candidate("low", severity=Severity.LOW),
            Candidate("crit", severity=Severity.CRITICAL),
        ]
        assert [c.title for c in r.ranked()] == ["crit", "low"]

    def test_actionable_excludes_known_and_rejected(self):
        r = TriageReport("s")
        r.candidates = [
            Candidate("new", status=Status.NEW),
            Candidate("known", status=Status.KNOWN),
            Candidate("rejected", status=Status.REJECTED),
            Candidate("investigating", status=Status.INVESTIGATING),
        ]
        titles = [c.title for c in r.actionable()]
        assert titles == ["new", "investigating"]

    def test_status_counts(self):
        r = TriageReport("s")
        r.candidates = [
            Candidate("a", status=Status.NEW),
            Candidate("b", status=Status.NEW),
            Candidate("c", status=Status.KNOWN),
        ]
        assert r.status_counts() == {"new": 2, "known": 1}

    def test_markdown_has_ranked_table(self):
        r = TriageReport("s", candidates=[Candidate("a", severity=Severity.HIGH)])
        md = r.to_markdown()
        assert "## Ranked candidates" in md
        assert "| # | Score |" in md

    def test_markdown_has_dropped_section(self):
        r = TriageReport("s", candidates=[Candidate("a", status=Status.KNOWN)])
        md = r.to_markdown()
        assert "## Dropped" in md
        assert "already known" in md

    def test_markdown_lists_invariants(self):
        r = TriageReport("s", invariants=[inv()])
        assert "## Extracted invariants" in r.to_markdown()

    def test_to_dict_is_json_serialisable(self):
        import json

        r = TriageReport("s", candidates=[Candidate("a", invariant=inv())], invariants=[inv()])
        parsed = json.loads(json.dumps(r.to_dict()))
        assert parsed["summary"]["candidates"] == 1
        assert parsed["candidates"][0]["score_breakdown"]
