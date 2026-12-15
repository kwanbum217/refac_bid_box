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
from datetime import UTC, datetime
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
    DEFAULT_MAX_FILES,
    HttpAttachmentFetcher,
    NoticeTarget,
    RateLimiter,
    build_notice_targets,
    load_cached_notice,
    process_notice,
    select_notice_attachments,
)
from scripts.text_store import (  # noqa: E402
    DEFAULT_TEXT_STORE,
    SOURCE_EXTRACT,
    TextStore,
    extractor_version,
    resolve_text_store_root,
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
    VERDICT_UNDETERMINED,
    TextSegment,
    judge_notice_texts,
)

DOMAIN_METHOD = "method_reclass"
DOMAIN_RISK = "copilot_risk"
# 주 저장소 공유 텍스트 저장소(scripts/text_store.py).
DEFAULT_TEXT_CACHE = DEFAULT_TEXT_STORE
METHOD_RESULTS_FILE = "method_results.jsonl"
# 판정 결과를 이 건수마다 적재한다. 끝에 한 번만 적재하면 제한 시간에 걸렸을 때 그때까지의
# 재판정이 모두 사라지고, 다음 실행이 처음부터 다시 판정한다(2026-12-13 3시간 초과 2회).
METHOD_FLUSH_EVERY = 200
RISK_COMPLETED_FILE = "copilot_risk_completed.jsonl"
UNRESOLVED_FILE = "unresolved.json"
# 재수집에 실패한 공고 기록. 다음 실행에서 이 기록을 보고 같은 공고를 다시 내려받지 않는다.
# 기록이 없으면 실패 공고가 실행마다 다시 시도되어 제한 시간을 계속 잡아먹는다.
REFETCH_FAILURES_FILE = "refetch_failures.json"
# 첨부 내려받기·추출이 끝내 텍스트를 만들지 못한 공고를 이 횟수만큼 시도하고 포기한다.
REFETCH_MAX_ATTEMPTS = 2
# 한 실행에서 새로 내려받을 첨부 요청 상한. 0이면 무제한이다. 3시간 제한에 걸려
# 프로세스가 강제 종료되면 그때까지의 요약·미해결 기록을 남기지 못하므로,
# 실행기는 제한 시간 안에서 스스로 멈추고 남은 공고를 미해결로 남긴다.
REFETCH_REQUEST_BUDGET = 0
# 첨부 하나의 다운로드 제한 시간과 재시도 횟수. 4개 첨부, 2회 시도, 30초면
# 공고 한 건이 4분을 잡아먹는다(2026-12-13 3시간 동안 52건).
DEFAULT_DOWNLOAD_TIMEOUT = 20.0
DEFAULT_DOWNLOAD_RETRIES = 1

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


def _refetch_key(target: NoticeTarget) -> str:
    return f"{target.bid_ntce_no}_{target.bid_ntce_ord}"


def _load_refetch_failures(work_dir: Path) -> dict[str, dict[str, Any]]:
    """실패 기록 파일을 읽습니다. 없거나 깨졌으면 빈 기록으로 봅니다."""
    path = work_dir / REFETCH_FAILURES_FILE
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, Mapping):
        return {}
    failures: dict[str, dict[str, Any]] = {}
    for key, value in payload.items():
        if isinstance(value, Mapping):
            failures[str(key)] = dict(value)
    return failures


def _save_refetch_failures(work_dir: Path, failures: Mapping[str, Mapping[str, Any]]) -> None:
    path = work_dir / REFETCH_FAILURES_FILE
    if not failures:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = {key: dict(failures[key]) for key in sorted(failures)}
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")


def _refetch_attempts(entry: Mapping[str, Any] | None) -> int:
    if entry is None:
        return 0
    try:
        return int(entry.get("attempts") or 0)
    except (TypeError, ValueError):
        return 0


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


class _ChainedTextCache(TextStore):
    """주 저장소에 없으면 보조 저장소에서 읽는다. 쓰기는 주 저장소에만 한다.

    2026-12-13 r16 섀도 대상 중 reclass_batch 캐시에 없는 3,932건 가운데 3,914건이
    k2 캐시(.cache/k2/texts)에 같은 형식으로 있었다. 보조 캐시를 보지 않아 이 공고들을
    매번 다시 내려받았고 단계가 제한 시간을 넘겼다.

    세 캐시를 공유 저장소 하나로 합친 뒤로는 기본 보조 경로가 비어 있다. 보조
    경로는 ``--text-cache-fallback`` 을 직접 줄 때만 쓴다.
    """

    def __init__(
        self,
        root: Path,
        fallbacks: Sequence[Path] = (),
        *,
        source: str | None = None,
        extractor_version: str | None = None,
    ) -> None:
        super().__init__(root, source=source, extractor_version=extractor_version)
        self._fallbacks = [TextStore(path) for path in fallbacks]

    def load_notice(self, bid_no: str, order: str) -> list[tuple[str, str]] | None:
        pairs = super().load_notice(bid_no, order)
        if pairs is not None:
            return pairs
        for cache in self._fallbacks:
            pairs = cache.load_notice(bid_no, order)
            if pairs is not None:
                return pairs
        return None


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
    text_cache_fallbacks: Sequence[Path] = (),
    max_files: int = DEFAULT_MAX_FILES,
    download_timeout: float = DEFAULT_DOWNLOAD_TIMEOUT,
    download_retries: int = DEFAULT_DOWNLOAD_RETRIES,
    refetch_request_budget: int = REFETCH_REQUEST_BUDGET,
) -> tuple[dict[str, Any], int]:
    session = session_factory()
    try:
        base_rows = _method_source_rows(session, base_version)
        base_keys = {(str(row.bid_ntce_no), str(row.bid_ntce_ord)) for row in base_rows}
        base_verdicts = {
            (str(row.bid_ntce_no), str(row.bid_ntce_ord)): str(row.verdict or "")
            for row in base_rows
        }
        existing = _method_target_keys(session, new_version)
        targets, missing_announcement = _method_targets(session, base_rows)
    finally:
        session.close()

    skipped_existing = len(base_keys & existing)
    remaining = [
        target for target in targets if (target.bid_ntce_no, target.bid_ntce_ord) not in existing
    ]
    text_cache = _ChainedTextCache(
        text_cache_root,
        text_cache_fallbacks,
        source=SOURCE_EXTRACT,
        extractor_version=extractor_version(),
    )
    unresolved: list[dict[str, str]] = [
        {"bid_ntce_no": key[0], "bid_ntce_ord": key[1], "reason": "announcement_missing"}
        for key in sorted(missing_announcement)
    ]
    expected_requests = 0
    cache_present = 0
    judged = 0
    refetched = 0
    inserted_rows = 0
    failures = _load_refetch_failures(work_dir)
    failures_changed = False
    refetch_requests = 0
    refetch_budget_exhausted = False
    skipped_refetch_failed = 0

    if not execute:
        for target in remaining:
            cached = load_cached_notice(target, text_cache)
            if cached is not None:
                cache_present += 1
                continue
            if allow_refetch:
                expected_requests += len(
                    select_notice_attachments(
                        target.raw_data,
                        target.bid_ntce_ord,
                        target.other_orders,
                        max_files,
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

    if download is not None:
        download_fn: Download = download
    else:
        download_fn = HttpAttachmentFetcher(
            RateLimiter(),
            timeout=download_timeout,
            retries=download_retries,
        ).get

    def _budgeted_download(url: str) -> bytes | None:
        nonlocal refetch_requests, refetch_budget_exhausted
        if refetch_request_budget > 0 and refetch_requests >= refetch_request_budget:
            refetch_budget_exhausted = True
            return None
        refetch_requests += 1
        return download_fn(url)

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
        refetch_key = _refetch_key(target)
        entry = failures.get(refetch_key) if cached is None else None
        # 실패 기록의 상한을 넘긴 공고는 다시 내려받지 않는다. 같은 공고를 실행마다
        # 재시도하면 제한 시간이 그 재시도에만 쓰인다(2026-12-13 3시간 초과).
        base_undetermined = (
            base_verdicts.get((target.bid_ntce_no, target.bid_ntce_ord)) == VERDICT_UNDETERMINED
        )
        if not base_undetermined and _refetch_attempts(entry) >= REFETCH_MAX_ATTEMPTS:
            unresolved.append(
                {
                    "bid_ntce_no": target.bid_ntce_no,
                    "bid_ntce_ord": target.bid_ntce_ord,
                    "reason": "refetch_failed",
                }
            )
            skipped_refetch_failed += 1
            continue
        if cached is None and refetch_budget_exhausted:
            unresolved.append(
                {
                    "bid_ntce_no": target.bid_ntce_no,
                    "bid_ntce_ord": target.bid_ntce_ord,
                    "reason": "refetch_budget_exhausted",
                }
            )
            continue
        expected_requests += (
            0
            if cached is not None
            else len(
                select_notice_attachments(
                    target.raw_data,
                    target.bid_ntce_ord,
                    target.other_orders,
                    max_files,
                )
            )
        )
        record = process_notice(
            target,
            max_files=max_files,
            download=_budgeted_download,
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
        if cached is None and refetch_budget_exhausted:
            unresolved.append(
                {
                    "bid_ntce_no": target.bid_ntce_no,
                    "bid_ntce_ord": target.bid_ntce_ord,
                    "reason": "refetch_budget_exhausted",
                }
            )
            continue
        if cached is None and record.get("extract_failed"):
            # 텍스트를 하나도 얻지 못한 공고는 캐시도 남지 않는다. 실패 기록에 남겨
            # 다음 실행에서 같은 다운로드를 반복하지 않게 한다.
            attempts = _refetch_attempts(entry) + 1
            failures[refetch_key] = {
                "attempts": attempts,
                "reason": str(record.get("error") or "no_text")[:300],
                "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            failures_changed = True
            # 기준 버전도 같은 이유(no_text)로 미정이었다면 새 판정도 같은 미정 행이다.
            # 원래 배치(reclass_batch)가 빈 텍스트 공고에 남기는 행과 같으므로 적재해
            # 커버리지에 넣는다. 기준 판정이 미정이 아니면 비교할 수 없어 미해결로 센다.
            # 2026-12-13 r16 섀도에서 18건이 이 경우였고 r15 행은 모두 undetermined 였다.
            if not base_undetermined:
                unresolved.append(
                    {
                        "bid_ntce_no": target.bid_ntce_no,
                        "bid_ntce_ord": target.bid_ntce_ord,
                        "reason": "refetch_failed",
                    }
                )
                continue
        if cached is None:
            refetched += 1
            if failures.pop(refetch_key, None) is not None:
                failures_changed = True
        pending.append(record)
        judged += 1
        if len(pending) >= METHOD_FLUSH_EVERY:
            inserted_rows += _flush()

    inserted_rows += _flush()
    if failures_changed:
        _save_refetch_failures(work_dir, failures)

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
        refetch_requests=refetch_requests,
        refetch_budget_exhausted=refetch_budget_exhausted,
        skipped_refetch_failed=skipped_refetch_failed,
        refetch_failures=len(failures),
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
    refetch_requests: int = 0,
    refetch_budget_exhausted: bool = False,
    skipped_refetch_failed: int = 0,
    refetch_failures: int = 0,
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
        "refetch_requests": refetch_requests,
        "refetch_budget_exhausted": refetch_budget_exhausted,
        "skipped_refetch_failed": skipped_refetch_failed,
        "refetch_failures": refetch_failures,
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
    text_cache_fallbacks: Sequence[str | Path] = (),
    max_files: int = DEFAULT_MAX_FILES,
    download_timeout: float = DEFAULT_DOWNLOAD_TIMEOUT,
    download_retries: int = DEFAULT_DOWNLOAD_RETRIES,
    refetch_request_budget: int | None = None,
) -> tuple[dict[str, Any], int]:
    """도메인별 그림자 적재를 실행하고 요약과 종료 코드를 돌려준다."""
    if domain not in (DOMAIN_METHOD, DOMAIN_RISK):
        raise ValueError(f"지원하지 않는 도메인입니다: {domain}")
    if not base_version.strip():
        raise ValueError("base-version은 비어 있을 수 없습니다.")
    if refetch_request_budget is None:
        refetch_request_budget = REFETCH_REQUEST_BUDGET
    if max_files < 1:
        raise ValueError("max-files는 1 이상이어야 합니다.")
    if download_timeout <= 0:
        raise ValueError("download-timeout은 양수여야 합니다.")
    if download_retries < 0:
        raise ValueError("download-retries는 0 이상이어야 합니다.")
    if refetch_request_budget < 0:
        raise ValueError("refetch-request-budget은 0 이상이어야 합니다.")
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
            text_cache_root=resolve_text_store_root(text_cache_root),
            session_factory=session_factory,
            download=download,
            extractor=extractor,
            judge=judge,
            text_cache_fallbacks=[resolve_text_store_root(path) for path in text_cache_fallbacks],
            max_files=max_files,
            download_timeout=download_timeout,
            download_retries=download_retries,
            refetch_request_budget=refetch_request_budget,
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
        "--text-cache",
        default=DEFAULT_TEXT_CACHE,
        help="공고 첨부 텍스트 저장소(기본 data/text_store)",
    )
    parser.add_argument(
        "--text-cache-fallback",
        action="append",
        default=[],
        help="주 저장소에 없을 때 읽을 보조 텍스트 저장소. 여러 번 줄 수 있습니다",
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=DEFAULT_MAX_FILES,
        help="공고당 다시 받을 첨부 상한",
    )
    parser.add_argument(
        "--download-timeout",
        type=float,
        default=DEFAULT_DOWNLOAD_TIMEOUT,
        help="첨부 하나의 다운로드 제한 시간(초)",
    )
    parser.add_argument(
        "--download-retries",
        type=int,
        default=DEFAULT_DOWNLOAD_RETRIES,
        help="첨부 다운로드 재시도 횟수",
    )
    parser.add_argument(
        "--refetch-request-budget",
        type=int,
        default=REFETCH_REQUEST_BUDGET,
        help="이 실행에서 새로 내려받을 첨부 요청 상한. 0이면 무제한",
    )
    parser.add_argument("--json", action="store_true", help="요약을 JSON으로 출력합니다.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = {
        "domain": str(args.domain),
        "base_version": str(args.base_version),
        "execute": bool(args.execute),
        "allow_refetch": bool(args.allow_refetch),
        "work_dir": args.work_dir,
        "text_cache_root": str(args.text_cache),
        "text_cache_fallbacks": [str(path) for path in args.text_cache_fallback],
        "max_files": int(args.max_files),
        "download_timeout": float(args.download_timeout),
        "download_retries": int(args.download_retries),
        "refetch_request_budget": int(args.refetch_request_budget),
    }
    try:
        if args.json:
            with redirect_stdout(sys.stderr):
                summary, exit_code = run_shadow_load(**options)
        else:
            summary, exit_code = run_shadow_load(**options)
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
            f"재수집 요청 {summary['refetch_requests']}건, "
            f"재수집 실패 건너뜀 {summary['skipped_refetch_failed']}건, "
            f"적재 {summary['inserted_rows']}행, 커버리지 {summary['coverage']:.4%}"
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
