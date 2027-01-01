import asyncio
import json
from collections import Counter

import pytest

from app.triage import DEFAULT_PROMPT_PATH, ModelIdentity, ModelReply
from evals import run_eval

DIGEST = "sha256:" + "a" * 64
THRESHOLDS = {"schema_validity": 1.0, "category_accuracy": 0.5, "severity_accuracy": 0.5}
CASES = [
    {"id": "one", "excerpt": "link down", "category": "network", "severity": "high"},
    {"id": "two", "excerpt": "disk at 91%", "category": "storage", "severity": "medium"},
]


class FakeModel:
    def __init__(self, replies, digest=DIGEST):
        self.replies = list(replies)
        self.digest = digest

    async def chat(self, messages):
        return ModelReply(self.replies.pop(0), 10, 5)

    async def identity(self):
        return ModelIdentity("test:1b", self.digest)


def answer(category, severity):
    return json.dumps({"category": category, "severity": severity, "summary": "It happened."})


@pytest.fixture
def files(tmp_path):
    cases = tmp_path / "cases.jsonl"
    cases.write_text("\n".join(json.dumps(case) for case in CASES))
    thresholds = tmp_path / "thresholds.json"
    thresholds.write_text(
        json.dumps({"local": {"model": "test:1b", "digest": DIGEST, "thresholds": THRESHOLDS}})
    )
    return {"cases": cases, "thresholds": thresholds}


def evaluate(files, model, *extra):
    arguments = ["--profile", "local", "--commit", "c" * 40, *extra]
    for name, path in files.items():
        arguments += [f"--{name}", str(path)]
    return asyncio.run(run_eval.evaluate(model, run_eval.parse_args(arguments)))


def test_correct_answers_pass_and_are_traceable(files):
    report = evaluate(files, FakeModel([answer("network", "high"), answer("storage", "medium")]))
    assert report["passed"] is True
    assert report["scores"] == dict.fromkeys(run_eval.GATED_METRICS, 1.0)
    assert report["commit"] == "c" * 40
    assert report["model"]["digest"] == DIGEST
    assert len(report["cases"]["sha256"]) == 64
    assert report["prompt_version"]


def test_wrong_answers_fail_the_gate(files):
    report = evaluate(files, FakeModel([answer("memory", "low")] * 2))
    assert report["passed"] is False
    assert len(report["failures"]) == 2
    assert {item["id"] for item in report["mismatches"]} == {"one", "two"}


def test_invalid_output_counts_against_every_metric(files):
    report = evaluate(files, FakeModel([answer("network", "high"), "bad", "bad"]))
    assert report["scores"] == dict.fromkeys(run_eval.GATED_METRICS, 0.5)
    assert report["passed"] is False


def test_a_different_model_is_refused(files):
    with pytest.raises(run_eval.EvaluationError, match="expects"):
        evaluate(files, FakeModel([], digest="sha256:" + "b" * 64))


def test_measuring_never_counts_as_passed(files):
    replies = [answer("network", "high"), answer("storage", "medium")]
    report = evaluate(files, FakeModel(replies), "--measure")
    assert report["passed"] is False
    assert report["gated"] is False


@pytest.mark.parametrize("thresholds", [None, {}, {"schema_validity": 1.0}])
def test_missing_thresholds_block_the_release(thresholds):
    assert run_eval.gate(dict.fromkeys(run_eval.GATED_METRICS, 1.0), thresholds)


def test_unreachable_server_is_an_error_not_a_pass(files):
    arguments = ["--profile", "local", "--base-url", "http://127.0.0.1:9"]
    for name, path in files.items():
        arguments += [f"--{name}", str(path)]
    assert run_eval.main(arguments) == 2


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        '{"id":"x","excerpt":"a","category":"printer","severity":"low"}',
        '{"id":"x","excerpt":"","category":"network","severity":"low"}',
        '{"id":"x","category":"network","severity":"low"}',
        "",
    ],
)
def test_bad_case_files_are_rejected(tmp_path, line):
    path = tmp_path / "cases.jsonl"
    path.write_text(line)
    with pytest.raises(run_eval.EvaluationError):
        run_eval.load_cases(path)


def test_repository_cases_are_balanced_and_not_in_the_prompt():
    cases = run_eval.load_cases(run_eval.EVALS / "cases.jsonl")
    assert len(cases) == 40
    counts = Counter(case.category for case in cases)
    assert min(counts.values()) >= 5
    assert min(Counter(case.severity for case in cases).values()) >= 8
    prompt = DEFAULT_PROMPT_PATH.read_text(encoding="utf-8")
    for case in cases:
        assert not any(line.strip() in prompt for line in case.excerpt.splitlines())


def test_repository_profiles_pin_full_digests():
    for name in ("local", "aws"):
        run_eval.load_profile(run_eval.EVALS / "thresholds.json", name)
