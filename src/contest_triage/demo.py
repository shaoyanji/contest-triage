"""Built-in demo fixture: a small vulnerable vault and its triage."""

from __future__ import annotations

from .invariants import Invariant, InvariantKind
from .triage import Candidate, Severity, Status


def demo_invariants() -> list[Invariant]:
    return [
        Invariant(
            expression="msg.sender == owner",
            kind=InvariantKind.ACCESS,
            file="src/Vault.sol",
            line=42,
            function="withdraw",
            message="not owner",
        ),
        Invariant(
            expression="amount <= balances[msg.sender]",
            kind=InvariantKind.BOUND,
            file="src/Vault.sol",
            line=48,
            function="withdraw",
            message="insufficient balance",
        ),
        Invariant(
            expression="totalAssets() >= totalSupply()",
            kind=InvariantKind.ASSERT,
            file="src/Vault.sol",
            line=91,
            function="report",
        ),
        Invariant(
            expression="constraint = vault.authority == authority.key()",
            kind=InvariantKind.CONSTRAINT,
            file="programs/vault/src/lib.rs",
            line=17,
        ),
    ]


def demo_candidates() -> list[Candidate]:
    invs = demo_invariants()
    return [
        Candidate(
            title="withdraw() lacks an owner check on the emergency path",
            invariant=invs[0],
            severity=Severity.CRITICAL,
            status=Status.CONFIRMED,
            confidence=0.9,
            difficulty=0.15,
            poc="pocs/emergency_withdraw.t.sol",
        ),
        Candidate(
            title="balance check uses a stale cached value after transfer",
            invariant=invs[1],
            severity=Severity.HIGH,
            status=Status.INVESTIGATING,
            confidence=0.7,
            difficulty=0.4,
        ),
        Candidate(
            title="report() can push totalAssets below totalSupply",
            invariant=invs[2],
            severity=Severity.HIGH,
            status=Status.NEW,
            confidence=0.55,
            difficulty=0.6,
            conditional=True,
        ),
        Candidate(
            title="authority constraint is not enforced on the migrate instruction",
            invariant=invs[3],
            severity=Severity.MEDIUM,
            status=Status.NEW,
            confidence=0.5,
            difficulty=0.5,
            privileged=True,
        ),
        Candidate(
            title="reentrancy in deposit()",
            severity=Severity.HIGH,
            status=Status.KNOWN,
            confidence=0.8,
            notes="already in the contest README as a known issue",
        ),
        Candidate(
            title="gas griefing on batchTransfer",
            severity=Severity.LOW,
            status=Status.REJECTED,
            confidence=0.2,
            notes="judged out of scope: gas optimisations excluded",
        ),
    ]
