#!/usr/bin/env python3
"""Entrypoint running all domain-organized unit test suites (no Docker or Playwright needed).

Suites under dev-tests/tests/:
  1. test_rubiks_scoring_and_state       - Rubik's scoring invariants, RubiksPhase state machine, baselines, oracle
  2. test_rubiks_evidence_integrity      - Rubik's fail-closed geometry, native-vs-geometry checks, probe latching
  3. test_sokoban_verifier               - Sokoban scoring, level table, BFS deadlock check, D4 geometry, oracle
  4. test_mcp_session_budget_and_recording - ActionPhase, BudgetTracker, preemption, chords, clock shim, recorder
  5. test_verifier_security_and_pipeline - HMAC manifests, delivery checks, 0600 tokens, scaffolding, archive audit
"""

from __future__ import annotations

import sys
from pathlib import Path

DEV_TESTS_DIR = Path(__file__).resolve().parent
if str(DEV_TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(DEV_TESTS_DIR))

from tests import (
    test_mcp_session_budget_and_recording,
    test_rubiks_evidence_integrity,
    test_rubiks_scoring_and_state,
    test_sokoban_verifier,
    test_verifier_security_and_pipeline,
)


def main() -> None:
    suites = (
        ("rubiks_scoring_and_state", test_rubiks_scoring_and_state.run_all),
        ("rubiks_evidence_integrity", test_rubiks_evidence_integrity.run_all),
        ("sokoban_verifier", test_sokoban_verifier.run_all),
        ("mcp_session_budget_and_recording", test_mcp_session_budget_and_recording.run_all),
        ("verifier_security_and_pipeline", test_verifier_security_and_pipeline.run_all),
    )
    total = 0
    for name, runner in suites:
        count = runner()
        total += count
        print(f"[PASS] {name}: {count} tests")
    print(f"All unit tests passed ({total} tests across {len(suites)} suites).")


if __name__ == "__main__":
    main()
