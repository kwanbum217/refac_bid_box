from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


def _script_module() -> Any:
    import importlib.util

    path = Path(__file__).parents[1] / "scripts/judge_llm_review.py"
    assert path.is_file(), "LLM 그림자 검토 실행기가 있어야 합니다"
    spec = importlib.util.spec_from_file_location("judge_llm_review_script", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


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
    confidence: float | None = None,
) -> Any:
    decision = module.ReviewDecision(
        code=code,
        candidate_index=1 if accepted else None,
        raw=code or "",
        method="llm_assist" if accepted else "rule",
        accepted=accepted,
        confidence=confidence,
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
        attempted=True,
    )


def _write_text_cache(cache_dir: Path, bid_no: str, order: str, texts: list[str]) -> None:
    import gzip

    units = [[f"공고문.pdf#쪽 {index + 1}", text] for index, text in enumerate(texts)]
    payload = json.dumps({"units": units}, ensure_ascii=False).encode("utf-8")
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"{bid_no}_{order}.json.gz").write_bytes(gzip.compress(payload))


def _make_confirmed_row(
    id_val: int,
    bid_no: str,
    verdict: str = "qualification",
) -> SimpleNamespace:
    return SimpleNamespace(
        id=id_val,
        bid_ntce_no=bid_no,
        bid_ntce_ord="000",
        file_id=None,
        verdict=verdict,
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


def _make_undetermined_row(
    id_val: int,
    bid_no: str,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=id_val,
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
        rule_version="r14",
    )


class _MockSelect:
    def __init__(self, where_clauses: list[str] | None = None):
        self.where_clauses = where_clauses or []

    def where(self, *clauses):
        new_clauses = self.where_clauses + [str(c) for c in clauses]
        return _MockSelect(new_clauses)

    def order_by(self, *args):
        return self

    def limit(self, n):
        return self


def test_confirmed_rows_empty_when_sample_zero() -> None:
    """표본 수가 0이면 빈 리스트를 반환한다."""
    script = _script_module()

    class Session:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(scalars=lambda: [])

    result = script._confirmed_rows(Session(), 0, 42)
    assert result == []


def test_confirmed_items_have_confirmed_flag_and_rule_verdict() -> None:
    """확정 건 아이템은 confirmed 플래그와 실제 규칙 판정을 가진다."""
    script = _script_module()
    cache_dir = Path("/tmp/test_judge_cache")
    _write_text_cache(
        cache_dir,
        "R26BK00000001",
        "000",
        ["조달청 일반용역 적격심사 세부기준에 따른다."],
    )
    confirmed_row = _make_confirmed_row(1, "R26BK00000001", "qualification")

    class Session:
        def execute(self, query: Any, **_kwargs: Any) -> Any:
            query_str = str(query)
            if "verdict = 'undetermined'" in query_str or "verdict == 'undetermined'" in query_str:
                # First query in _method_items: undetermined rows
                return SimpleNamespace(scalars=lambda: [])
            if "verdict IN" in query_str or "verdict.in_" in query_str:
                # First query in _confirmed_rows: IDs of confirmed rows
                return SimpleNamespace(scalars=lambda: [1])
            if "id IN" in query_str or "id.in_" in query_str:
                # Second query in _confirmed_rows: full rows for chosen IDs
                return SimpleNamespace(scalars=lambda: [confirmed_row])
            return SimpleNamespace(scalars=lambda: [])

    items = script._method_items(Session(), 10, cache_dir, confirmed_sample=1, confirmed_seed=42)

    assert len(items) == 1
    assert items[0]["confirmed"] is True
    assert items[0]["rule_verdict"] == "qualification"
    assert items[0]["notice_key"] == "R26BK00000001:000"


def test_confident_disagreement_detects_high_confidence_opposite_verdict() -> None:
    """Jev 가 높은 확신도로 반대 판정하면 confident_disagreement 가 True 다."""
    script = _script_module()
    module = _module()

    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="not_qualification",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.90,
    )

    assert script._confident_disagreement(record, 0.85) is True
    assert script._confident_disagreement(record, 0.95) is False


def test_confident_disagreement_rejects_same_verdict() -> None:
    """같은 판정이면 confident_disagreement 가 False 다."""
    script = _script_module()
    module = _module()

    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="qualification",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.95,
    )

    assert script._confident_disagreement(record, 0.85) is False


def test_confident_disagreement_rejects_low_confidence() -> None:
    """확신도가 임계값 미만이면 confident_disagreement 가 False 다."""
    script = _script_module()
    module = _module()

    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="not_qualification",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.80,
    )

    assert script._confident_disagreement(record, 0.85) is False


def test_confident_disagreement_rejects_not_accepted() -> None:
    """수용되지 않은 결정이면 confident_disagreement 가 False 다."""
    script = _script_module()
    module = _module()

    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="not_qualification",
        accepted=False,
        rule_verdict="qualification",
        confidence=0.90,
    )

    assert script._confident_disagreement(record, 0.85) is False


def test_confident_disagreement_rejects_undetermined_code() -> None:
    """코드가 undetermined 면 confident_disagreement 가 False 다."""
    script = _script_module()
    module = _module()

    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="undetermined",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.95,
    )

    assert script._confident_disagreement(record, 0.85) is False


def test_judge_results_payload_confirmed_disagreement_has_undetermined_verdict_and_actual() -> None:
    """확신도 높은 반대 확정 건은 verdict=undetermined, actual=규칙판정, source=confirmed_disagreement 로 들어간다."""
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
        "rule_verdict": "qualification",
        "allowed_codes": ("reclass", "undetermined", "qualification", "not_qualification"),
        "candidates": (candidate,),
        "fallback_quote": "",
        "fallback_location": {"location": "쪽 1"},
        "document_units": 2,
        "confirmed": True,
    }
    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="not_qualification",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.90,
    )
    record = module.ReviewRecord(
        notice_key=record.notice_key,
        domain=record.domain,
        rule_version="r14",
        rule_verdict="qualification",
        decision=record.decision,
        quote=candidate.text,
        model=record.model,
        prompt_version=record.prompt_version,
        timestamp=record.timestamp,
        failure_type=None,
        attempted=True,
    )

    payload = script.judge_results_payload(
        [item],
        [record],
        domain="method_reclass",
        rule_version="r14",
        disagreement_min_confidence=0.85,
    )

    entry = payload["results"]["R26BK00000001:000"]
    assert entry["verdict"] == "undetermined"
    assert entry["actual"] == "qualification"
    assert entry["source"] == "confirmed_disagreement"
    assert entry["llm"]["confidence"] == 0.90
    assert entry["llm"]["code"] == "not_qualification"
    assert payload["confirmed_disagreements"] == 1


def test_judge_results_payload_confirmed_no_disagreement_excluded() -> None:
    """반대가 아니거나 확신도 낮은 확정 건은 judge_results 에 들어가지 않는다."""
    script = _script_module()
    module = _module()

    # 같은 판정 (반대 아님)
    item1 = {
        "notice_key": "R26BK00000001:000",
        "domain": "method_reclass",
        "rule_version": "r14",
        "rule_verdict": "qualification",
        "allowed_codes": ("reclass", "undetermined", "qualification", "not_qualification"),
        "candidates": (),
        "fallback_quote": "",
        "fallback_location": {},
        "document_units": 0,
        "confirmed": True,
    }
    record1 = _record(
        module,
        notice_key="R26BK00000001:000",
        code="qualification",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.95,
    )

    # 확신도 낮음
    item2 = {
        "notice_key": "R26BK00000002:000",
        "domain": "method_reclass",
        "rule_version": "r14",
        "rule_verdict": "qualification",
        "allowed_codes": ("reclass", "undetermined", "qualification", "not_qualification"),
        "candidates": (),
        "fallback_quote": "",
        "fallback_location": {},
        "document_units": 0,
        "confirmed": True,
    }
    record2 = _record(
        module,
        notice_key="R26BK00000002:000",
        code="not_qualification",
        accepted=True,
        rule_verdict="qualification",
        confidence=0.80,
    )

    payload = script.judge_results_payload(
        [item1, item2],
        [record1, record2],
        domain="method_reclass",
        rule_version="r14",
        disagreement_min_confidence=0.85,
    )

    assert "R26BK00000001:000" not in payload["results"]
    assert "R26BK00000002:000" not in payload["results"]
    assert payload["confirmed_disagreements"] == 0


def test_judge_results_payload_non_confirmed_items_included() -> None:
    """미확정(undetermined) 건은 정상적으로 judge_results 에 들어간다."""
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
        "allowed_codes": ("reclass", "undetermined", "qualification", "not_qualification"),
        "candidates": (candidate,),
        "fallback_quote": "",
        "fallback_location": {"location": "쪽 1"},
        "document_units": 2,
        "confirmed": False,
    }
    record = _record(
        module,
        notice_key="R26BK00000001:000",
        code="qualification",
        accepted=True,
        rule_verdict="undetermined",
        confidence=0.90,
    )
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
        [item],
        [record],
        domain="method_reclass",
        rule_version="r14",
        disagreement_min_confidence=0.85,
    )

    entry = payload["results"]["R26BK00000001:000"]
    assert entry["verdict"] == "undetermined"
    assert entry["actual"] == "undetermined"
    assert "source" not in entry
    assert payload["confirmed_disagreements"] == 0


def test_main_includes_confirmed_arguments(monkeypatch: Any, tmp_path: Path) -> None:
    """메인 함수가 확정 표본 인자를 받아 실행된다."""
    import contextlib
    import io
    import sys

    from src.app import core as app_core
    from src.rag import llm as rag_llm

    script = _script_module()
    cache_dir = tmp_path / "texts"
    _write_text_cache(
        cache_dir,
        "R26BK00000001",
        "000",
        ["조달청 일반용역 적격심사 세부기준에 따른다."],
    )
    _write_text_cache(
        cache_dir,
        "R26BK00000002",
        "000",
        ["조달청 일반용역 적격심사 세부기준에 따른다."],
    )
    undetermined_row = _make_undetermined_row(1, "R26BK00000001")
    confirmed_row = _make_confirmed_row(2, "R26BK00000002", "qualification")

    class Session:
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def execute(self, query: Any, **_kwargs: Any) -> Any:
            query_str = str(query)
            if "verdict = 'undetermined'" in query_str or "verdict == 'undetermined'" in query_str:
                # First query in _method_items: undetermined rows
                return SimpleNamespace(scalars=lambda: [undetermined_row])
            if "verdict IN" in query_str or "verdict.in_" in query_str:
                # First query in _confirmed_rows: IDs of confirmed rows
                return SimpleNamespace(scalars=lambda: [2])
            if "id IN" in query_str or "id.in_" in query_str:
                # Second query in _confirmed_rows: full rows for chosen IDs
                return SimpleNamespace(scalars=lambda: [confirmed_row])
            # Fallback for any other queries (e.g., stored_segments)
            return SimpleNamespace(scalars=lambda: [])

    class FakeOllama:
        model = "fake-ollama"

        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def available(self) -> bool:
            return True

        def generate(self, *_args: Any, **_kwargs: Any) -> str:
            return '{"code": "qualification", "candidate": 1}'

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
            "--confirmed-sample",
            "1",
            "--confirmed-seed",
            "12345",
            "--disagreement-min-confidence",
            "0.85",
        ],
    )
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert script.main() == 0
    summary = json.loads(buffer.getvalue())

    assert summary.get("confirmed_sampled") == 1
    assert summary.get("confirmed_disagreements") >= 0
    judge_results = json.loads(judge_results_path.read_text(encoding="utf-8"))
    assert judge_results["schema"] == "JUDGE_RULE_RESULTS_V1"
    assert "confirmed_disagreements" in judge_results


def test_autopilot_passes_confirmed_sample_only_when_configured(tmp_path) -> None:
    import pytest

    from tests.test_judge_autopilot_20261205 import _autopilot

    autopilot = _autopilot(tmp_path)
    seen: list[list[str]] = []

    def run(command, **_kwargs):
        seen.append([str(item) for item in command])
        raise RuntimeError("stop")

    autopilot._run = run
    with pytest.raises(RuntimeError):
        autopilot._stage_collect()
    # 설정이 없으면 기존 수집 명령과 같아야 한다.
    assert "--confirmed-sample" not in seen[0]

    seen.clear()
    autopilot.config["collect_confirmed_sample"] = 300
    with pytest.raises(RuntimeError):
        autopilot._stage_collect()
    argv = seen[0]
    assert argv[argv.index("--confirmed-sample") + 1] == "300"


def test_run_item_reviews_confirmed_item_with_blinded_verdict() -> None:
    from scripts import judge_llm_review as script
    from src.app.services.judge import llm_review

    seen: list[str] = []

    class Reviewer:
        name = "fake"
        prompt_version = "t"

        def review(self, request):
            seen.append(request.rule_verdict)
            return llm_review.ReviewDecision(
                code="qualification",
                candidate_index=1,
                raw="{}",
                method="fake",
                accepted=True,
                confidence=0.9,
            )

    candidate = llm_review.ReviewCandidate(
        index=1, text="적격심사로 낙찰자를 결정한다", location="a#1", rule_ids=(), score=1
    )
    item = {
        "notice_key": "R1:000",
        "domain": "method_reclass",
        "rule_version": "r15",
        "rule_verdict": "not_qualification",
        "allowed_codes": ("qualification", "not_qualification", "undetermined"),
        "candidates": (candidate,),
        "fallback_quote": "",
        "confirmed": True,
    }
    record = script._run_item(item, Reviewer())
    # 검토자는 규칙 판정을 보지 못하고, 기록에는 실제 규칙 판정이 남는다.
    assert seen == ["undetermined"]
    assert record.rule_verdict == "not_qualification"
    assert record.decision.accepted is True
    assert script._confident_disagreement(record, 0.85) is True
