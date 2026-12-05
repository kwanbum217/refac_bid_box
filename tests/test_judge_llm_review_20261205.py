from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _module() -> Any:
    try:
        from src.app.services.judge import llm_review
    except ModuleNotFoundError:
        pytest.fail("LLM 검수 모듈이 아직 구현되지 않았습니다")
    return llm_review


def _record(
    module: Any,
    *,
    notice_key: str,
    code: str | None,
    accepted: bool,
    domain: str = "method_reclass",
    rule_verdict: str = "undetermined",
    quote: str = "적격심사",
    failure_type: str | None = None,
) -> Any:
    decision = module.ReviewDecision(
        code=code,
        candidate_index=1 if accepted else None,
        raw=code or "",
        method="llm_assist" if accepted else "rule",
        accepted=accepted,
    )
    return module.ReviewRecord(
        notice_key=notice_key,
        domain=domain,
        rule_version="r1",
        rule_verdict=rule_verdict,
        decision=decision,
        quote=quote,
        model="fake-model",
        prompt_version=module.PROMPT_VERSION,
        timestamp="2026-12-05T00:00:00",
        failure_type=failure_type,
    )


def test_confirmed_rule_never_calls_reviewer() -> None:
    module = _module()
    calls: list[object] = []

    class Reviewer:
        name = "fake"

        def review(self, request: object) -> object:
            calls.append(request)
            raise AssertionError("확정 건은 호출되면 안 됩니다")

    request = module.ReviewRequest(
        domain="method_reclass",
        rule_version="r1",
        rule_verdict="qualification",
        allowed_codes=module.METHOD_RECLASS_CODES,
        candidates=(),
        max_output_tokens=128,
    )
    decision = module.review_hold_request(request, Reviewer())
    assert calls == []
    assert decision.accepted is False
    assert decision.method == "rule"


def test_parser_rejects_five_invalid_response_shapes() -> None:
    module = _module()
    invalid = [
        '{"code": "unknown", "candidate": 1}',
        '{"code": "qualification", "candidate": 0}',
        '{"code": "qualification", "candidate": 2}',
        '{"code": "qualification", "candidate": 1.5}',
        "qualification:1\n다른 자유 서술",
    ]
    for raw in invalid:
        decision = module.parse_review_response(
            raw,
            allowed_codes=module.METHOD_RECLASS_CODES,
            candidate_count=1,
        )
        assert decision.accepted is False, raw
        assert decision.method == "rule"


def test_parser_rejects_explanation_and_multiple_json_objects() -> None:
    module = _module()
    invalid = [
        '판정 결과입니다.\n{"code": "qualification", "candidate": 1}',
        '{"code": "qualification", "candidate": 1}\n{"code": "undetermined", "candidate": 0}',
        '{"code": "qualification", "candidate": 1, "reason": "ok"}',
        '```json\n{"code": "qualification", "candidate": 1}\n```',
        '{\n  "code": "qualification",\n  "candidate": 1\n}',
        '{"code": "QUALIFICATION", "candidate": 1}',
    ]
    for raw in invalid:
        decision = module.parse_review_response(
            raw,
            allowed_codes=module.METHOD_RECLASS_CODES,
            candidate_count=1,
        )
        assert decision.accepted is False, raw
        assert decision.method == "rule"


def test_parser_accepts_exact_code_fallback() -> None:
    module = _module()
    decision = module.parse_review_response(
        "qualification:1",
        allowed_codes=module.METHOD_RECLASS_CODES,
        candidate_count=1,
    )
    assert decision.accepted is True
    assert decision.code == "qualification"
    assert decision.candidate_index == 1


def test_parser_accepts_undetermined_with_candidate_zero() -> None:
    module = _module()
    decision = module.parse_review_response(
        '{"code": "undetermined", "candidate": 0}',
        allowed_codes=module.METHOD_RECLASS_CODES,
        candidate_count=3,
    )
    assert decision.accepted is True
    assert decision.code == "undetermined"
    assert decision.candidate_index == 0


def test_copilot_high_upgrade_is_rejected() -> None:
    module = _module()
    decision = module.parse_review_response(
        '{"code": "high", "candidate": 1}',
        allowed_codes=module.COPILOT_RISK_CODES,
        candidate_count=1,
        current_code="caution",
    )
    assert decision.accepted is False


def test_llm_exception_keeps_rule_result() -> None:
    module = _module()

    class Reviewer:
        name = "fake"

        def review(self, request: object) -> object:
            raise TimeoutError("시간 초과")

    request = module.ReviewRequest(
        domain="method_reclass",
        rule_version="r1",
        rule_verdict="undetermined",
        allowed_codes=module.METHOD_RECLASS_CODES,
        candidates=(
            module.ReviewCandidate(
                index=1,
                text="적격심사를 적용합니다.",
                location={"location": "문단 1"},
                rule_ids=("D1",),
                score=100,
            ),
        ),
        max_output_tokens=128,
    )
    decision = module.review_hold_request(request, Reviewer())
    assert decision.accepted is False
    assert decision.method == "rule"
    assert decision.raw


def test_runtime_jsonl_is_idempotent(tmp_path: Path) -> None:
    module = _module()
    record = _record(
        module,
        notice_key="notice-1",
        code="qualification",
        accepted=True,
    )
    path = tmp_path / "method_reclass_r1.jsonl"
    assert module.append_runtime_records(path, [record]) == 1
    assert module.append_runtime_records(path, [record]) == 0
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["notice_key"] == "notice-1"
    assert rows[0]["accepted"] is True
    assert rows[0]["prompt_version"] == module.PROMPT_VERSION


def test_evaluation_thresholds_and_shadow_only() -> None:
    module = _module()
    decisions = [
        _record(module, notice_key="n1", code="qualification", accepted=True),
        _record(module, notice_key="n2", code="not_qualification", accepted=True),
        _record(
            module,
            notice_key="n3",
            code=None,
            accepted=False,
            failure_type="parse",
        ),
    ]
    gold = [
        {"notice_key": "n1", "expected_code": "qualification"},
        {"notice_key": "n2", "expected_code": "not_qualification"},
    ]
    result = module.evaluate_against_gold(decisions, gold)
    assert result["status"] == "shadow_only"
    assert result["gold_count"] == 2
    assert result["thresholds"]["hold_precision"] == 0.90
    assert result["thresholds"]["hold_recall"] == 0.60
    assert result["thresholds"]["risk_downgrade_precision"] == 0.90
    assert result["thresholds"]["true_high_downgrades"] == 0
    assert result["thresholds"]["parse_failure_rate"] == 0.05


def test_rule_candidates_group_by_normalized_quote_and_require_two() -> None:
    module = _module()
    decisions = [
        _record(
            module,
            notice_key="n1",
            code="qualification",
            accepted=True,
            quote="적격심사 90점 이상",
        ),
        _record(
            module,
            notice_key="n2",
            code="qualification",
            accepted=True,
            quote="적격심사 80점 이상",
        ),
        _record(
            module,
            notice_key="n3",
            code="qualification",
            accepted=True,
            quote="별도 문구 하나",
        ),
    ]
    result = module.rule_candidates(
        decisions,
        domain="method_reclass",
        rule_version="r1",
        output_path=None,
    )
    assert len(result) == 1
    assert result[0]["count"] == 2
    assert result[0]["conclusion"] == "qualification"
    assert result[0]["notice_keys"] == ["n1", "n2"]


def test_rule_candidates_writes_json_output(tmp_path: Path) -> None:
    module = _module()
    decisions = [
        _record(module, notice_key="n1", code="qualification", accepted=True),
        _record(module, notice_key="n2", code="qualification", accepted=True),
    ]
    output = tmp_path / "rule_candidates.json"
    result = module.rule_candidates(
        decisions,
        domain="method_reclass",
        rule_version="r1",
        output_path=output,
    )
    assert len(result) == 1
    assert json.loads(output.read_text(encoding="utf-8")) == result


def test_zero_candidate_does_not_call_reviewer() -> None:
    module = _module()
    calls: list[object] = []

    class Reviewer:
        name = "fake"

        def review(self, request: object) -> object:
            calls.append(request)
            raise AssertionError("후보가 없으면 호출되면 안 됩니다")

    request = module.ReviewRequest(
        domain="method_reclass",
        rule_version="r1",
        rule_verdict="undetermined",
        allowed_codes=module.METHOD_RECLASS_CODES,
        candidates=(),
        max_output_tokens=128,
    )
    decision = module.review_hold_request(request, Reviewer())
    assert calls == []
    assert decision.accepted is False


def test_engine_review_hold_keeps_original_verdict() -> None:
    module = _module()
    calls: list[object] = []

    class Reviewer:
        name = "fake"

        def review(self, request: object) -> object:
            calls.append(request)
            return module.ReviewDecision(
                code="qualification",
                candidate_index=1,
                raw="{}",
                method="llm_assist",
                accepted=True,
            )

    verdict = SimpleNamespace(verdict="undetermined", version="r1")
    candidate = module.ReviewCandidate(
        index=1,
        text="적격심사 근거",
        location={"location": "문단 1"},
        rule_ids=("D1",),
        score=100,
    )
    result = module.review_hold(verdict, [candidate], reviewer=Reviewer())
    assert result is verdict
    assert len(calls) == 1


def test_prompt_contains_only_selected_candidates() -> None:
    module = _module()
    request = module.ReviewRequest(
        domain="method_reclass",
        rule_version="r1",
        rule_verdict="undetermined",
        allowed_codes=module.METHOD_RECLASS_CODES,
        candidates=(
            module.ReviewCandidate(
                index=1,
                text="공개된 후보 문단",
                location={"file_name": "a.pdf", "location": "문단 1"},
                rule_ids=("D1",),
                score=100,
            ),
        ),
        max_output_tokens=128,
    )
    prompt = module.build_review_prompt(request)
    assert "공개된 후보 문단" in prompt
    assert "문서 전체 원문" not in prompt
    assert "다른 첨부 원문" not in prompt
    assert "후보 1" in prompt


def test_method_candidates_reuse_verdict_evidence() -> None:
    module = _module()
    segments = [
        SimpleNamespace(
            file_name="a.pdf",
            location="문단 1",
            text="공고의 목적은 다음과 같다.",
        ),
        SimpleNamespace(
            file_name="a.pdf",
            location="문단 2",
            text="이 공고는 물품구매 적격심사 기준으로 평가한다.",
        ),
        SimpleNamespace(
            file_name="a.pdf",
            location="문단 3",
            text="적격심사 통과점수는 80점이다.",
        ),
    ]
    verdict = SimpleNamespace(
        verdict="undetermined",
        reason="standard_only",
        standard_name=None,
        standard_issuer=None,
        standard_ref=None,
        rule_key=None,
        rule_id="D1_standard_only",
        pass_score=None,
        quote="이 공고는 물품구매 적격심사 기준으로 평가한다.",
        file_name="a.pdf",
        location="문단 2",
        quote_basis="exact",
        rule_version="r1",
    )
    candidates = module.method_reclass_candidates(segments, verdict)
    assert candidates
    assert len(candidates) <= 5
    assert all(len(candidate.text) <= 260 for candidate in candidates)
    assert all(candidate.index >= 1 for candidate in candidates)


def test_hold_review_evidence_returns_rule_citation_locations() -> None:
    from src.app.services.method_reclass_rules import TextSegment, hold_review_evidence

    segments = [
        TextSegment(
            file_name="입찰공고문.pdf",
            location="쪽 1",
            text="조달청 일반용역 적격심사 세부기준에 따른다.",
        )
    ]

    evidence = hold_review_evidence(segments)

    assert evidence.citations == (0,)
    assert evidence.mentions == ()


def test_method_candidates_use_only_rule_hold_review_evidence(
    monkeypatch: Any,
) -> None:
    module = _module()
    from src.app.services import method_reclass_rules

    segments = [
        SimpleNamespace(
            file_name="a.pdf",
            location="문단 1",
            text="문서 전체에서 찾은 적격심사 문자열",
        ),
        SimpleNamespace(
            file_name="a.pdf",
            location="문단 2",
            text="인접 문단",
        ),
        SimpleNamespace(
            file_name="a.pdf",
            location="문단 3",
            text="규칙 인용 근거",
        ),
    ]
    evidence = method_reclass_rules.HoldReviewEvidence(
        citations=(2,),
        mentions=(),
    )
    monkeypatch.setattr(
        method_reclass_rules,
        "hold_review_evidence",
        lambda texts: evidence,
    )
    verdict = SimpleNamespace(
        verdict="undetermined",
        reason="standard_only",
        standard_name=None,
        rule_id="D1_standard_only",
        quote="문서 전체에서 찾은 적격심사 문자열",
    )

    candidates = module.method_reclass_candidates(segments, verdict)

    assert candidates[0].text == "규칙 인용 근거"
    assert all("문서 전체에서 찾은" not in candidate.text for candidate in candidates)


def test_risk_candidates_use_sentence_window_and_rule_levels() -> None:
    module = _module()
    units = [
        SimpleNamespace(
            file_name="a.pdf",
            unit_type="pdfplumber",
            index=0,
            page_or_para=1,
            table_index=None,
            cell_index=None,
            text="지체상금 clause. 이전 문장입니다. 하루 3% 를 과다 부과할 수 있습니다.",
        )
    ]
    findings = [
        SimpleNamespace(
            level="high",
            clause="지체상금",
            quote="하루 3% 를 과다 부과할 수 있습니다.",
            location={"unit_type": "pdfplumber", "index": 0},
        ),
        SimpleNamespace(
            level="normal",
            clause="기타",
            quote="무시할 문장",
            location={"unit_type": "pdfplumber", "index": 0},
        ),
    ]
    candidates = module.copilot_risk_candidates(units, findings)
    assert len(candidates) == 1
    assert "이전 문장입니다" in candidates[0].text
    assert "하루 3%" in candidates[0].text
    assert candidates[0].location["clause"] == "지체상금"


def _script_module() -> Any:
    import importlib.util

    path = Path(__file__).parents[1] / "scripts/judge_llm_review.py"
    assert path.is_file(), "LLM 그림자 검토 실행기가 있어야 합니다"
    spec = importlib.util.spec_from_file_location("judge_llm_review_script", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_text_cache(cache_dir: Path, bid_no: str, order: str, texts: list[str]) -> None:
    import gzip

    units = [[f"공고문.pdf#쪽 {index + 1}", text] for index, text in enumerate(texts)]
    payload = json.dumps({"units": units}, ensure_ascii=False).encode("utf-8")
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{bid_no}_{order}.json.gz").write_bytes(gzip.compress(payload))


def test_method_items_fall_back_to_reclass_text_cache(tmp_path: Path) -> None:
    script = _script_module()
    _write_text_cache(
        tmp_path,
        "R26BK00000001",
        "000",
        ["조달청 일반용역 적격심사 세부기준에 따른다.", "적격심사 통과점수는 80점이다."],
    )
    row = SimpleNamespace(
        bid_ntce_no="R26BK00000001",
        bid_ntce_ord="000",
        file_id=None,
        verdict="undetermined",
        reason="stored_rule_result",
        standard_name=None,
        standard_issuer=None,
        standard_ref=None,
        rule_key=None,
        pass_score=None,
        quote="",
        location="",
        rule_version="r14",
    )

    class Session:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(scalars=lambda: [row])

    items = script._method_items(Session(), 10, tmp_path)

    assert len(items) == 1
    assert items[0]["notice_key"] == "R26BK00000001:000"
    assert items[0]["candidates"], "텍스트 캐시 문단으로 후보를 만들어야 합니다"
    assert items[0]["document_units"] == 2


def test_judge_results_payload_keeps_rule_verdict_and_candidates() -> None:
    script = _script_module()
    module = _module()
    candidate = module.ReviewCandidate(
        index=1,
        text="조달청 일반용역 적격심사 세부기준에 따른다.",
        location={"file_name": "공고문.pdf", "location": "쪽 1"},
        rule_ids=("D1_standard_only",),
        score=90,
    )
    item = {
        "notice_key": "R26BK00000001:000",
        "domain": "method_reclass",
        "rule_version": "r14",
        "rule_verdict": "undetermined",
        "allowed_codes": ("reclass", "undetermined"),
        "candidates": (candidate,),
        "fallback_quote": "",
        "fallback_location": {"location": "쪽 1"},
        "document_units": 2,
    }
    record = _record(module, notice_key="R26BK00000001:000", code="reclass", accepted=True)
    record = module.ReviewRecord(
        notice_key=record.notice_key,
        domain=record.domain,
        rule_version="r14",
        rule_verdict="undetermined",
        decision=record.decision,
        quote=candidate.text,
        model=record.model,
        prompt_version=record.prompt_version,
        timestamp=record.timestamp,
        failure_type=None,
        attempted=True,
    )

    payload = script.judge_results_payload(
        [item], [record], domain="method_reclass", rule_version="r14"
    )

    entry = payload["results"]["R26BK00000001:000"]
    assert entry["actual"] == "undetermined"
    assert entry["verdict"] == "undetermined"
    assert entry["candidates"][0]["text"] == candidate.text
    assert entry["candidates"][0]["location"]["file_name"] == "공고문.pdf"
    assert entry["attempted"] is True
    assert entry["llm"]["code"] == "reclass"
    assert payload["with_candidates"] == 1


def test_judge_results_payload_keeps_fallback_quote_as_finding() -> None:
    script = _script_module()
    module = _module()
    item = {
        "notice_key": "R26BK00000002:000",
        "domain": "method_reclass",
        "rule_version": "r14",
        "rule_verdict": "undetermined",
        "allowed_codes": ("reclass", "undetermined"),
        "candidates": (),
        "fallback_quote": "조달청 일반용역 적격심사 세부기준에 따른다.",
        "fallback_location": {"location": "쪽 1"},
        "document_units": 0,
    }
    record = _record(
        module,
        notice_key="R26BK00000002:000",
        code=None,
        accepted=False,
        quote=item["fallback_quote"],
    )

    payload = script.judge_results_payload(
        [item], [record], domain="method_reclass", rule_version="r14"
    )

    entry = payload["results"]["R26BK00000002:000"]
    assert entry["candidates"] == []
    assert entry["findings"][0]["quote"] == item["fallback_quote"]
    assert payload["with_candidates"] == 0


def test_text_cache_states_are_reported_per_notice(tmp_path: Path, monkeypatch: Any) -> None:
    """캐시 부재·손상·형식 오류를 공고별 상태와 건수로 남긴다."""
    import contextlib
    import gzip
    import io
    import sys

    from src.app import core as app_core
    from src.app.services.method_reclass_rules import RULE_VERSION
    from src.rag import llm as rag_llm

    script = _script_module()
    cache_dir = tmp_path / "texts"
    cache_dir.mkdir()
    _write_text_cache(
        cache_dir,
        "R26BK00000001",
        "000",
        ["조달청 일반용역 적격심사 세부기준에 따른다."],
    )
    (cache_dir / "R26BK00000003_000.json.gz").write_bytes(b"broken gzip payload")
    (cache_dir / "R26BK00000004_000.json.gz").write_bytes(
        gzip.compress(json.dumps({"units": {"text": "형식 오류"}}).encode("utf-8"))
    )
    rows = [
        SimpleNamespace(
            bid_ntce_no=bid_no,
            bid_ntce_ord="000",
            file_id=None,
            verdict="undetermined",
            reason="stored_rule_result",
            standard_name=None,
            standard_issuer=None,
            standard_ref=None,
            rule_key=None,
            pass_score=None,
            quote="",
            location="",
            rule_version=RULE_VERSION,
        )
        for bid_no in (
            "R26BK00000001",
            "R26BK00000002",
            "R26BK00000003",
            "R26BK00000004",
        )
    ]

    class Session:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(scalars=lambda: list(rows))

    class FakeOllama:
        model = "fake-ollama"

        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def available(self) -> bool:
            return True

        def generate(self, *_args: Any, **_kwargs: Any) -> str:
            return '{"code": "not_qualification", "candidate": 1}'

    monkeypatch.setattr(app_core.db, "SessionLocal", lambda: Session())
    monkeypatch.setattr(rag_llm, "OllamaBackend", FakeOllama)
    output_dir = tmp_path / "out"
    judge_results_path = tmp_path / "rule_judge_results.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "judge_llm_review.py",
            "--domain",
            "method_reclass",
            "--output-dir",
            str(output_dir),
            "--judge-results",
            str(judge_results_path),
            "--text-cache",
            str(cache_dir),
        ],
    )
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert script.main() == 0
    summary = json.loads(buffer.getvalue())

    assert summary.get("cache_states") == {
        "ok": 1,
        "missing": 1,
        "corrupt": 1,
        "bad_format": 1,
        "not_used": 0,
    }
    assert summary.get("cache_unusable") == 3
    runtime_rows = [
        json.loads(line)
        for line in Path(str(summary["runtime_path"])).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert {str(row["notice_key"]): row.get("cache_state") for row in runtime_rows} == {
        "R26BK00000001:000": "ok",
        "R26BK00000002:000": "missing",
        "R26BK00000003:000": "corrupt",
        "R26BK00000004:000": "bad_format",
    }
    judge_results = json.loads(judge_results_path.read_text(encoding="utf-8"))
    assert {key: entry.get("cache_state") for key, entry in judge_results["results"].items()} == {
        "R26BK00000001:000": "ok",
        "R26BK00000002:000": "missing",
        "R26BK00000003:000": "corrupt",
        "R26BK00000004:000": "bad_format",
    }


def _write_cache_units(cache_dir: Path, bid_no: str, order: str, units: object) -> None:
    import gzip

    payload = json.dumps({"units": units}, ensure_ascii=False).encode("utf-8")
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{bid_no}_{order}.json.gz").write_bytes(gzip.compress(payload))


@pytest.mark.parametrize(
    ("units", "expected_state", "expected_segments"),
    [
        (None, "bad_format", 0),
        ([None], "bad_format", 0),
        ([[]], "bad_format", 0),
        ([["공고문.pdf#쪽 1"]], "bad_format", 0),
        (
            [["공고문.pdf#쪽 1", "적격심사 기준에 따른다.", "비정상 추가 필드"]],
            "bad_format",
            0,
        ),
        ([[1, 2]], "bad_format", 0),
        ([], "bad_format", 0),
        ([["공고문.pdf#쪽 1", "   "]], "bad_format", 0),
        ([["공고문.pdf#쪽 1", "적격심사 기준에 따른다."], None], "bad_format", 0),
        (
            [
                ["공고문.pdf#쪽 1", "적격심사 기준에 따른다."],
                [["공고문.pdf#쪽 2", "통과점수는 80점이다."]],
            ],
            "bad_format",
            0,
        ),
        ([["공고문.pdf#쪽 1", "적격심사 기준에 따른다."]], "ok", 1),
    ],
)
def test_text_cache_units_must_all_be_location_content_pairs(
    tmp_path: Path,
    units: object,
    expected_state: str,
    expected_segments: int,
) -> None:
    """units 항목이 하나라도 [location, content] 쌍이 아니면 그 공고는 bad_format 이다."""
    script = _script_module()
    _write_cache_units(tmp_path, "R26BK00000009", "000", units)

    segments, state = script._cached_segments(tmp_path, "R26BK00000009", "000")

    assert state == expected_state
    assert len(segments) == expected_segments


def test_cache_unit_with_extra_field_is_not_a_pair(tmp_path: Path) -> None:
    """길이 3 이상 unit 은 앞 두 필드만 쓰지 않고 형식 오류로 본다."""
    script = _script_module()

    assert script._cache_unit_pair(["공고문.pdf#쪽 1", "적격심사 기준에 따른다.", "추가"]) is None
    assert script._cache_unit_pair(("공고문.pdf#쪽 1", "적격심사 기준에 따른다.", None)) is None
    assert script._cache_unit_pair(("공고문.pdf#쪽 1", "적격심사 기준에 따른다.")) == (
        "공고문.pdf#쪽 1",
        "적격심사 기준에 따른다.",
    )

    _write_cache_units(
        tmp_path,
        "R26BK00000010",
        "000",
        [["공고문.pdf#쪽 1", "적격심사 기준에 따른다.", "비정상 추가 필드"]],
    )
    segments, state = script._cached_segments(tmp_path, "R26BK00000010", "000")

    assert state == "bad_format"
    assert segments == []


def test_corrupted_units_are_not_rewritten_as_ok_cache_state(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """손상된 캐시는 정상으로 집계되지 않고 요약·판정 결과에 bad_format 으로 남는다."""
    import contextlib
    import io
    import sys

    from src.app import core as app_core
    from src.app.services.method_reclass_rules import RULE_VERSION
    from src.rag import llm as rag_llm

    script = _script_module()
    cache_dir = tmp_path / "texts"
    _write_text_cache(
        cache_dir,
        "R26BK00000001",
        "000",
        ["조달청 일반용역 적격심사 세부기준에 따른다."],
    )
    _write_cache_units(
        cache_dir,
        "R26BK00000005",
        "000",
        [["공고문.pdf#쪽 1", "적격심사 기준에 따른다."], None],
    )
    rows = [
        SimpleNamespace(
            bid_ntce_no=bid_no,
            bid_ntce_ord="000",
            file_id=None,
            verdict="undetermined",
            reason="stored_rule_result",
            standard_name=None,
            standard_issuer=None,
            standard_ref=None,
            rule_key=None,
            pass_score=None,
            quote="",
            location="",
            rule_version=RULE_VERSION,
        )
        for bid_no in ("R26BK00000001", "R26BK00000005")
    ]

    class Session:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(scalars=lambda: list(rows))

    class FakeOllama:
        model = "fake-ollama"

        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def available(self) -> bool:
            return True

        def generate(self, *_args: Any, **_kwargs: Any) -> str:
            return '{"code": "not_qualification", "candidate": 1}'

    monkeypatch.setattr(app_core.db, "SessionLocal", lambda: Session())
    monkeypatch.setattr(rag_llm, "OllamaBackend", FakeOllama)
    output_dir = tmp_path / "out"
    judge_results_path = tmp_path / "rule_judge_results.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "judge_llm_review.py",
            "--domain",
            "method_reclass",
            "--output-dir",
            str(output_dir),
            "--judge-results",
            str(judge_results_path),
            "--text-cache",
            str(cache_dir),
        ],
    )
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert script.main() == 0
    summary = json.loads(buffer.getvalue())

    assert summary.get("cache_states", {}).get("bad_format") == 1
    assert summary.get("cache_unusable") == 1
    runtime_rows = [
        json.loads(line)
        for line in Path(str(summary["runtime_path"])).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert {str(row["notice_key"]): row.get("cache_state") for row in runtime_rows} == {
        "R26BK00000001:000": "ok",
        "R26BK00000005:000": "bad_format",
    }
    judge_results = json.loads(judge_results_path.read_text(encoding="utf-8"))
    assert judge_results["results"]["R26BK00000005:000"]["cache_state"] == "bad_format"
    assert judge_results["results"]["R26BK00000005:000"]["candidates"] == []
