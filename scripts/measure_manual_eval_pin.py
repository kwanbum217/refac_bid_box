#!/usr/bin/env python3
"""
수기심사(낙030001-관리규정외 수기심사) 공고의 재분류 고정 효과를 측정합니다.

첨부 판정 엔진이 qualification 과 등록된 규칙 키를 함께 찾은 수기심사 공고는, 기능
플래그(MANUAL_EVAL_RECLASS_PIN_ENABLED)가 켜졌을 때만 무조건 차단(MANUAL_EVALUATION)
대신 그 규칙으로 계산합니다. 이 스크립트는 같은 공고를 플래그 끔/켬 두 상태로 판별해
차단이 풀린 건수와 고정된 규칙 키 분포를 셉니다.

DB 의 bid_announcements 원본(raw_data)으로 판정하고, 첨부 판정 입력은 엔진 출력
(out.jsonl)의 verdict·rule_key·인용 문장을 그대로 씁니다. DB 는 읽기만 합니다.

사용법:
    uv run python scripts/measure_manual_eval_pin.py \\
        --input /path/to/.cache/manual_eval/out.jsonl \\
        --out .cache/manual_eval/pin_effect.csv

- --input: 첨부 판정 엔진 출력 jsonl (bid_ntce_no·bid_ntce_ord·verdict·rule_key·quote)
- --out: 공고별 대조 결과 CSV (공고번호, 규칙 키, 인용 문장 앞 120자 포함)
- --limit: 앞에서 몇 건만 볼지(기본 전량)

시·도·기관 규칙 축(region_code·local_service_type)은 넘기지 않습니다. 이 수정의 고정
값은 추정가격과 인용 규칙 키만 읽고 축 선택 결과를 덮어쓰므로, 플래그 끔 상태의
수기심사 차단과 대조에는 영향이 없습니다.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# 이 파일을 python scripts/measure_manual_eval_pin.py 처럼 상대 경로로 실행하면 sys.path[0] 이
# scripts/ 이므로 저장소 루트를 먼저 넣습니다.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from scripts.measurement_quiet_guard import require_quiet_host
except (ModuleNotFoundError, ImportError):  # 컨테이너 표준입력 실행 등에서는 불러올 수 없습니다
    require_quiet_host = None  # type: ignore[assignment]

from sqlalchemy import select, tuple_  # noqa: E402

from src.app.core.config import settings  # noqa: E402
from src.app.core.db import SessionLocal  # noqa: E402
from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.services.evaluation_rules import (  # noqa: E402
    resolve_evaluation_rule_from_raw_data,
)

MANUAL_EVALUATION = "MANUAL_EVALUATION"
QUOTE_PREVIEW_CHARS = 120
LOOKUP_CHUNK_SIZE = 300
CSV_FIELDS = (
    "bid_ntce_no",
    "bid_ntce_ord",
    "verdict",
    "rule_key",
    "standard_name",
    "quote_120",
    "off_block",
    "on_block",
    "off_rule",
    "on_rule",
    "pin_applied",
    "changed",
)


@dataclass(frozen=True)
class Record:
    """첨부 판정 엔진 출력 한 줄입니다."""

    bid_ntce_no: str
    bid_ntce_ord: str
    verdict: str | None
    rule_key: str | None
    standard_name: str
    quote: str


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _load_records(path: Path) -> list[Record]:
    """jsonl 을 읽어 공고 단위로 중복을 제거합니다."""
    seen: set[tuple[str, str]] = set()
    records: list[Record] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            payload = json.loads(line)
            bid_ntce_no = _text(payload.get("bid_ntce_no"))
            if not bid_ntce_no:
                continue
            bid_ntce_ord = _text(payload.get("bid_ntce_ord")) or "000"
            pair = (bid_ntce_no, bid_ntce_ord)
            if pair in seen:
                continue
            seen.add(pair)
            records.append(
                Record(
                    bid_ntce_no=bid_ntce_no,
                    bid_ntce_ord=bid_ntce_ord,
                    verdict=_text(payload.get("verdict")) or None,
                    rule_key=_text(payload.get("rule_key")) or None,
                    standard_name=_text(payload.get("standard_name")),
                    quote=_text(payload.get("quote")),
                )
            )
    return records


def _load_bids(pairs: list[tuple[str, str]]) -> dict[tuple[str, str], BidAnnouncement]:
    """공고번호·차수 묶음을 DB 에서 한 번에 읽습니다(읽기 전용)."""
    rows: dict[tuple[str, str], BidAnnouncement] = {}
    with SessionLocal() as db:
        for start in range(0, len(pairs), LOOKUP_CHUNK_SIZE):
            chunk = pairs[start : start + LOOKUP_CHUNK_SIZE]
            stmt = select(BidAnnouncement).where(
                tuple_(BidAnnouncement.bid_ntce_no, BidAnnouncement.bid_ntce_ord).in_(chunk)
            )
            for bid in db.scalars(stmt):
                rows[(bid.bid_ntce_no, bid.bid_ntce_ord)] = bid
    return rows


def _resolve(bid: BidAnnouncement, record: Record, *, pin_enabled: bool):
    """플래그 한 상태로 규칙을 판별합니다. 설정 객체를 바꿔 같은 프로세스에서 비교합니다."""
    settings.MANUAL_EVAL_RECLASS_PIN_ENABLED = pin_enabled
    return resolve_evaluation_rule_from_raw_data(
        category=bid.category,
        raw_data=bid.raw_data or {},
        institution_name_fallback=bid.dminstt_nm,
        cntrct_mthd_nm=bid.cntrct_mthd_nm,
        method_reclass=record.verdict,
        method_reclass_rule_key=record.rule_key,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--wait-quiet", type=float, default=0.0)
    parser.add_argument("--allow-concurrent-load", action="store_true")
    args = parser.parse_args()

    if require_quiet_host is not None:
        # 판정 건수는 부하에 민감하지 않지만, 측정 스크립트 공통 규약(무부하 확인)을 따릅니다.
        require_quiet_host(
            wait_seconds=args.wait_quiet,
            allow_concurrent=args.allow_concurrent_load,
        )

    records = _load_records(args.input)
    if args.limit is not None:
        records = records[: args.limit]
    bids = _load_bids([(record.bid_ntce_no, record.bid_ntce_ord) for record in records])

    rows: list[dict[str, object]] = []
    original_pin = settings.MANUAL_EVAL_RECLASS_PIN_ENABLED
    try:
        for record in records:
            base = {
                "bid_ntce_no": record.bid_ntce_no,
                "bid_ntce_ord": record.bid_ntce_ord,
                "verdict": record.verdict or "",
                "rule_key": record.rule_key or "",
                "standard_name": record.standard_name,
                "quote_120": record.quote[:QUOTE_PREVIEW_CHARS],
            }
            bid = bids.get((record.bid_ntce_no, record.bid_ntce_ord))
            if bid is None:
                rows.append(
                    {
                        **base,
                        "off_block": "BID_NOT_FOUND",
                        "on_block": "BID_NOT_FOUND",
                        "off_rule": "",
                        "on_rule": "",
                        "pin_applied": False,
                        "changed": False,
                    }
                )
                continue
            off = _resolve(bid, record, pin_enabled=False)
            on = _resolve(bid, record, pin_enabled=True)
            off_rule = off.rule.rule_id if off.rule is not None else ""
            on_rule = on.rule.rule_id if on.rule is not None else ""
            rows.append(
                {
                    **base,
                    "off_block": off.block_reason_code or "",
                    "on_block": on.block_reason_code or "",
                    "off_rule": off_rule,
                    "on_rule": on_rule,
                    "pin_applied": bool(on_rule and on_rule != off_rule and not on.is_blocked),
                    "changed": bool(off.is_blocked and not on.is_blocked),
                }
            )
    finally:
        settings.MANUAL_EVAL_RECLASS_PIN_ENABLED = original_pin

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    changed = [row for row in rows if row["changed"]]
    print(f"input={args.input}")
    print(
        f"notices={len(rows)} "
        f"bid_not_found={sum(1 for r in rows if r['off_block'] == 'BID_NOT_FOUND')}"
    )
    print(f"off_manual_evaluation={sum(1 for r in rows if r['off_block'] == MANUAL_EVALUATION)}")
    print(f"changed_blocked_to_calculable={len(changed)}")
    print(f"on_manual_evaluation_kept={sum(1 for r in rows if r['on_block'] == MANUAL_EVALUATION)}")
    print("pinned_rule_distribution:")
    for rule_id, count in Counter(str(row["on_rule"]) for row in changed).most_common():
        print(f"  {rule_id}: {count}")
    print(f"out={args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
