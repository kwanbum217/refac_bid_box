#!/usr/bin/env python3
"""규칙 보류 건에 대한 LLM 그림자 검토 배치 실행기."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.reclass_batch import cache_unit_pair, cache_unit_pairs  # noqa: E402
from scripts.text_store import (  # noqa: E402
    DEFAULT_TEXT_STORE,
    find_notice_file,
    read_payload,
    resolve_text_store_root,
)
from src.app.services.judge import llm_review  # noqa: E402

# 캐시를 쓰는 쪽(scripts/reclass_batch.py)의 형식 정의를 그대로 노출한다.
_cache_unit_pair = cache_unit_pair


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--domain",
        choices=("method_reclass", "copilot_risk"),
        required=True,
        help="그림자 검토 대상 영역",
    )
    parser.add_argument("--limit", type=int, default=100, help="최대 검토 건수")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data/judge_llm_review"),
        help="런타임 JSONL 출력 디렉터리",
    )
    parser.add_argument(
        "--provider",
        choices=("ollama", "jev"),
        default="ollama",
        help="검토 백엔드. jev 는 TypeSafe 판정 API(TYPESAFE_API_KEY 필요, 적격심사 영역만)",
    )
    parser.add_argument("--max-output-tokens", type=int, default=256)
    parser.add_argument(
        "--text-cache",
        type=Path,
        default=DEFAULT_TEXT_CACHE,
        help=(
            "공고 첨부 텍스트 저장소. 기본은 주 저장소 data/text_store 이며 "
            "notices/ 새 배치를 먼저, 옛 평면 배치를 그다음 읽는다"
        ),
    )
    parser.add_argument(
        "--confirmed-sample",
        type=int,
        default=0,
        help="규칙 확정 건 표본 수. Jev 가 높은 확신도로 반대하면 골드 투표 대상에 넣는다",
    )
    parser.add_argument(
        "--confirmed-seed",
        type=int,
        default=None,
        help="확정 건 표본 시드(기본: 오늘 날짜 YYYYMMDD)",
    )
    parser.add_argument(
        "--disagreement-min-confidence",
        type=float,
        default=DISAGREEMENT_MIN_CONFIDENCE,
        help="확정 건 반대 판정을 골드 투표에 넣는 최소 확신도",
    )
    parser.add_argument(
        "--judge-results",
        type=Path,
        default=None,
        help="규칙 판정 결과 JSON 출력 경로(기본: output-dir/rule_judge_results.json)",
    )
    return parser.parse_args()


CONFIRMED_VERDICTS = ("qualification", "not_qualification")
CACHE_OK = "ok"
# 2026-12-06 0단계 실측에서 Jev 확신도 0.85 이상 결정의 정확도가 0.98 이었다.
DISAGREEMENT_MIN_CONFIDENCE = 0.85
SOURCE_CONFIRMED_DISAGREEMENT = "confirmed_disagreement"
CACHE_MISSING = "missing"
CACHE_CORRUPT = "corrupt"
CACHE_BAD_FORMAT = "bad_format"
CACHE_NOT_USED = "not_used"
CACHE_STATES = (CACHE_OK, CACHE_MISSING, CACHE_CORRUPT, CACHE_BAD_FORMAT, CACHE_NOT_USED)
CACHE_UNUSABLE_STATES = (CACHE_MISSING, CACHE_CORRUPT, CACHE_BAD_FORMAT)
DEFAULT_TEXT_CACHE = DEFAULT_TEXT_STORE
"""``--text-cache`` 기본값. 주 저장소 공유 텍스트 저장소(``data/text_store``)다."""


def _cached_segments(cache_dir: Path, bid_ntce_no: str, bid_ntce_ord: str) -> tuple[list[Any], str]:
    """공고 첨부 텍스트 저장소에서 공고 문단과 캐시 상태를 읽는다.

    ``notice_method_reclassifications.file_id``는 적재기가 채우지 않으므로
    적재된 첨부 텍스트만으로는 후보 문단을 만들 수 없다. 저장소의 공고 텍스트를
    같은 키로 읽어 후보 근거를 확보한다. 경로 해석은
    ``scripts.text_store.find_notice_file`` 하나만 쓴다. 그래서 주 저장소 공유
    저장소(``notices/<공고번호>_<차수>.json.gz``)와 옛 평면 배치(``--text-cache``
    로 옛 디렉터리를 준 경우)를 모두 읽고, 둘 다 있으면 새 배치를 쓴다. 캐시
    파일 부재, 압축·JSON 손상, ``units`` 형식 정의는 캐시를 쓰는
    ``scripts/reclass_batch.py`` 가 정본이며 이 파일은 그 정의를 그대로 쓴다.
    ``units`` 가 비었거나 항목 하나라도 ``[location, content]`` 쌍이 아니면 정상
    항목만 골라 쓰지 않고 그 공고 전체를 ``bad_format`` 으로 돌린다.
    """
    from src.app.services.method_reclass_rules import TextSegment

    path = find_notice_file(cache_dir, bid_ntce_no, bid_ntce_ord)
    if path is None:
        return [], CACHE_MISSING
    payload = read_payload(path)
    if payload is None:
        return [], CACHE_CORRUPT
    pairs = cache_unit_pairs(payload.get("units") if isinstance(payload, dict) else None)
    if pairs is None:
        return [], CACHE_BAD_FORMAT
    segments: list[TextSegment] = []
    for location, text in pairs:
        file_name, separator, place = location.rpartition("#")
        if not separator:
            file_name, place = location, ""
        segments.append(TextSegment(file_name=file_name, location=place, text=text))
    return segments, CACHE_OK


def _stored_segments(
    session: Any,
    file_id: int | None,
) -> tuple[list[Any], list[SimpleNamespace]]:
    from src.app.models.attachments import BidAttachmentFile, BidAttachmentText
    from src.app.services.method_reclass_rules import TextSegment

    if file_id is None:
        return [], []
    file = session.get(BidAttachmentFile, file_id)
    if file is None:
        return [], []
    texts = session.execute(
        select(BidAttachmentText)
        .where(BidAttachmentText.file_id == file_id)
        .order_by(BidAttachmentText.page_or_para, BidAttachmentText.id)
    ).scalars()
    segments: list[TextSegment] = []
    units: list[SimpleNamespace] = []
    for index, item in enumerate(texts):
        location = (
            f"문단 {item.page_or_para}" if item.page_or_para is not None else f"문단 {index + 1}"
        )
        segments.append(TextSegment(file_name=file.file_name, location=location, text=item.text))
        units.append(
            SimpleNamespace(
                file_name=file.file_name,
                unit_type=item.extractor,
                index=index,
                page_or_para=item.page_or_para,
                table_index=None,
                cell_index=None,
                text=item.text,
            )
        )
    return segments, units


def _confirmed_rows(session: Any, sample: int, seed: int) -> list[Any]:
    """규칙 확정 건(적격·비적격)에서 시드 고정 무작위 표본을 고른다."""
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import RULE_VERSION as method_rule_version

    if sample <= 0:
        return []
    ids = list(
        session.execute(
            select(NoticeMethodReclassification.id)
            .where(
                NoticeMethodReclassification.rule_version == method_rule_version,
                NoticeMethodReclassification.verdict.in_(CONFIRMED_VERDICTS),
            )
            .order_by(NoticeMethodReclassification.id)
        ).scalars()
    )
    chosen = sorted(random.Random(seed).sample(ids, min(sample, len(ids))))  # noqa: S311 표본 재현용  # nosec B311
    if not chosen:
        return []
    return list(
        session.execute(
            select(NoticeMethodReclassification)
            .where(NoticeMethodReclassification.id.in_(chosen))
            .order_by(NoticeMethodReclassification.id)
        ).scalars()
    )


def _method_items(
    session: Any,
    limit: int,
    text_cache: Path,
    *,
    confirmed_sample: int = 0,
    confirmed_seed: int = 0,
) -> list[dict[str, object]]:
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import (
        RULE_VERSION as method_rule_version,
    )
    from src.app.services.method_reclass_rules import (
        ReclassVerdict,
    )

    rows = list(
        session.execute(
            select(NoticeMethodReclassification)
            .where(
                NoticeMethodReclassification.rule_version == method_rule_version,
                NoticeMethodReclassification.verdict == "undetermined",
            )
            .order_by(NoticeMethodReclassification.id)
            .limit(limit)
        ).scalars()
    )
    rows.extend(_confirmed_rows(session, confirmed_sample, confirmed_seed))
    items: list[dict[str, object]] = []
    for row in rows:
        segments, _units = _stored_segments(session, row.file_id)
        cache_state = CACHE_NOT_USED
        if not segments:
            segments, cache_state = _cached_segments(text_cache, row.bid_ntce_no, row.bid_ntce_ord)
        verdict = ReclassVerdict(
            verdict=row.verdict,
            reason="stored_rule_result",
            standard_name=row.standard_name,
            standard_issuer=row.standard_issuer,
            standard_ref=row.standard_ref,
            rule_key=row.rule_key,
            rule_id=None,
            pass_score=row.pass_score,
            quote=row.quote,
            file_name=None,
            location=row.location,
            quote_basis=None,
            rule_version=row.rule_version,
        )
        candidates = llm_review.method_reclass_candidates(segments, verdict)
        items.append(
            {
                "notice_key": f"{row.bid_ntce_no}:{row.bid_ntce_ord}",
                "domain": "method_reclass",
                "rule_version": row.rule_version,
                "rule_verdict": row.verdict,
                "allowed_codes": llm_review.METHOD_RECLASS_CODES,
                "candidates": candidates,
                "fallback_quote": row.quote or "",
                "fallback_location": {"location": row.location} if row.location else {},
                "document_units": len(segments),
                "cache_state": cache_state,
                "confirmed": row.verdict in CONFIRMED_VERDICTS,
            }
        )
    return items


def _risk_items(session: Any, limit: int) -> list[dict[str, object]]:
    from src.app.models.attachments import BidRiskFinding
    from src.app.services.copilot.risk_scan import RULE_VERSION as risk_rule_version

    rows = session.execute(
        select(BidRiskFinding)
        .where(
            BidRiskFinding.rule_version == risk_rule_version,
            BidRiskFinding.level.in_(("high", "caution")),
        )
        .order_by(BidRiskFinding.id)
        .limit(limit)
    ).scalars()
    grouped: dict[tuple[str, str, int | None], list[Any]] = defaultdict(list)
    for row in rows:
        grouped[(row.bid_ntce_no, row.bid_ntce_ord, row.file_id)].append(row)
    items: list[dict[str, object]] = []
    for (bid_no, order, file_id), findings in grouped.items():
        _segments, units = _stored_segments(session, file_id)
        candidates = llm_review.copilot_risk_candidates(units, findings)
        items.append(
            {
                "notice_key": f"{bid_no}:{order}",
                "domain": "copilot_risk",
                "rule_version": risk_rule_version,
                "rule_verdict": str(findings[0].level),
                "allowed_codes": llm_review.COPILOT_RISK_CODES,
                "candidates": candidates,
                "fallback_quote": findings[0].quote or "",
                "fallback_location": {},
                "cache_state": CACHE_NOT_USED,
            }
        )
    return items


def _quote_for_candidate(
    candidates: tuple[llm_review.ReviewCandidate, ...],
    candidate_index: int | None,
    fallback: str,
) -> str:
    if candidate_index:
        for candidate in candidates:
            if candidate.index == candidate_index:
                return candidate.text
    return fallback


def _run_item(
    item: dict[str, object],
    reviewer: llm_review.HoldReviewer,
) -> llm_review.ReviewRecord:
    raw_candidates = item["candidates"]
    raw_codes = item["allowed_codes"]
    if not isinstance(raw_candidates, tuple) or not isinstance(raw_codes, (tuple, list)):
        raise TypeError("후보 형식이 잘못되었습니다")
    candidates = tuple(
        candidate
        for candidate in raw_candidates
        if isinstance(candidate, llm_review.ReviewCandidate)
    )
    request = llm_review.ReviewRequest(
        domain=str(item["domain"]),
        rule_version=str(item["rule_version"]),
        rule_verdict="undetermined" if item.get("confirmed") else str(item["rule_verdict"]),
        allowed_codes=tuple(str(code) for code in raw_codes),
        candidates=candidates,
    )
    # 확정 건은 규칙 판정을 가려 보류처럼 묻는다. 기록에는 실제 규칙 판정을 남긴다.
    decision = llm_review.review_hold_request(request, reviewer)
    failure_type: str | None = None
    if not decision.accepted and decision.raw:
        failure_type = "llm_error" if decision.raw.startswith("llm_error:") else "parse"
    return llm_review.ReviewRecord(
        notice_key=str(item["notice_key"]),
        domain=request.domain,
        rule_version=request.rule_version,
        rule_verdict=str(item["rule_verdict"]),
        decision=decision,
        quote=_quote_for_candidate(
            candidates, decision.candidate_index, str(item["fallback_quote"])
        ),
        model=reviewer.name,
        prompt_version=str(getattr(reviewer, "prompt_version", llm_review.PROMPT_VERSION)),
        timestamp=datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds"),
        failure_type=failure_type,
        attempted=bool(candidates),
        cache_state=str(item.get("cache_state") or "") or None,
    )


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def cache_state_counts(items: list[dict[str, object]]) -> dict[str, int]:
    """공고별 텍스트 캐시 상태를 상태별 건수로 집계한다."""
    counts: dict[str, int] = dict.fromkeys(CACHE_STATES, 0)
    for item in items:
        state = str(item.get("cache_state") or "")
        if state in counts:
            counts[state] += 1
    return counts


def judge_results_payload(
    items: list[dict[str, object]],
    records: list[llm_review.ReviewRecord],
    *,
    domain: str,
    rule_version: str,
    disagreement_min_confidence: float = DISAGREEMENT_MIN_CONFIDENCE,
) -> dict[str, object]:
    """다음 단계가 읽는 규칙 판정 결과 매핑을 만든다.

    키는 공고 키이고, 값에는 규칙 확정 결과(``actual``)와 후보 문단, 보류 사유
    문구를 남긴다. LLM 결정은 그림자 기록으로만 덧붙이고 규칙 결과를 바꾸지 않는다.
    """
    by_key = {record.notice_key: record for record in records}
    results: dict[str, dict[str, object]] = {}
    with_candidates = 0
    attempted = 0
    disagreements = 0
    for item in items:
        key = str(item["notice_key"])
        record = by_key.get(key)
        if record is None:
            continue
        confirmed = bool(item.get("confirmed"))
        if confirmed and not _confident_disagreement(record, disagreement_min_confidence):
            continue
        raw_candidates = item["candidates"]
        candidates = [
            {
                "index": candidate.index,
                "text": candidate.text,
                "location": dict(candidate.location),
                "rule_ids": list(candidate.rule_ids),
                "score": candidate.score,
            }
            for candidate in raw_candidates
            if isinstance(candidate, llm_review.ReviewCandidate)
        ]
        entry: dict[str, object] = {
            "domain": record.domain,
            "rule_version": record.rule_version,
            # 확정 건은 투표자가 규칙 판정에 끌리지 않도록 보류로 가려 보낸다.
            # 골드 대조는 actual(실제 규칙 판정)로 한다.
            "verdict": "undetermined" if confirmed else record.rule_verdict,
            "actual": record.rule_verdict,
            "quote": record.quote,
            "location": dict(item.get("fallback_location") or {}),
            "candidates": candidates,
            "attempted": record.attempted,
            "cache_state": record.cache_state,
            "llm": {
                "model": record.model,
                "prompt_version": record.prompt_version,
                "code": record.decision.code,
                "candidate_index": record.decision.candidate_index,
                "accepted": record.decision.accepted,
                "failure_type": record.failure_type,
            },
        }
        if not candidates and record.quote.strip():
            entry["findings"] = [
                {
                    "quote": record.quote,
                    "location": dict(item.get("fallback_location") or {}),
                }
            ]
        if confirmed:
            entry["source"] = SOURCE_CONFIRMED_DISAGREEMENT
            entry["llm"]["confidence"] = record.decision.confidence  # type: ignore[index]
            disagreements += 1
        results[key] = entry
        if candidates:
            with_candidates += 1
        if record.attempted:
            attempted += 1
    return {
        "schema": "JUDGE_RULE_RESULTS_V1",
        "domain": domain,
        "rule_version": rule_version,
        "generated_at": datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds"),
        "items": len(results),
        "attempted": attempted,
        "with_candidates": with_candidates,
        "confirmed_disagreements": disagreements,
        "results": results,
    }


def _confident_disagreement(record: llm_review.ReviewRecord, min_confidence: float) -> bool:
    decision = record.decision
    return (
        decision.accepted
        and decision.code in CONFIRMED_VERDICTS
        and decision.code != record.rule_verdict
        and decision.confidence is not None
        and decision.confidence >= min_confidence
    )


def build_reviewer(
    provider: str,
    domain: str,
    max_output_tokens: int,
) -> tuple[llm_review.HoldReviewer | None, str]:
    """검토 백엔드를 만든다. 만들 수 없으면 (None, 사유)를 돌려준다."""
    if provider == "jev":
        from src.app.core.config import settings
        from src.app.services.judge.jev_review import JevHoldReviewer

        if domain != "method_reclass":
            return None, "jev 검토는 method_reclass 영역만 지원합니다."
        if not settings.TYPESAFE_API_KEY:
            return None, "TYPESAFE_API_KEY 가 설정되지 않았습니다."
        return JevHoldReviewer(settings.TYPESAFE_API_KEY), ""
    from src.rag.llm import OllamaBackend

    backend = OllamaBackend()
    if not backend.available():
        return None, "사용 가능한 Ollama 백엔드가 없습니다."
    return llm_review.LLMHoldReviewer(backend, max_output_tokens=max_output_tokens), ""


def main() -> int:
    args = _parse_args()
    from src.app.core.db import SessionLocal
    from src.app.services.copilot.risk_scan import RULE_VERSION as risk_rule_version
    from src.app.services.method_reclass_rules import RULE_VERSION as method_rule_version

    reviewer, error = build_reviewer(args.provider, args.domain, args.max_output_tokens)
    if reviewer is None:
        print(error, file=sys.stderr)
        return 2
    with SessionLocal() as session:
        if args.domain == "method_reclass":
            seed = args.confirmed_seed
            if seed is None:
                seed = int(datetime.now(UTC).strftime("%Y%m%d"))
            items = _method_items(
                session,
                args.limit,
                resolve_text_store_root(args.text_cache),
                confirmed_sample=args.confirmed_sample,
                confirmed_seed=seed,
            )
        else:
            items = _risk_items(session, args.limit)

    records = [_run_item(item, reviewer) for item in items]
    version = method_rule_version if args.domain == "method_reclass" else risk_rule_version
    runtime_path = llm_review.runtime_jsonl_path(
        args.domain,
        version,
        root=args.output_dir,
    )
    written = llm_review.append_runtime_records(runtime_path, records)
    candidates_path = args.output_dir / f"rule_candidates_{args.domain}_{version}.json"
    rule_candidates = llm_review.rule_candidates(
        records,
        domain=args.domain,
        rule_version=version,
        output_path=candidates_path,
    )
    judge_results_path = args.judge_results or (args.output_dir / "rule_judge_results.json")
    judge_results = judge_results_payload(
        items,
        records,
        domain=args.domain,
        rule_version=version,
        disagreement_min_confidence=args.disagreement_min_confidence,
    )
    _write_json(judge_results_path, judge_results)
    cache_counts = cache_state_counts(items)
    cache_unusable = sum(cache_counts[state] for state in CACHE_UNUSABLE_STATES)
    summary = {
        "domain": args.domain,
        "rule_version": version,
        "items": len(items),
        "written": written,
        "accepted": sum(record.decision.accepted for record in records),
        "runtime_path": str(runtime_path),
        "rule_candidates_path": str(candidates_path),
        "rule_candidate_count": len(rule_candidates),
        "judge_results_path": str(judge_results_path),
        "judge_results_items": int(judge_results["items"]),
        "judge_results_with_candidates": int(judge_results["with_candidates"]),
        "confirmed_sampled": sum(1 for item in items if item.get("confirmed")),
        "confirmed_disagreements": int(judge_results["confirmed_disagreements"]),
        "cache_states": cache_counts,
        "cache_checked": cache_counts[CACHE_OK] + cache_unusable,
        "cache_unusable": cache_unusable,
        "shadow_only": True,
        "provider": args.provider,
        "model": reviewer.name,
        "cost_usd": round(float(getattr(reviewer, "cost_usd", 0.0)), 6),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
