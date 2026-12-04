#!/usr/bin/env python3
"""Audit known Atlas strategy artifacts without promoting or registering them.

The report is an inventory of code provenance and test presence only. It is not
an edge report, paper-eligibility certificate, or execution authorization.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = (
    {
        "strategy_id": "atlas_signal_suite",
        "version": "UNVERSIONED",
        "artifact": "atlas/backtesting/strategies.py",
        "entrypoints": ["trend_strategy", "breakout_strategy", "mean_reversion_strategy", "momentum_strategy", "evaluate_strategy_suite"],
        "tests": ["tests/test_strategies.py"],
        "classification": "SIGNAL_PRIMITIVES_NOT_STANDALONE_BOT",
        "reason": "Context-in/context-out signal functions; no standalone execution, lifecycle, or independently costed OOS identity is bound to this artifact.",
    },
    {
        "strategy_id": "ict_vwap_rsi_experiment",
        "version": "UNVERSIONED",
        "artifact": "atlas/research/ict_vwap_rsi.py",
        "entrypoints": ["evaluate_ict_vwap_rsi", "evaluate_ict_vwap_rsi_series"],
        "tests": ["tests/test_ict_vwap_rsi.py", "tests/test_ict_vwap_rsi_backtest.py"],
        "classification": "RESEARCH_ONLY",
        "reason": "Detector explicitly returns research evidence; it is not a TradeSignal or order command. Backtest evidence does not itself establish a promoted immutable bot version.",
    },
    {
        "strategy_id": "mobile_predictor",
        "version": "UNVERSIONED",
        "artifact": "atlas/trading/mobile_predictor.py",
        "entrypoints": ["predict_ohlcv"],
        "tests": ["tests/test_mobile_predictor.py", "tests/test_backtest.py"],
        "classification": "RESEARCH_MODEL_NOT_REGISTERED_BOT",
        "reason": "Predictor is consumed by a research walk-forward backtest; no immutable bot manifest and matching edge evidence are currently bound to a fleet profile.",
    },
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _module_definitions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.name for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


def audit_catalog(root: Path = ROOT) -> dict:
    root = root.resolve()
    records = []
    for item in CATALOG:
        artifact = (root / item["artifact"]).resolve()
        try:
            artifact.relative_to(root)
        except ValueError as exc:
            raise ValueError("catalog artifact escapes project root") from exc
        if not artifact.is_file():
            records.append({**item, "status": "BLOCKED_MISSING_ARTIFACT", "artifact_sha256": None, "missing_entrypoints": list(item["entrypoints"]), "tests": []})
            continue
        definitions = _module_definitions(artifact)
        missing_entrypoints = sorted(set(item["entrypoints"]) - definitions)
        tests = []
        for relative in item["tests"]:
            test_path = (root / relative).resolve()
            try:
                test_path.relative_to(root)
            except ValueError as exc:
                raise ValueError("catalog test path escapes project root") from exc
            tests.append({"path": relative, "exists": test_path.is_file(), "sha256": _sha256(test_path) if test_path.is_file() else None})
        missing_tests = [test["path"] for test in tests if not test["exists"]]
        records.append({
            **item,
            "status": "AUDIT_INCOMPLETE" if missing_entrypoints or missing_tests else "IDENTIFIED_NOT_PROMOTABLE",
            "artifact_sha256": _sha256(artifact),
            "missing_entrypoints": missing_entrypoints,
            "tests": tests,
            "missing_tests": missing_tests,
        })
    return {
        "schema_version": 1,
        "status": "INVENTORY_ONLY",
        "catalog": records,
        "paper_eligible_count": 0,
        "bot_registration_authorized": False,
        "execution_enabled": False,
        "note": "SHA-256 fingerprints establish byte identity only; test-file presence is not a passing test result or edge proof.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional JSON output path; omitted means stdout")
    args = parser.parse_args(argv)
    report = audit_catalog()
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        output = args.output.resolve()
        try:
            output.relative_to(ROOT.resolve())
        except ValueError:
            parser.error("output must remain inside project root")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0 if all(row["status"] == "IDENTIFIED_NOT_PROMOTABLE" for row in report["catalog"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
