"""Evaluation gate: score the application prompt against labeled cases.

Exit status: 0 passed, 1 below a threshold, 2 the evaluation could not run.
"""

import argparse
import asyncio
import hashlib
import json
import math
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.triage import (
    DEFAULT_PROMPT_PATH,
    DIGEST_PATTERN,
    MAX_EXCERPT_BYTES,
    Category,
    InvalidModelOutput,
    ModelClient,
    ModelError,
    OllamaClient,
    Prompt,
    Severity,
    TriageResult,
    classify,
)

EVALS = Path(__file__).parent
GATED_METRICS = ("schema_validity", "category_accuracy", "severity_accuracy")


class EvaluationError(Exception):
    pass


@dataclass(frozen=True)
class Case:
    id: str
    excerpt: str
    category: Category
    severity: Severity


@dataclass(frozen=True)
class Observation:
    case: Case
    result: TriageResult | None
    attempts: int
    seconds: float


def load_cases(path: Path) -> list[Case]:
    cases: list[Case] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            case = Case(
                raw["id"], raw["excerpt"], Category(raw["category"]), Severity(raw["severity"])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise EvaluationError(f"{path.name}:{number} is not a valid case: {exc}") from exc
        if not case.excerpt.strip() or len(case.excerpt.encode()) > MAX_EXCERPT_BYTES:
            raise EvaluationError(f"{path.name}:{number} has an empty or oversized excerpt")
        cases.append(case)
    if not cases:
        raise EvaluationError(f"{path.name} contains no cases")
    if len({case.id for case in cases}) != len(cases):
        raise EvaluationError(f"{path.name} contains duplicate case ids")
    return cases


def load_profile(path: Path, name: str) -> dict[str, Any]:
    profile = json.loads(path.read_text(encoding="utf-8")).get(name)
    if not isinstance(profile, dict):
        raise EvaluationError(f"{path.name} has no profile '{name}'")
    if DIGEST_PATTERN.fullmatch(str(profile.get("digest"))) is None or not profile.get("model"):
        raise EvaluationError(f"profile '{name}' needs a model and a full digest")
    return profile


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def score(observations: list[Observation]) -> dict[str, float]:
    """An invalid output counts as wrong in every metric."""
    total = len(observations)
    valid = [item for item in observations if item.result is not None]
    category = sum(item.result.category is item.case.category for item in valid)
    severity = sum(item.result.severity is item.case.severity for item in valid)
    return {
        "schema_validity": round(len(valid) / total, 4),
        "category_accuracy": round(category / total, 4),
        "severity_accuracy": round(severity / total, 4),
    }


def gate(scores: dict[str, float], thresholds: dict[str, Any] | None) -> list[str]:
    """Return the reasons to block a release. A missing threshold blocks it."""
    if not thresholds:
        return ["no measured thresholds are recorded for this profile"]
    failures = []
    for metric in GATED_METRICS:
        minimum = thresholds.get(metric)
        if not isinstance(minimum, int | float) or isinstance(minimum, bool):
            failures.append(f"{metric} has no threshold")
        elif scores[metric] < minimum:
            failures.append(f"{metric} {scores[metric]:.4f} is below {minimum:.4f}")
    return failures


async def observe(client: ModelClient, prompt: Prompt, cases: list[Case]) -> list[Observation]:
    observations = []
    for case in cases:
        started = time.monotonic()
        try:
            outcome = await classify(client, prompt, case.excerpt)
            result, attempts = outcome.result, outcome.attempts
        except InvalidModelOutput as exc:
            result, attempts = None, exc.attempts
        observations.append(Observation(case, result, attempts, time.monotonic() - started))
        print(f"\r{len(observations)}/{len(cases)} cases", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    return observations


def current_commit() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=EVALS,
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else "uncommitted"


async def evaluate(client: ModelClient, args: argparse.Namespace) -> dict[str, Any]:
    profile = load_profile(args.thresholds, args.profile)
    cases = load_cases(args.cases)
    prompt = Prompt.load(args.prompt)
    identity = await client.identity()
    if identity.digest != profile["digest"]:
        raise EvaluationError(
            f"model server holds {identity.digest}, profile expects {profile['digest']}"
        )
    observations = await observe(client, prompt, cases)
    scores = score(observations)
    failures = [] if args.measure else gate(scores, profile.get("thresholds"))
    seconds = [item.seconds for item in observations]
    return {
        "profile": args.profile,
        "commit": args.commit or current_commit(),
        "prompt_version": prompt.version,
        "model": {"name": profile["model"], "digest": identity.digest},
        "cases": {
            "sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
            "count": len(cases),
        },
        "scores": scores,
        "thresholds": profile.get("thresholds"),
        "gated": not args.measure,
        "passed": not args.measure and not failures,
        "failures": failures,
        "latency_seconds": {
            "p50": round(percentile(seconds, 0.5), 2),
            "p95": round(percentile(seconds, 0.95), 2),
            "max": round(max(seconds), 2),
        },
        "retried_cases": [item.case.id for item in observations if item.attempts > 1],
        "mismatches": [
            {
                "id": item.case.id,
                "expected": [item.case.category, item.case.severity],
                "actual": [item.result.category, item.result.severity] if item.result else None,
            }
            for item in observations
            if item.result is None
            or (item.result.category, item.result.severity)
            != (item.case.category, item.case.severity)
        ],
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=["local", "aws"])
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", help="served model name, default: the profile's model")
    parser.add_argument("--prompt", type=Path, default=DEFAULT_PROMPT_PATH)
    parser.add_argument("--cases", type=Path, default=EVALS / "cases.jsonl")
    parser.add_argument("--thresholds", type=Path, default=EVALS / "thresholds.json")
    parser.add_argument("--output", type=Path, help="write the JSON result to this file")
    parser.add_argument("--commit", help="application commit, default: git HEAD")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds per model call")
    parser.add_argument("--context-length", type=int, default=4096)
    parser.add_argument(
        "--measure",
        action="store_true",
        help="record a baseline without gating; the result never counts as passed",
    )
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> dict[str, Any]:
    profile = load_profile(args.thresholds, args.profile)
    client = OllamaClient(
        args.base_url,
        args.model or profile["model"],
        context_length=args.context_length,
        inference_timeout=args.timeout,
        check_timeout=10.0,
    )
    try:
        return await evaluate(client, args)
    finally:
        await client.close()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = asyncio.run(run(args))
    except (EvaluationError, ModelError, OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    if args.measure:
        print("measured only, no gate was applied", file=sys.stderr)
        return 0
    print("PASSED" if report["passed"] else "FAILED: " + "; ".join(report["failures"]))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
