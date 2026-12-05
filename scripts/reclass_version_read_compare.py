#!/usr/bin/env python3
"""재분류 판정의 전환 전후 조회 결과를 읽기 전용으로 비교한다.

기존 조회는 ``judged_at`` 기준 최신 행을 읽었지만, 전환 후 조회는
``method_reclass_rules.RULE_VERSION`` 행만 읽는다. 이 스크립트는 DB를 변경하지
않고 두 결과의 공고 수, verdict 차이, 승격 버전이 없는 공고의 원인 분류를 출력한다.

실행:
    uv run python scripts/reclass_version_read_compare.py
    uv run python scripts/reclass_version_read_compare.py --json
    uv run python scripts/reclass_version_read_compare.py --output comparison.json
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from src.app.core.db import SessionLocal
from src.app.models.bids import BidAnnouncement
from src.app.models.method_reclass import NoticeMethodReclassification
from src.app.services.method_reclass_rules import RULE_VERSION

NoticeKey = tuple[str, str]


def _row_key(row: Mapping[str, Any]) -> NoticeKey:
    return str(row["bid_ntce_no"]), str(row["bid_ntce_ord"])


def _legacy_latest(rows: Iterable[Mapping[str, Any]]) -> dict[NoticeKey, Mapping[str, Any]]:
    """버전 무관 ``judged_at`` 최신 행을 고른다. 전환 전 조회 재현용이다."""
    latest: dict[NoticeKey, Mapping[str, Any]] = {}
    for row in rows:
        key = _row_key(row)
        current = latest.get(key)
        if current is None or (row["judged_at"], int(row["id"])) > (
            current["judged_at"],
            int(current["id"]),
        ):
            latest[key] = row
    return latest


def _promoted_rows(
    rows: Iterable[Mapping[str, Any]], promoted_version: str
) -> dict[NoticeKey, Mapping[str, Any]]:
    """승격 버전 행만 고른다. 같은 키가 여러 개여도 판정 시각 최신 행을 쓴다."""
    promoted: dict[NoticeKey, Mapping[str, Any]] = {}
    for row in rows:
        if str(row["rule_version"]) != promoted_version:
            continue
        key = _row_key(row)
        current = promoted.get(key)
        if current is None or (row["judged_at"], int(row["id"])) > (
            current["judged_at"],
            int(current["id"]),
        ):
            promoted[key] = row
    return promoted


def compare_queries(rows: Sequence[Mapping[str, Any]], promoted_version: str) -> dict[str, Any]:
    """전환 전후 조회 결과를 공고 키 단위로 비교한다."""
    legacy = _legacy_latest(rows)
    promoted = _promoted_rows(rows, promoted_version)
    common = sorted(set(legacy) & set(promoted))
    removed = sorted(set(legacy) - set(promoted))
    added = sorted(set(promoted) - set(legacy))
    verdict_changed = [key for key in common if legacy[key]["verdict"] != promoted[key]["verdict"]]
    rule_key_changed = [
        key for key in common if legacy[key].get("rule_key") != promoted[key].get("rule_key")
    ]

    def verdict_counts(values: Iterable[Mapping[str, Any]]) -> dict[str, int]:
        return dict(sorted(Counter(str(row["verdict"]) for row in values).items()))

    return {
        "legacy_visible_notices": len(legacy),
        "promoted_visible_notices": len(promoted),
        "common_notices": len(common),
        "removed_by_promotion": len(removed),
        "added_by_promotion": len(added),
        "verdict_changed": len(verdict_changed),
        "rule_key_changed": len(rule_key_changed),
        "reason_counts": {
            "promoted_version_row_missing": len(removed),
            "verdict_changed": len(verdict_changed),
            "rule_key_changed": len(rule_key_changed),
        },
        "legacy_verdicts": verdict_counts(legacy.values()),
        "promoted_verdicts": verdict_counts(promoted.values()),
        "removed_verdicts": verdict_counts(legacy[key] for key in removed),
        "_legacy": legacy,
        "_promoted": promoted,
        "_removed": removed,
        "_verdict_changed": verdict_changed,
        "_rule_key_changed": rule_key_changed,
    }


def _raw_dict(raw_data: Any) -> dict[str, Any]:
    return raw_data if isinstance(raw_data, dict) else {}


def _has_document_url(raw_data: Mapping[str, Any]) -> bool:
    return bool(
        str(raw_data.get("ntceSpecDocUrl1") or "").strip()
        or str(raw_data.get("stdNtceDocUrl") or "").strip()
    )


def _target_orders(
    missing_rows: Sequence[Mapping[str, Any]],
    announcements: Sequence[Mapping[str, Any]],
    since: datetime,
) -> dict[NoticeKey, str | None]:
    """재판정 배치와 같은 선택 기준으로 대상 차수를 구한다.

    배치 스크립트는 업무구분, 낙찰방법 코드, 문서 URL이 있는 행 중 공고번호별
    가장 큰 차수를 선택한다. ``since`` 이전 공고는 대상에서 제외한다.
    """
    rows_by_bid: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in announcements:
        rows_by_bid[str(row["bid_ntce_no"])].append(row)

    orders: dict[NoticeKey, str | None] = {}
    for legacy in missing_rows:
        key = _row_key(legacy)
        category = str(legacy["category"])
        source_code = str(legacy["source_method_code"] or "")
        candidates = []
        for announcement in rows_by_bid.get(key[0], []):
            if str(announcement["category"]) != category:
                continue
            if announcement["bid_ntce_dt"] is not None and announcement["bid_ntce_dt"] < since:
                continue
            raw_data = _raw_dict(announcement["raw_data"])
            if str(raw_data.get("sucsfbidMthdCd") or "") != source_code:
                continue
            if not _has_document_url(raw_data):
                continue
            candidates.append(str(announcement["bid_ntce_ord"]))
        orders[key] = max(candidates) if candidates else None
    return orders


def classify_missing_promoted(
    rows: Sequence[Mapping[str, Any]],
    promoted_version: str,
    announcements: Sequence[Mapping[str, Any]],
    since: datetime,
) -> dict[str, Any]:
    """승격 버전이 없는 공고를 DB에서 확인 가능한 직접 원인으로 분류한다."""
    grouped: dict[NoticeKey, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[_row_key(row)].append(row)

    missing = sorted(
        key
        for key, values in grouped.items()
        if not any(str(row["rule_version"]) == promoted_version for row in values)
    )
    missing_rows = [
        max(grouped[key], key=lambda row: (row["judged_at"], int(row["id"]))) for key in missing
    ]
    orders = _target_orders(missing_rows, announcements, since)

    details = []
    for key in missing:
        values = grouped[key]
        legacy = max(values, key=lambda row: (row["judged_at"], int(row["id"])))
        target_order = orders[key]
        versions = sorted({str(row["rule_version"]) for row in values})
        if target_order is None:
            cause = "eligible_announcement_missing"
        elif target_order != key[1]:
            cause = "superseded_by_later_eligible_order"
        elif (
            len(versions) == 1
            and str(legacy["verdict"]) == "undetermined"
            and not str(legacy.get("quote") or "").strip()
        ):
            cause = "rejudge_text_cache_result_missing"
        elif len(versions) == 1:
            cause = "single_legacy_version_only"
        else:
            cause = "promotion_chain_incomplete"
        details.append(
            {
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "category": str(legacy["category"]),
                "source_method_code": str(legacy["source_method_code"] or ""),
                "legacy_verdict": str(legacy["verdict"]),
                "legacy_versions": versions,
                "legacy_quote_present": bool(str(legacy.get("quote") or "").strip()),
                "text_cache_required_for_rejudge": True,
                "target_order": target_order,
                "cause": cause,
            }
        )

    cause_labels = {
        "rejudge_text_cache_result_missing": "r3 이후 재판정에 필요한 텍스트 캐시 기반 결과가 생성되지 않아 승격 버전 미반영",
        "single_legacy_version_only": "최초 버전 행만 있어 이후 승격 버전 계층에 미반영",
        "superseded_by_later_eligible_order": "뒤 차수가 재분류 대상이 되어 이전 차수 승격 계층에 미반영",
        "promotion_chain_incomplete": "복수 레거시 버전은 있으나 승격 버전 계층이 끊김",
        "eligible_announcement_missing": "현재 판정 기준으로 대상이 되는 공고 행을 찾지 못함",
    }
    by_cause = Counter(str(row["cause"]) for row in details)
    by_verdict = Counter(str(row["legacy_verdict"]) for row in details)
    by_version_set = Counter(",".join(row["legacy_versions"]) for row in details)
    return {
        "count": len(details),
        "by_cause": [
            {
                "cause": cause,
                "label": cause_labels[cause],
                "count": count,
            }
            for cause, count in sorted(by_cause.items())
        ],
        "by_legacy_verdict": dict(sorted(by_verdict.items())),
        "by_legacy_version_set": [
            {"versions": versions, "count": count}
            for versions, count in sorted(by_version_set.items())
        ],
        "details": details,
    }


def _load_rows(db: Any) -> list[dict[str, Any]]:
    stmt = select(
        NoticeMethodReclassification.id,
        NoticeMethodReclassification.bid_ntce_no,
        NoticeMethodReclassification.bid_ntce_ord,
        NoticeMethodReclassification.category,
        NoticeMethodReclassification.source_method_code,
        NoticeMethodReclassification.verdict,
        NoticeMethodReclassification.rule_version,
        NoticeMethodReclassification.rule_key,
        NoticeMethodReclassification.quote,
        NoticeMethodReclassification.judged_at,
    )
    return [dict(row) for row in db.execute(stmt).mappings().all()]


def _load_announcements(db: Any, bid_numbers: Sequence[str]) -> list[dict[str, Any]]:
    if not bid_numbers:
        return []
    stmt = select(
        BidAnnouncement.bid_ntce_no,
        BidAnnouncement.bid_ntce_ord,
        BidAnnouncement.category,
        BidAnnouncement.bid_ntce_dt,
        BidAnnouncement.raw_data,
    ).where(BidAnnouncement.bid_ntce_no.in_(sorted(set(bid_numbers))))
    return [dict(row) for row in db.execute(stmt).mappings().all()]


def build_report(db: Any, since: datetime, include_details: bool) -> dict[str, Any]:
    """읽기 전용 세션으로 비교 보고서를 만든다."""
    rows = _load_rows(db)
    comparison = compare_queries(rows, RULE_VERSION)
    removed = comparison.pop("_removed")
    legacy = comparison.pop("_legacy")
    promoted = comparison.pop("_promoted")
    verdict_changed = comparison.pop("_verdict_changed")
    rule_key_changed = comparison.pop("_rule_key_changed")

    missing_rows = [legacy[key] for key in removed]
    announcements = _load_announcements(db, [str(row["bid_ntce_no"]) for row in missing_rows])
    classification = classify_missing_promoted(rows, RULE_VERSION, announcements, since)
    if not include_details:
        classification.pop("details")

    changed_notice_keys = []
    for key in removed:
        changed_notice_keys.append(
            {
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "reasons": ["promoted_version_row_missing"],
                "before": {
                    "verdict": str(legacy[key]["verdict"]),
                    "rule_key": legacy[key].get("rule_key"),
                    "rule_version": str(legacy[key]["rule_version"]),
                },
                "after": None,
            }
        )
    for key in sorted(set(verdict_changed) | set(rule_key_changed)):
        reasons = []
        if key in verdict_changed:
            reasons.append("verdict_changed")
        if key in rule_key_changed:
            reasons.append("rule_key_changed")
        changed_notice_keys.append(
            {
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "reasons": reasons,
                "before": {
                    "verdict": str(legacy[key]["verdict"]),
                    "rule_key": legacy[key].get("rule_key"),
                    "rule_version": str(legacy[key]["rule_version"]),
                },
                "after": {
                    "verdict": str(promoted[key]["verdict"]),
                    "rule_key": promoted[key].get("rule_key"),
                    "rule_version": str(promoted[key]["rule_version"]),
                },
            }
        )

    return {
        "read_only": True,
        "promoted_rule_version": RULE_VERSION,
        "since": since.isoformat(),
        "comparison": comparison,
        "changed_notice_keys": changed_notice_keys,
        "missing_promoted_analysis": classification,
    }


def _human_summary(report: Mapping[str, Any]) -> str:
    comparison = report["comparison"]
    analysis = report["missing_promoted_analysis"]
    lines = [
        f"승격 버전: {report['promoted_rule_version']}",
        (
            "조회 공고 수: "
            f"전환 전 {comparison['legacy_visible_notices']}건, "
            f"전환 후 {comparison['promoted_visible_notices']}건"
        ),
        (
            "차이: "
            f"행 없음 {comparison['reason_counts']['promoted_version_row_missing']}건, "
            f"verdict 변경 {comparison['reason_counts']['verdict_changed']}건, "
            f"rule_key 변경 {comparison['reason_counts']['rule_key_changed']}건"
        ),
        f"승격 버전 미존재 원인 분류: {analysis['count']}건",
    ]
    for item in analysis["by_cause"]:
        lines.append(f"- {item['label']}: {item['count']}건")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="재분류 판정 조회 전환 전후 결과를 읽기 전용으로 비교합니다."
    )
    parser.add_argument(
        "--since",
        type=datetime.fromisoformat,
        default=datetime(2025, 1, 1),
        help="재판정 대상 공고의 최소 공고일시 (기본: 2025-01-01T00:00:00)",
    )
    parser.add_argument(
        "--details",
        action="store_true",
        help="승격 버전이 없는 개별 공고 73건의 상세를 포함합니다.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="JSON 형식으로 전체 비교 보고서를 표준 출력합니다.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="변경 키 목록을 포함한 JSON 보고서 파일 경로입니다.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db = SessionLocal()
    try:
        report = build_report(db, args.since, args.details)
    finally:
        db.rollback()
        db.close()
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    else:
        print(_human_summary(report))
        if args.output is not None:
            print(f"JSON 보고서: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
