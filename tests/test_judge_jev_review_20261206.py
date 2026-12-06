from __future__ import annotations

import json

import httpx
import pytest


def _request(domain: str = "method_reclass"):
    from src.app.services.judge import llm_review

    candidates = (
        llm_review.ReviewCandidate(
            1, "2. 입찰방법 : 제한경쟁입찰", {"location": "문단 2"}, ("adjacent",), 40
        ),
        llm_review.ReviewCandidate(
            2, "3. 선정방법 : (적격심사)최저가 업체 우선협상", {"location": "문단 3"}, ("D1",), 80
        ),
    )
    codes = (
        llm_review.METHOD_RECLASS_CODES
        if domain == "method_reclass"
        else llm_review.COPILOT_RISK_CODES
    )
    return llm_review.ReviewRequest(
        domain=domain,
        rule_version="r15-20261205",
        rule_verdict="undetermined" if domain == "method_reclass" else "caution",
        allowed_codes=codes,
        candidates=candidates,
    )


def _answer(verdict: str, probs: dict[str, float], evidence: dict[str, float]) -> dict:
    return {
        "model": "jev-1.14.0",
        "answers": {
            "verdict": {
                "type": "choice",
                "choice": verdict,
                "confidence": 0.6,
                "probabilities": probs,
            },
            "evidence": {
                "type": "choice",
                "choice": max(evidence, key=evidence.get),
                "probabilities": evidence,
            },
        },
        "usage": {"input_tokens": 1000, "output_tokens": 20},
    }


def _reviewer(handler, **kwargs):
    from src.app.services.judge.jev_review import JevHoldReviewer

    return JevHoldReviewer(
        "test-key", transport=httpx.MockTransport(handler), sleep=lambda _s: None, **kwargs
    )


def test_request_pins_model_and_asks_verdict_and_evidence() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/systemone"
        assert request.headers["authorization"] == "Bearer test-key"
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json=_answer(
                "qualification",
                {"qualification": 0.9, "not_qualification": 0.08, "undetermined": 0.02},
                {"c1": 0.1, "c2": 0.85, "none": 0.05},
            ),
        )

    reviewer = _reviewer(handler)
    decision = reviewer.review(_request())

    body = seen[0]
    # jev-latest 는 가리키는 버전이 바뀐다. 승격 비교를 재현하려면 버전을 고정해야 한다.
    assert body["model"] == "jev-1.14.0"
    assert set(body["questions"]) == {"verdict", "evidence"}
    assert set(body["questions"]["verdict"]["criteria"]) == {
        "qualification",
        "not_qualification",
        "undetermined",
    }
    assert set(body["questions"]["evidence"]["criteria"]) == {"c1", "c2", "none"}
    assert "[후보 2]" in body["state"]
    assert decision.accepted
    assert decision.code == "qualification"
    assert decision.candidate_index == 2
    assert decision.confidence == pytest.approx(0.9)
    assert decision.method == "jev_assist"
    assert reviewer.cost_usd == pytest.approx(1000 * 0.042 / 1_000_000)


def test_decided_verdict_uses_best_candidate_even_when_evidence_choice_is_none() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_answer(
                "not_qualification",
                {"qualification": 0.1, "not_qualification": 0.8, "undetermined": 0.1},
                {"c1": 0.3, "c2": 0.1, "none": 0.6},
            ),
        )

    decision = _reviewer(handler).review(_request())

    # 0단계 실측에서 근거 질문만 '없음'으로 답해 결정 60건이 거절됐다. 후보 확률 최댓값을 쓴다.
    assert decision.accepted
    assert decision.code == "not_qualification"
    assert decision.candidate_index == 1


def test_undetermined_maps_to_candidate_zero() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_answer(
                "undetermined",
                {"qualification": 0.2, "not_qualification": 0.2, "undetermined": 0.6},
                {"c1": 0.2, "c2": 0.2, "none": 0.6},
            ),
        )

    decision = _reviewer(handler).review(_request())

    assert decision.accepted
    assert decision.code == "undetermined"
    assert decision.candidate_index == 0


def test_http_error_keeps_rule_result_through_review_hold_request() -> None:
    from src.app.services.judge import llm_review

    calls = []

    def handler(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401, json={"error": "invalid key"})

    decision = llm_review.review_hold_request(_request(), _reviewer(handler))

    assert not decision.accepted
    assert decision.raw.startswith("llm_error:JevReviewError")
    assert len(calls) == 1


def test_rate_limit_is_retried() -> None:
    responses = [
        httpx.Response(429),
        httpx.Response(
            200,
            json=_answer(
                "qualification",
                {"qualification": 0.7, "not_qualification": 0.2, "undetermined": 0.1},
                {"c1": 0.1, "c2": 0.8, "none": 0.1},
            ),
        ),
    ]

    decision = _reviewer(lambda _r: responses.pop(0)).review(_request())

    assert decision.accepted
    assert decision.code == "qualification"


def test_copilot_risk_domain_is_not_sent() -> None:
    from src.app.services.judge import llm_review

    def handler(_request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("독소조항 영역은 실측하지 않아 보내지 않는다")

    decision = llm_review.review_hold_request(_request("copilot_risk"), _reviewer(handler))

    assert not decision.accepted
    assert "unsupported_domain" in decision.raw


def test_empty_api_key_is_rejected() -> None:
    from src.app.services.judge.jev_review import JevHoldReviewer, JevReviewError

    with pytest.raises(JevReviewError):
        JevHoldReviewer("")


def test_runtime_record_keeps_confidence(tmp_path) -> None:
    from src.app.services.judge import llm_review

    decision = llm_review.ReviewDecision("qualification", 2, "{}", "jev_assist", True, 0.91)
    record = llm_review.ReviewRecord(
        notice_key="R1:000",
        domain="method_reclass",
        rule_version="r15",
        rule_verdict="undetermined",
        decision=decision,
        quote="q",
        model="jev-1.14.0",
        prompt_version="judge-jev-hold-review-v1",
        timestamp="2026-12-06T00:00:00",
    )
    path = tmp_path / "out.jsonl"
    llm_review.append_runtime_records(path, [record])

    row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert row["confidence"] == pytest.approx(0.91)
    assert row["method"] == "jev_assist"


def test_cli_builds_jev_reviewer_only_for_method_domain(monkeypatch) -> None:
    from scripts import judge_llm_review
    from src.app.core.config import settings

    monkeypatch.setattr(settings, "TYPESAFE_API_KEY", "test-key")
    reviewer, error = judge_llm_review.build_reviewer("jev", "method_reclass", 256)
    assert reviewer is not None
    assert reviewer.name == "jev-1.14.0"
    assert error == ""
    reviewer.close()

    reviewer, error = judge_llm_review.build_reviewer("jev", "copilot_risk", 256)
    assert reviewer is None
    assert "method_reclass" in error

    monkeypatch.setattr(settings, "TYPESAFE_API_KEY", "")
    reviewer, error = judge_llm_review.build_reviewer("jev", "method_reclass", 256)
    assert reviewer is None
    assert "TYPESAFE_API_KEY" in error


def test_autopilot_collect_passes_configured_provider(tmp_path) -> None:
    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    seen: list[list[str]] = []

    def run(command, **_kwargs):
        seen.append([str(item) for item in command])
        raise RuntimeError("stop")

    autopilot._run = run
    autopilot.config["collect_provider"] = "jev"
    with pytest.raises(RuntimeError):
        autopilot._stage_collect()
    argv = seen[0]
    assert argv[argv.index("--provider") + 1] == "jev"

    seen.clear()
    autopilot.config.pop("collect_provider")
    with pytest.raises(RuntimeError):
        autopilot._stage_collect()
    # 기본은 기존 Ollama 그대로다. Jev 는 설정으로만 켠다.
    assert seen[0][seen[0].index("--provider") + 1] == "ollama"
