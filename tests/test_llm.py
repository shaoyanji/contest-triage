"""Tests for the constrained LLM pass.

The important property under test is the citation rule: a model claim that does
not cite the invariant it was asked about is discarded. Everything else is
secondary to that.
"""

from __future__ import annotations

import json

from contest_triage.invariants import Invariant, InvariantKind, Scope
from contest_triage.llm import (
    SYSTEM_PROMPT,
    build_prompt,
    claims_to_candidates,
    heuristic_claim,
    parse_response,
    run_pass,
)
from contest_triage.parser import FunctionInfo
from contest_triage.project import build_project
from contest_triage.triage import Severity

INV = Invariant(
    expression="amount <= balances[msg.sender]",
    kind=InvariantKind.BOUND,
    file="src/Vault.sol",
    line=42,
    function="withdraw",
    message="insufficient balance",
    contract="Vault",
)

FN = FunctionInfo(
    name="withdraw",
    contract="Vault",
    file="src/Vault.sol",
    line=40,
    visibility="external",
    modifiers=("onlyOwner",),
)


def reply(**kwargs) -> str:
    return json.dumps(kwargs)


class TestPromptBuilding:
    def test_includes_the_location(self):
        assert "src/Vault.sol:42" in build_prompt(INV, FN)

    def test_includes_the_expression(self):
        assert "amount <= balances[msg.sender]" in build_prompt(INV, FN)

    def test_includes_the_function(self):
        assert "Vault.withdraw" in build_prompt(INV, FN)

    def test_includes_the_modifiers(self):
        assert "onlyOwner" in build_prompt(INV, FN)

    def test_includes_source_excerpt_when_given(self):
        prompt = build_prompt(INV, FN, "require(amount <= balances[msg.sender]);")
        assert "Surrounding source" in prompt

    def test_asks_for_json(self):
        assert "JSON" in build_prompt(INV, FN)

    def test_system_prompt_forbids_invention(self):
        assert "Do not invent" in SYSTEM_PROMPT

    def test_system_prompt_demands_citations(self):
        assert "location" in SYSTEM_PROMPT


class TestResponseParsing:
    def test_accepts_a_cited_claim(self):
        text = reply(
            violatable=True,
            confidence=0.8,
            severity="high",
            reasoning="the balance is read before the transfer",
            citations=["src/Vault.sol:42"],
        )
        claim = parse_response(text, INV)
        assert claim.accepted
        assert claim.violatable
        assert claim.confidence == 0.8
        assert claim.severity is Severity.HIGH

    def test_rejects_a_claim_with_no_citation(self):
        text = reply(
            violatable=True,
            confidence=0.9,
            severity="critical",
            reasoning="looks bad",
            citations=[],
        )
        claim = parse_response(text, INV)
        assert not claim.accepted
        assert not claim.violatable
        assert "no citation" in claim.rejection

    def test_rejects_a_claim_citing_the_wrong_location(self):
        text = reply(
            violatable=True,
            confidence=0.9,
            severity="critical",
            reasoning="looks bad",
            citations=["src/Other.sol:1"],
        )
        claim = parse_response(text, INV)
        assert not claim.accepted

    def test_rejects_empty_reasoning(self):
        text = reply(
            violatable=True,
            confidence=0.9,
            severity="high",
            reasoning="",
            citations=["src/Vault.sol:42"],
        )
        claim = parse_response(text, INV)
        assert not claim.accepted
        assert "reasoning" in claim.rejection

    def test_accepts_a_negative_verdict_without_citation(self):
        """Saying "this holds" needs no citation — it makes no claim."""
        text = reply(
            violatable=False,
            confidence=0.1,
            severity="info",
            reasoning="the guard is correct",
            citations=[],
        )
        claim = parse_response(text, INV)
        assert claim.accepted
        assert not claim.violatable

    def test_handles_a_fenced_json_block(self):
        text = "```json\n" + reply(
            violatable=True,
            confidence=0.7,
            severity="medium",
            reasoning="ok",
            citations=["src/Vault.sol:42"],
        ) + "\n```"
        assert parse_response(text, INV).accepted

    def test_handles_prose_around_the_json(self):
        text = "Here is my answer:\n" + reply(
            violatable=True,
            confidence=0.7,
            severity="medium",
            reasoning="ok",
            citations=["src/Vault.sol:42"],
        ) + "\nHope that helps."
        assert parse_response(text, INV).accepted

    def test_unparseable_reply_is_rejected(self):
        claim = parse_response("I think it's probably fine?", INV)
        assert not claim.accepted
        assert "unparseable" in claim.rejection

    def test_clamps_confidence_to_range(self):
        text = reply(
            violatable=True,
            confidence=5.0,
            severity="high",
            reasoning="x",
            citations=["src/Vault.sol:42"],
        )
        assert parse_response(text, INV).confidence == 1.0

    def test_unknown_severity_falls_back_to_info(self):
        text = reply(
            violatable=True,
            confidence=0.5,
            severity="apocalyptic",
            reasoning="x",
            citations=["src/Vault.sol:42"],
        )
        assert parse_response(text, INV).severity is Severity.INFO


class TestHeuristic:
    def test_flags_cached_value_comparison(self):
        inv = Invariant("cachedBalance >= amount", InvariantKind.BOUND, "A.sol", 1)
        assert heuristic_claim(inv).violatable

    def test_flags_exact_equality_on_supply(self):
        inv = Invariant("totalSupply == balance", InvariantKind.BOUND, "A.sol", 1)
        assert heuristic_claim(inv).violatable

    def test_flags_block_timestamp_dependence(self):
        inv = Invariant("block.timestamp > deadline", InvariantKind.BOUND, "A.sol", 1)
        assert heuristic_claim(inv).violatable

    def test_does_not_flag_a_plain_guard(self):
        inv = Invariant("isOpen", InvariantKind.REQUIRE, "A.sol", 1)
        claim = heuristic_claim(inv)
        assert not claim.violatable
        assert claim.confidence < 0.25

    def test_cites_the_location_when_violatable(self):
        inv = Invariant("cachedBalance >= amount", InvariantKind.BOUND, "A.sol", 7)
        claim = heuristic_claim(inv)
        assert "A.sol:7" in claim.citations

    def test_is_deterministic(self):
        inv = Invariant("cachedBalance >= amount", InvariantKind.BOUND, "A.sol", 1)
        assert heuristic_claim(inv).to_dict() == heuristic_claim(inv).to_dict()

    def test_marks_backend_as_heuristic(self):
        inv = Invariant("x > 0", InvariantKind.BOUND, "A.sol", 1)
        assert heuristic_claim(inv).backend == "heuristic"


class TestRunPass:
    def test_dry_run_builds_prompts_and_calls_nothing(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "A.sol").write_text(
            "contract A { function f() external { require(a > 0); } }"
        )
        project = build_project(Scope(root=tmp_path))
        result = run_pass(project, dry_run=True)
        assert result.dry_run
        assert result.prompts
        assert result.claims == []

    def test_dry_run_prompt_names_the_invariant(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "A.sol").write_text(
            "contract A { function f() external { require(a > 0); } }"
        )
        project = build_project(Scope(root=tmp_path))
        result = run_pass(project, dry_run=True)
        _system, user = result.prompts[0]
        assert "a > 0" in user

    def test_limit_caps_the_prompts(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "A.sol").write_text(
            "contract A { function f() external { require(a>0); require(b>0); require(c>0); } }"
        )
        project = build_project(Scope(root=tmp_path))
        result = run_pass(project, dry_run=True, limit=2)
        assert len(result.prompts) == 2

    def test_heuristic_pass_produces_claims(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "A.sol").write_text(
            "contract A { function f() external { require(cachedBalance >= amount); } }"
        )
        project = build_project(Scope(root=tmp_path))
        result = run_pass(project)
        assert result.claims


class TestClaimsToCandidates:
    def test_only_violatable_claims_become_candidates(self):
        text = reply(
            violatable=False,
            confidence=0.1,
            severity="info",
            reasoning="holds",
            citations=[],
        )
        from contest_triage.llm import LLMPassResult

        result = LLMPassResult(claims=[parse_response(text, INV)])
        assert claims_to_candidates(result) == []

    def test_a_violatable_claim_becomes_a_candidate(self):
        text = reply(
            violatable=True,
            confidence=0.8,
            severity="high",
            reasoning="bad",
            citations=["src/Vault.sol:42"],
        )
        from contest_triage.llm import LLMPassResult

        result = LLMPassResult(claims=[parse_response(text, INV)])
        cands = claims_to_candidates(result)
        assert len(cands) == 1
        assert cands[0].severity is Severity.HIGH
        assert cands[0].confidence == 0.8

    def test_the_candidate_carries_the_model_reasoning(self):
        text = reply(
            violatable=True,
            confidence=0.8,
            severity="high",
            reasoning="the balance is stale",
            citations=["src/Vault.sol:42"],
        )
        from contest_triage.llm import LLMPassResult

        cands = claims_to_candidates(LLMPassResult(claims=[parse_response(text, INV)]))
        assert "stale" in cands[0].notes

    def test_a_rejected_claim_never_becomes_a_candidate(self):
        text = reply(
            violatable=True,
            confidence=0.9,
            severity="critical",
            reasoning="bad",
            citations=[],
        )
        from contest_triage.llm import LLMPassResult

        cands = claims_to_candidates(LLMPassResult(claims=[parse_response(text, INV)]))
        assert cands == []
