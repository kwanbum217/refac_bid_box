#!/usr/bin/env python3
"""
scripts/copilot_risk_reanalyze.py

02 카드(독소조항) 결과가 옛 규칙 버전 행뿐인 공고를 저장된 첨부로 일괄 재분석하는
수동 스크립트입니다. 규칙 버전을 올린 뒤에도 옛 버전 값이 화면에 남지 않도록,
현재 버전 행이 0건이고 옛 버전 행이 1건 이상인 공고만 대상으로 삼습니다.
`--all-stored` 를 주면 저장된 첨부 글자가 있는 공고 전부 가운데 현재 버전 결과가
없는 공고를 고릅니다. 옛 규칙에서 0건이라 행이 없던 공고도 포함됩니다.
어느 쪽이든 저장된 글자를 현재 규칙으로 미리 스캔해 새 행이 생길 공고만 대상으로
삼고, 0건이거나 읽을 글자가 없는 공고는 요약에 따로 셉니다.

내려받기는 하지 않습니다. 이미 저장된 첨부 텍스트로 `analyze_notice` 만 돌리고
공고마다 새 세션과 개별 커밋을 씁니다. 옛 버전 행은 지우지 않습니다(데이터 보존).

기본은 드라이런이며 대상 목록과 건수만 출력합니다. 실제 반영은 `--apply` 를
명시할 때만 합니다.

실행:
    python3 scripts/copilot_risk_reanalyze.py
    python3 scripts/copilot_risk_reanalyze.py --open-only --limit 50
    python3 scripts/copilot_risk_reanalyze.py --all-stored
    python3 scripts/copilot_risk_reanalyze.py --apply
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import case, exists, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from src.app.core.db import SessionLocal  # noqa: E402
from src.app.core.timeutil import utcnow  # noqa: E402
from src.app.models.attachments import (  # noqa: E402
    ATTACHMENT_STATUS_STORED,
    BidAttachmentFile,
    BidAttachmentText,
    BidRiskFinding,
)
from src.app.models.bids import BidAnnouncement  # noqa: E402
from src.app.services.copilot.risk_findings import (  # noqa: E402
    analyze_notice,
    contract_kind_for_category,
    contract_scope_for_institution,
    would_write_findings,
)
from src.app.services.copilot.risk_scan import RULE_VERSION  # noqa: E402

DEFAULT_LIMIT = 2000
MAX_LIMIT = 20_000

SessionFactory = Callable[[], Session]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="옛 규칙 버전만 남은 02 카드 결과를 저장된 첨부로 일괄 재분석 (기본 드라이런)"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="실제로 재분석하고 DB 에 커밋합니다. 주지 않으면 드라이런입니다.",
    )
    parser.add_argument(
        "--all-stored",
        action="store_true",
        help="옛 행이 없어도 저장된 글자가 있고 현재 버전 결과가 없는 공고를 모두 고릅니다.",
    )
    parser.add_argument(
        "--open-only",
        action="store_true",
        help="입찰 마감일(bid_announcements.bid_clse_dt)이 아직 지나지 않은 공고만 고릅니다.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"한 번에 처리할 최대 공고 수 (기본 {DEFAULT_LIMIT}, 최대 {MAX_LIMIT})",
    )
    return parser


def find_legacy_only_targets(
    session: Session,
    *,
    open_only: bool = False,
    limit: int | None = None,
    now: datetime | None = None,
) -> list[tuple[str, str]]:
    """현재 규칙 버전 행이 없고 옛 버전 행만 남은 공고 목록을 돌려줍니다."""
    current_count = func.sum(case((BidRiskFinding.rule_version == RULE_VERSION, 1), else_=0))
    statement = (
        select(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord)
        .group_by(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord)
        .having(current_count == 0)
        .order_by(BidRiskFinding.bid_ntce_no.asc(), BidRiskFinding.bid_ntce_ord.asc())
    )
    if open_only:
        statement = statement.join(
            BidAnnouncement,
            (BidAnnouncement.bid_ntce_no == BidRiskFinding.bid_ntce_no)
            & (BidAnnouncement.bid_ntce_ord == BidRiskFinding.bid_ntce_ord),
        ).where(BidAnnouncement.bid_clse_dt > (now or utcnow()))
    if limit is not None:
        statement = statement.limit(limit)
    return [
        (str(notice_no), str(notice_ord))
        for notice_no, notice_ord in session.execute(statement).all()
    ]


def find_all_stored_targets(
    session: Session,
    *,
    open_only: bool = False,
    limit: int | None = None,
    now: datetime | None = None,
) -> list[tuple[str, str]]:
    """저장된 첨부 글자가 있고 현재 규칙 버전 행이 없는 공고 목록을 돌려줍니다."""
    has_current = exists().where(
        BidRiskFinding.bid_ntce_no == BidAttachmentFile.bid_ntce_no,
        BidRiskFinding.bid_ntce_ord == BidAttachmentFile.bid_ntce_ord,
        BidRiskFinding.rule_version == RULE_VERSION,
    )
    statement = (
        select(BidAttachmentFile.bid_ntce_no, BidAttachmentFile.bid_ntce_ord)
        .join(BidAttachmentText, BidAttachmentText.file_id == BidAttachmentFile.id)
        .where(BidAttachmentFile.status == ATTACHMENT_STATUS_STORED, ~has_current)
        .group_by(BidAttachmentFile.bid_ntce_no, BidAttachmentFile.bid_ntce_ord)
        .order_by(BidAttachmentFile.bid_ntce_no.asc(), BidAttachmentFile.bid_ntce_ord.asc())
    )
    if open_only:
        statement = statement.join(
            BidAnnouncement,
            (BidAnnouncement.bid_ntce_no == BidAttachmentFile.bid_ntce_no)
            & (BidAnnouncement.bid_ntce_ord == BidAttachmentFile.bid_ntce_ord),
        ).where(BidAnnouncement.bid_clse_dt > (now or utcnow()))
    if limit is not None:
        statement = statement.limit(limit)
    return [
        (str(notice_no), str(notice_ord))
        for notice_no, notice_ord in session.execute(statement).all()
    ]


def split_by_new_result(
    session: Session,
    candidates: list[tuple[str, str]],
    *,
    limit: int | None = None,
) -> tuple[list[tuple[str, str]], int]:
    """새 결과 행이 생길 공고와, 생기지 않아 뺀 공고 수를 돌려줍니다.

    `limit` 은 뺀 공고를 제외한 대상 수에 겁니다. 그래야 0건 공고가 앞자리를 계속
    차지해 뒤 공고가 처리되지 않는 일이 없습니다.
    """
    targets: list[tuple[str, str]] = []
    skipped = 0
    for bid_ntce_no, bid_ntce_ord in candidates:
        if limit is not None and len(targets) >= limit:
            break
        if would_write_findings(session, bid_ntce_no, bid_ntce_ord):
            targets.append((bid_ntce_no, bid_ntce_ord))
        else:
            skipped += 1
    return targets, skipped


def find_base_version_targets(session: Session, base_version: str) -> list[tuple[str, str]]:
    """직전 승격 버전 행이 있는 공고 목록을 반환합니다."""
    rows = session.execute(
        select(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord)
        .where(BidRiskFinding.rule_version == base_version)
        .group_by(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord)
        .order_by(BidRiskFinding.bid_ntce_no.asc(), BidRiskFinding.bid_ntce_ord.asc())
    ).all()
    return [(str(notice_no), str(notice_ord)) for notice_no, notice_ord in rows]


def reanalyze_one(
    session_factory: SessionFactory,
    bid_ntce_no: str,
    bid_ntce_ord: str,
) -> dict[str, Any]:
    """공고 한 건을 새 세션에서 재분석하고 그 세션만 커밋합니다."""
    session = session_factory()
    try:
        announcement = session.execute(
            select(BidAnnouncement).where(
                BidAnnouncement.bid_ntce_no == bid_ntce_no,
                BidAnnouncement.bid_ntce_ord == bid_ntce_ord,
            )
        ).scalar_one_or_none()
        if announcement is None:
            return {
                "bid_ntce_no": bid_ntce_no,
                "bid_ntce_ord": bid_ntce_ord,
                "status": "failed",
                "new_rows": 0,
                "error": "공고 행이 없습니다.",
            }
        findings = analyze_notice(
            session,
            bid_ntce_no=bid_ntce_no,
            bid_ntce_ord=bid_ntce_ord,
            contract_kind=contract_kind_for_category(announcement.category),
            contract_scope=contract_scope_for_institution(announcement.dminstt_nm),
        )
        session.commit()
        return {
            "bid_ntce_no": bid_ntce_no,
            "bid_ntce_ord": bid_ntce_ord,
            "status": "success",
            "new_rows": len(findings),
            "error": "",
        }
    except Exception as exc:  # 공고 하나의 실패가 나머지 처리를 막지 않게 합니다.
        session.rollback()
        return {
            "bid_ntce_no": bid_ntce_no,
            "bid_ntce_ord": bid_ntce_ord,
            "status": "failed",
            "new_rows": 0,
            "error": str(exc)[:300],
        }
    finally:
        session.close()


def _reanalyze_one(
    session_factory: SessionFactory,
    bid_ntce_no: str,
    bid_ntce_ord: str,
) -> dict[str, Any]:
    """기존 호출부 호환을 위한 공개 함수 wrapper입니다."""
    return reanalyze_one(session_factory, bid_ntce_no, bid_ntce_ord)


def reanalyze_legacy_notices(
    session_factory: SessionFactory,
    *,
    apply: bool = False,
    all_stored: bool = False,
    open_only: bool = False,
    limit: int | None = None,
    now: datetime | None = None,
    out: TextIO | None = None,
) -> dict[str, Any]:
    """옛 버전 행만 남은 공고를 찾아 (필요하면) 재분석하고 결과 요약을 돌려줍니다."""
    stream = out or sys.stdout
    session = session_factory()
    try:
        find_targets = find_all_stored_targets if all_stored else find_legacy_only_targets
        candidates = find_targets(session, open_only=open_only, now=now)
        targets, no_new_result = split_by_new_result(session, candidates, limit=limit)
    finally:
        session.close()

    print(f"대상 공고 {len(targets)}건 (규칙 버전 {RULE_VERSION})", file=stream)
    for bid_ntce_no, bid_ntce_ord in targets:
        print(f"- {bid_ntce_no}/{bid_ntce_ord}", file=stream)
    print(f"새로 쓸 결과가 없음 {no_new_result}건 (대상에서 제외)", file=stream)

    if not apply:
        print("드라이런입니다. DB 에 쓰지 않았습니다. 반영하려면 --apply 를 붙이세요.", file=stream)
        return {
            "apply": False,
            "targets": len(targets),
            "no_new_result": no_new_result,
            "success": 0,
            "failed": 0,
            "results": [],
        }

    results: list[dict[str, Any]] = []
    for bid_ntce_no, bid_ntce_ord in targets:
        result = reanalyze_one(session_factory, bid_ntce_no, bid_ntce_ord)
        results.append(result)
        if result["status"] == "success":
            print(
                f"- {bid_ntce_no}/{bid_ntce_ord}: 성공, 새 행 {result['new_rows']}건", file=stream
            )
        else:
            print(f"- {bid_ntce_no}/{bid_ntce_ord}: 실패, {result['error']}", file=stream)

    success = sum(1 for result in results if result["status"] == "success")
    failed = len(results) - success
    print(f"요약: 대상 {len(targets)}건, 성공 {success}건, 실패 {failed}건", file=stream)
    return {
        "apply": True,
        "targets": len(targets),
        "no_new_result": no_new_result,
        "success": success,
        "failed": failed,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    limit = max(0, min(int(args.limit), MAX_LIMIT))
    summary = reanalyze_legacy_notices(
        SessionLocal,
        apply=bool(args.apply),
        all_stored=bool(args.all_stored),
        open_only=bool(args.open_only),
        limit=limit,
    )
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
