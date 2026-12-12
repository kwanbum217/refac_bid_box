#!/usr/bin/env python3
"""판정 엔진 승격 전 그림자 적재 실행기.

직전 승격 버전의 판정 행이 있는 모든 공고를 후보 체크아웃의 새 ``RULE_VERSION``
으로 다시 판정해 새 버전 행을 만들고, 대상 공고의 커버리지가 100%인지 검증한다.
기본은 DB에 쓰지 않는 드라이런이며 ``--execute``를 명시할 때만 적재한다.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from scripts.copilot_risk_reanalyze import (  # noqa: E402
    find_base_version_targets,
    reanalyze_one,
)
from scripts.load_method_reclass import apply_payloads  # noqa: E402
from scripts.reclass_batch import (  # noqa: E402
    HttpAttachmentFetcher,
    NoticeTarget,
    RateLimiter,
    TextCache,
    build_notice_targets,
    load_cached_notice,
    process_notice,
    select_notice_attachments,
)
from src.app.core.db import SessionLocal  # noqa: E402
from src.app.models.attachments import BidRiskFinding  # noqa: E402
from src.app.models.method_reclass import NoticeMethodReclassification  # noqa: E402
from src.app.services.attachments.extract import extract_text  # noqa: E402
from src.app.services.copilot.risk_scan import RULE_VERSION as RISK_RULE_VERSION  # noqa: E402
from src.app.services.method_reclass_rules import (  # noqa: E402
    RULE_VERSION as METHOD_RULE_VERSION,
)
from src.app.services.method_reclass_rules import (  # noqa: E402
    TextSegment,
    judge_notice_texts,
)

DOMAIN_METHOD = "method_reclass"
DOMAIN_RISK = "copilot_risk"
DEFAULT_TEXT_CACHE = ".cache/reclass_batch/texts"
METHOD_RESULTS_FILE = "method_results.jsonl"
# 판정 결과를 이 건수마다 적재한다. 끝에 한 번만 적재하면 제한 시간에 걸렸을 때 그때까지의
# 재판정이 모두 사라지고, 다음 실행이 처음부터 다시 판정한다(2026-12-13 3시간 초과 2회).
METHOD_FLUSH_EVERY = 200
RISK_COMPLETED_FILE = "copilot_risk_completed.jsonl"
UNRESOLVED_FILE = "unresolved.json"

NoticeKey = tuple[str, str]
SessionFactory = Callable[[], Session]
Download = Callable[[str], bytes | None]
Extractor = Callable[[bytes, str], Sequence[Any]]
Judge = Callable[[Sequence[TextSegment]], Any]


def _resolve(path: str | Path) -> Path:
    value = Path(path)
    return value if value.is_absolute() else PROJECT_ROOT / value


def target_version(domain: str) -> str:
    if domain == DOMAIN_METHOD:
        return METHOD_RULE_VERSION
    if domain == DOMAIN_RISK:
        return RISK_RULE_VERSION
    raise ValueError(f"지원하지 않는 도메인입니다: {domain}")


def default_work_dir(domain: str, version: str) -> Path:
    return PROJECT_ROOT / ".cache/judge_shadow" / f"{domain}_{version}"


def _method_source_rows(session: Session, base_version: str) -> list[NoticeMethodReclassification]:
    return list(
        session.scalars(
            select(NoticeMethodReclassification)
            .where(NoticeMethodReclassification.rule_version == base_version)
            .order_by(
                NoticeMethodReclassification.bid_ntce_no.asc(),
                NoticeMethodReclassification.bid_ntce_ord.asc(),
            )
        ).all()
    )


def _method_target_keys(session: Session, version: str) -> set[NoticeKey]:
    rows = session.execute(
        select(NoticeMethodReclassification.bid_ntce_no, NoticeMethodReclassification.bid_ntce_ord)
        .where(NoticeMethodReclassification.rule_version == version)
        .distinct()
    ).all()
    return {(str(notice_no), str(order)) for notice_no, order in rows}


def _risk_target_keys(session: Session, version: str) -> set[NoticeKey]:
    rows = session.execute(
        select(BidRiskFinding.bid_ntce_no, BidRiskFinding.bid_ntce_ord)
        .where(BidRiskFinding.rule_version == version)
        .distinct()
    ).all()
    return {(str(notice_no), str(order)) for notice_no, order in rows}


def _write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]], *, append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(dict(row), ensure_ascii=False) + "\n")


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            rows.append(payload)
    return rows


def _download_file(download: Download | None) -> Download:
    if download is not None:
        return download
    fetcher = HttpAttachmentFetcher(RateLimiter())
    return fetcher.get


def _method_targets(
    session: Session,
    base_rows: Sequence[NoticeMethodReclassification],
) -> tuple[list[NoticeTarget], set[NoticeKey]]:
    source_by_key = {(str(row.bid_ntce_no), str(row.bid_ntce_ord)): row for row in base_rows}
    built = build_notice_targets(session, list(source_by_key))
    built_by_key: dict[NoticeKey, NoticeTarget] = {}
    for item in built:
        built_by_key.setdefault((item.bid_ntce_no, item.bid_ntce_ord), item)
    targets: list[NoticeTarget] = []
    missing: set[NoticeKey] = set()
    for key, source in source_by_key.items():
        target = built_by_key.get(key)
        if target is None:
            missing.add(key)
            continue
        targets.append(
            replace(
                target,
                category=source.category,
                source_method_code=source.source_method_code or target.source_method_code or "",
            )
        )
    return targets, missing


def _run_method(
    *,
    base_version: str,
    new_version: str,
    execute: bool,
    allow_refetch: bool,
    work_dir: Path,
    text_cache_root: Path,
    session_factory: SessionFactory,
    download: Download | None,
    extractor: Extractor,
    judge: Judge,
) -> tuple[dict[str, Any], int]:
    session = session_factory()
    try:
        base_rows = _method_source_rows(session, base_version)
        base_keys = {(str(row.bid_ntce_no), str(row.bid_ntce_ord)) for row in base_rows}
        existing = _method_target_keys(session, new_version)
        targets, missing_announcement = _method_targets(session, base_rows)
    finally:
        session.close()

    skipped_existing = len(base_keys & existing)
    remaining = [
        target for target in targets if (target.bid_ntce_no, target.bid_ntce_ord) not in existing
    ]
    text_cache = TextCache(text_cache_root)
    unresolved: list[dict[str, str]] = [
        {"bid_ntce_no": key[0], "bid_ntce_ord": key[1], "reason": "announcement_missing"}
        for key in sorted(missing_announcement)
    ]
    expected_requests = 0
    cache_present = 0
    judged = 0
    refetched = 0
    inserted_rows = 0

    if not execute:
        for target in remaining:
            cached = load_cached_notice(target, text_cache)
            if cached is not None:
                cache_present += 1
                continue
            if allow_refetch:
                expected_requests += len(
                    select_notice_attachments(
                        target.raw_data, target.bid_ntce_ord, target.other_orders
                    )
                )
        coverage = 1.0
        summary = _summary(
            domain=DOMAIN_METHOD,
            base_version=base_version,
            new_version=new_version,
            execute=False,
            targets=len(base_keys),
            skipped_existing=skipped_existing,
            judged=judged,
            refetched=0,
            unresolved=[],
            inserted_rows=0,
            expected_requests=expected_requests,
            cache_present=cache_present,
            coverage=coverage,
        )
        return summary, 0

    download_fn = _download_file(download)
    files_dir = work_dir / "files"
    (work_dir / METHOD_RESULTS_FILE).unlink(missing_ok=True)
    pending: list[dict[str, Any]] = []

    def _flush() -> int:
        if not pending:
            return 0
        _write_jsonl(work_dir / METHOD_RESULTS_FILE, pending, append=True)
        # 충돌 시 기존 판정을 바꾸지 않는 원자적 insert-only 적재만 사용한다.
        count = apply_payloads(pending, session_factory=session_factory)
        pending.clear()
        return count

    for target in remaining:
        cached = load_cached_notice(target, text_cache)
        if cached is not None:
            cache_present += 1
        if cached is None and not allow_refetch:
            unresolved.append(
                {
                    "bid_ntce_no": target.bid_ntce_no,
                    "bid_ntce_ord": target.bid_ntce_ord,
                    "reason": "text_cache_missing",
                }
            )
            continue
        expected_requests += (
            0
            if cached is not None
            else len(
                select_notice_attachments(target.raw_data, target.bid_ntce_ord, target.other_orders)
            )
        )
        record = process_notice(
            target,
            download=download_fn,
            extractor=extractor,
            judge=judge,
            text_cache=text_cache,
            work_dir=files_dir,
            rejudge=cached is not None,
            refetch=False,
        )
        if record is None:
            unresolved.append(
                {
                    "bid_ntce_no": target.bid_ntce_no,
                    "bid_ntce_ord": target.bid_ntce_ord,
                    "reason": "rejudge_unavailable",
                }
            )
            continue
        pending.append(record)
        judged += 1
        if cached is None:
            refetched += 1
        if len(pending) >= METHOD_FLUSH_EVERY:
            inserted_rows += _flush()

    inserted_rows += _flush()

    session = session_factory()
    try:
        covered = _method_target_keys(session, new_version)
    finally:
        session.close()
    uncovered = base_keys - covered
    unresolved_keys = {(row["bid_ntce_no"], row["bid_ntce_ord"]) for row in unresolved}
    for key in sorted(uncovered):
        if key in unresolved_keys:
            continue
        unresolved.append(
            {
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "reason": "target_version_missing",
            }
        )
    if unresolved:
        _write_jsonl(work_dir / UNRESOLVED_FILE, unresolved)
    else:
        (work_dir / UNRESOLVED_FILE).unlink(missing_ok=True)
    summary = _summary(
        domain=DOMAIN_METHOD,
        base_version=base_version,
        new_version=new_version,
        execute=True,
        targets=len(base_keys),
        skipped_existing=skipped_existing,
        judged=judged,
        refetched=refetched,
        unresolved=unresolved,
        inserted_rows=inserted_rows,
        expected_requests=expected_requests,
        cache_present=cache_present,
        coverage=_coverage(
            len(base_keys) - len({(row["bid_ntce_no"], row["bid_ntce_ord"]) for row in unresolved}),
            len(base_keys),
        ),
    )
    return summary, 0 if not unresolved else 1


def _coverage(covered: int, total: int) -> float:
    return 1.0 if total == 0 else covered / total


def _summary(
    *,
    domain: str,
    base_version: str,
    new_version: str,
    execute: bool,
    targets: int,
    skipped_existing: int,
    judged: int,
    refetched: int,
    unresolved: list[dict[str, str]],
    inserted_rows: int,
    expected_requests: int,
    cache_present: int,
    coverage: float,
) -> dict[str, Any]:
    return {
        "domain": domain,
        "base_version": base_version,
        "target_version": new_version,
        "execute": execute,
        "targets": targets,
        "skipped_existing": skipped_existing,
        "judged": judged,
        "refetched": refetched,
        "unresolved": unresolved,
        "unresolved_count": len(unresolved),
        "inserted_rows": inserted_rows,
        "expected_requests": expected_requests,
        "cache_present": cache_present,
        "cache_missing": max(0, targets - skipped_existing - cache_present),
        "coverage": coverage,
    }


def _run_risk(
    *,
    base_version: str,
    new_version: str,
    execute: bool,
    work_dir: Path,
    session_factory: SessionFactory,
) -> tuple[dict[str, Any], int]:
    session = session_factory()
    try:
        base_targets = set(find_base_version_targets(session, base_version))
        existing = _risk_target_keys(session, new_version)
    finally:
        session.close()

    completed_path = work_dir / RISK_COMPLETED_FILE
    completed_rows = _read_jsonl(completed_path)
    completed = {
        (str(row.get("bid_ntce_no") or ""), str(row.get("bid_ntce_ord") or ""))
        for row in completed_rows
        if row.get("status") == "success"
    }
    skipped_existing = len(base_targets & (existing | completed))
    remaining = sorted(base_targets - existing - completed)
    unresolved: list[dict[str, str]] = []
    judged = 0
    inserted_rows = 0

    if not execute:
        summary = _summary(
            domain=DOMAIN_RISK,
            base_version=base_version,
            new_version=new_version,
            execute=False,
            targets=len(base_targets),
            skipped_existing=skipped_existing,
            judged=0,
            refetched=0,
            unresolved=[],
            inserted_rows=0,
            expected_requests=0,
            cache_present=0,
            coverage=1.0,
        )
        return summary, 0

    new_completed: list[dict[str, Any]] = []
    for bid_ntce_no, bid_ntce_ord in remaining:
        result = reanalyze_one(session_factory, bid_ntce_no, bid_ntce_ord)
        if result.get("status") != "success":
            unresolved.append(
                {
                    "bid_ntce_no": bid_ntce_no,
                    "bid_ntce_ord": bid_ntce_ord,
                    "reason": str(result.get("error") or "reanalyze_failed")[:300],
                }
            )
            continue
        judged += 1
        inserted_rows += int(result.get("new_rows") or 0)
        completed.add((bid_ntce_no, bid_ntce_ord))
        new_completed.append(
            {
                "bid_ntce_no": bid_ntce_no,
                "bid_ntce_ord": bid_ntce_ord,
                "status": "success",
                "new_rows": int(result.get("new_rows") or 0),
            }
        )
    if new_completed:
        _write_jsonl(completed_path, new_completed, append=True)

    session = session_factory()
    try:
        target_keys = _risk_target_keys(session, new_version)
    finally:
        session.close()
    covered = (base_targets & target_keys) | (base_targets & completed)
    uncovered = base_targets - covered
    unresolved_keys = {(row["bid_ntce_no"], row["bid_ntce_ord"]) for row in unresolved}
    for key in sorted(uncovered):
        if key in unresolved_keys:
            continue
        unresolved.append(
            {
                "bid_ntce_no": key[0],
                "bid_ntce_ord": key[1],
                "reason": "target_version_or_completion_missing",
            }
        )
    if unresolved:
        _write_jsonl(work_dir / UNRESOLVED_FILE, unresolved)
    else:
        (work_dir / UNRESOLVED_FILE).unlink(missing_ok=True)
    summary = _summary(
        domain=DOMAIN_RISK,
        base_version=base_version,
        new_version=new_version,
        execute=True,
        targets=len(base_targets),
        skipped_existing=skipped_existing,
        judged=judged,
        refetched=0,
        unresolved=unresolved,
        inserted_rows=inserted_rows,
        expected_requests=0,
        cache_present=0,
        coverage=_coverage(len(covered), len(base_targets)),
    )
    return summary, 0 if not unresolved else 1


def run_shadow_load(
    *,
    domain: str,
    base_version: str,
    execute: bool = False,
    allow_refetch: bool = False,
    work_dir: str | Path | None = None,
    text_cache_root: str | Path = DEFAULT_TEXT_CACHE,
    session_factory: SessionFactory | None = None,
    download: Download | None = None,
    extractor: Extractor = extract_text,
    judge: Judge = judge_notice_texts,
) -> tuple[dict[str, Any], int]:
    """도메인별 그림자 적재를 실행하고 요약과 종료 코드를 돌려준다."""
    if domain not in (DOMAIN_METHOD, DOMAIN_RISK):
        raise ValueError(f"지원하지 않는 도메인입니다: {domain}")
    if not base_version.strip():
        raise ValueError("base-version은 비어 있을 수 없습니다.")
    version = target_version(domain)
    if session_factory is None:
        session_factory = SessionLocal
    resolved_work_dir = (
        _resolve(work_dir) if work_dir is not None else default_work_dir(domain, version)
    )
    if domain == DOMAIN_METHOD:
        return _run_method(
            base_version=base_version.strip(),
            new_version=version,
            execute=execute,
            allow_refetch=allow_refetch,
            work_dir=resolved_work_dir,
            text_cache_root=_resolve(text_cache_root),
            session_factory=session_factory,
            download=download,
            extractor=extractor,
            judge=judge,
        )
    return _run_risk(
        base_version=base_version.strip(),
        new_version=version,
        execute=execute,
        work_dir=resolved_work_dir,
        session_factory=session_factory,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="판정 엔진 그림자 적재 및 커버리지 검증")
    parser.add_argument("--domain", required=True, choices=(DOMAIN_METHOD, DOMAIN_RISK))
    parser.add_argument("--base-version", required=True, help="직전 승격 규칙 버전")
    parser.add_argument("--execute", action="store_true", help="DB에 새 버전 행을 적재합니다.")
    parser.add_argument(
        "--allow-refetch",
        action="store_true",
        help="method_reclass 텍스트 캐시가 없는 공고의 첨부를 다시 받습니다.",
    )
    parser.add_argument("--work-dir", default=None, help="작업 JSONL 디렉터리")
    parser.add_argument(
        "--text-cache", default=DEFAULT_TEXT_CACHE, help="reclass_batch 텍스트 캐시"
    )
    parser.add_argument("--json", action="store_true", help="요약을 JSON으로 출력합니다.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.json:
            with redirect_stdout(sys.stderr):
                summary, exit_code = run_shadow_load(
                    domain=str(args.domain),
                    base_version=str(args.base_version),
                    execute=bool(args.execute),
                    allow_refetch=bool(args.allow_refetch),
                    work_dir=args.work_dir,
                    text_cache_root=str(args.text_cache),
                )
        else:
            summary, exit_code = run_shadow_load(
                domain=str(args.domain),
                base_version=str(args.base_version),
                execute=bool(args.execute),
                allow_refetch=bool(args.allow_refetch),
                work_dir=args.work_dir,
                text_cache_root=str(args.text_cache),
            )
    except Exception as exc:
        print(f"그림자 적재 실패: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(
            f"[{summary['domain']}] 대상 {summary['targets']}건, "
            f"기존 건너뜀 {summary['skipped_existing']}건, "
            f"판정 {summary['judged']}건, 미해결 {summary['unresolved_count']}건, "
            f"적재 {summary['inserted_rows']}행, 커버리지 {summary['coverage']:.4%}"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
