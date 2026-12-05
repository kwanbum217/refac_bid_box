#!/usr/bin/env python3
"""규칙 보류 건에 대한 LLM 그림자 검토 배치 실행기."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select

from src.app.services.judge import llm_review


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
        choices=("ollama",),
        default="ollama",
        help="LLM 제공자. 그림자 실행은 Ollama로 고정합니다",
    )
    parser.add_argument("--max-output-tokens", type=int, default=256)
    return parser.parse_args()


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


def _method_items(session: Any, limit: int) -> list[dict[str, object]]:
    from src.app.models.method_reclass import NoticeMethodReclassification
    from src.app.services.method_reclass_rules import (
        RULE_VERSION as method_rule_version,
    )
    from src.app.services.method_reclass_rules import (
        ReclassVerdict,
    )

    rows = session.execute(
        select(NoticeMethodReclassification)
        .where(
            NoticeMethodReclassification.rule_version == method_rule_version,
            NoticeMethodReclassification.verdict == "undetermined",
        )
        .order_by(NoticeMethodReclassification.id)
        .limit(limit)
    ).scalars()
    items: list[dict[str, object]] = []
    for row in rows:
        segments, _units = _stored_segments(session, row.file_id)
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
    reviewer: llm_review.LLMHoldReviewer,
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
        rule_verdict=str(item["rule_verdict"]),
        allowed_codes=tuple(str(code) for code in raw_codes),
        candidates=candidates,
    )
    decision = llm_review.review_hold_request(request, reviewer)
    failure_type: str | None = None
    if not decision.accepted and decision.raw:
        failure_type = "llm_error" if decision.raw.startswith("llm_error:") else "parse"
    return llm_review.ReviewRecord(
        notice_key=str(item["notice_key"]),
        domain=request.domain,
        rule_version=request.rule_version,
        rule_verdict=request.rule_verdict,
        decision=decision,
        quote=_quote_for_candidate(
            candidates, decision.candidate_index, str(item["fallback_quote"])
        ),
        model=reviewer.name,
        prompt_version=llm_review.PROMPT_VERSION,
        timestamp=datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds"),
        failure_type=failure_type,
        attempted=bool(candidates),
    )


def main() -> int:
    args = _parse_args()
    from src.app.core.db import SessionLocal
    from src.app.services.copilot.risk_scan import RULE_VERSION as risk_rule_version
    from src.app.services.method_reclass_rules import RULE_VERSION as method_rule_version
    from src.rag.llm import OllamaBackend

    backend = OllamaBackend()
    if not backend.available():
        print("사용 가능한 Ollama 백엔드가 없습니다.", file=sys.stderr)
        return 2
    reviewer = llm_review.LLMHoldReviewer(
        backend,
        max_output_tokens=args.max_output_tokens,
    )
    with SessionLocal() as session:
        if args.domain == "method_reclass":
            items = _method_items(session, args.limit)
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
    summary = {
        "domain": args.domain,
        "rule_version": version,
        "items": len(items),
        "written": written,
        "accepted": sum(record.decision.accepted for record in records),
        "runtime_path": str(runtime_path),
        "rule_candidates_path": str(candidates_path),
        "rule_candidate_count": len(rule_candidates),
        "shadow_only": True,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
