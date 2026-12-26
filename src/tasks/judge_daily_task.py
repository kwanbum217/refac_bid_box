"""대상 업종 새 공고 일일 판정 고리.

파견·경비·위생관리·유료직업소개·시설관리 업종의 새 공고를 매일 골라 첨부 텍스트
추출(`data/text_store`)과 낙찰방법 판정을 거쳐 `notice_method_reclassifications`
에 적재하고, 실행 기록과 알림까지 한 번에 남깁니다. `AGENTS.md` 2026-12-16 결정
(설계 A안 + B3, T1·T2·T3·T6)의 구현입니다.

흐름:
1. 모집단 선정 - `scripts.reclass_batch.iter_core4_daily_candidates`. 최근 3일(당일 +
   유예 2일) 공고 중 4개 업종 적격심사 공고(`iter_core4_candidates`)와 추가 유형
   낙030022·낙030004 공고(`iter_core4_extra_candidates`)의 최신 차수. 첨부 URL 이
   없는 공고도 포함합니다. 기존 커버리지 분모는 `iter_core4_candidates` 그대로이고,
   추가 유형 잔량은 `extra_core4_backlog` 로 따로 보고합니다.
2. 이미 판정됨 - 현 `RULE_VERSION` 행이 있는 (공고번호, 차수)는 건너뜁니다.
3. 판정 - `scripts.reclass_batch.process_notice` 재사용. 첨부 URL 이 아예 없으면
   내려받기 없이 `undetermined`(사유 `no_attachment_url`)로 기록합니다.
4. 적재 - `scripts.load_method_reclass.apply_judge_results` 로 행 단위 검증 후
   insert-only 적재(기존 행 불변).
5. 커버리지 - 정본 모집단의 4개 업종 키 커버리지를 세어
   `data/judge_daily/coverage_history.jsonl` 에 한 줄 남깁니다(100% 미만이면 키
   없음 목록 포함). 실패해도 판정 실행은 계속합니다.
6. 알림 - 실패·부분 실패, 24시간 넘은 미판정 잔량 정체, 또는 전날보다 떨어진
   키 커버리지를 웹훅 1회로 알립니다.

연속 실패 5건이면 실행을 멈추고 실패 목록을 `data/judge_daily/failures_*.json`
에 남깁니다. 운영 절차는 `docs/ops/judge_daily_loop.md` 를 봅니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.app.core.config import settings
from src.app.core.db import SessionLocal
from src.app.core.observability import traced_worker_task
from src.app.core.timeutil import utcnow
from src.tasks.core4_coverage_history import record_coverage_history
from src.tasks.error_payload import safe_error
from src.tasks.notifier import notify
from src.tasks.scheduled_tasks import (
    SCHEDULE_CLAIM_MIN_TTL_SECONDS,
    ScheduleClaimResult,
    ScheduleClaimStatus,
    _record_schedule,
    acquire_schedule_claim,
    release_schedule_claim,
)

logger = logging.getLogger(__name__)

JUDGE_DAILY_SCHEDULE_NAME = "judge_daily"
# 낮 증분 수집 뒤 이어 실행할 때도 같은 Arq 잡 이름으로 큐에 넣습니다.
JUDGE_DAILY_JOB_NAME = "judge_daily_task"
JUDGE_DAILY_JOB_TIMEOUT_SECONDS = 3600
JUDGE_DAILY_CLAIM_KEY = "bidbox:schedule:judge_daily_claim"
# 선점 TTL 은 잡 타임아웃 이상이어야 실행 중 만료로 중복 실행되지 않습니다.
JUDGE_DAILY_CLAIM_TTL_SECONDS = max(
    int(JUDGE_DAILY_JOB_TIMEOUT_SECONDS),
    SCHEDULE_CLAIM_MIN_TTL_SECONDS,
)
# KST 03:30·21:40. 컨테이너 TZ 가 Asia/Seoul 이고 WorkerSettings 에 timezone 을
# 따로 두지 않아 arq 크론은 이 KST 시각을 그대로 해석합니다.
JUDGE_DAILY_CRON_KST: tuple[tuple[int, int], ...] = ((3, 30), (21, 40))
# 판정 창. 당일과 유예 2일입니다. 하루 2회 도는 동안 실패한 공고를 다음 실행이
# 다시 집어야 하므로 하루보다 넓게 잡습니다.
JUDGE_DAILY_WINDOW_DAYS = 3
JUDGE_DAILY_MAX_CONSECUTIVE_FAILURES = 5
JUDGE_DAILY_OVERDUE_HOURS = 24
# 잔량 지표는 최근 30일 모집단을 봅니다. 3일 창만 보면 오래 방치된 미판정이
# 창 밖으로 밀려나며 사라진 것처럼 보입니다.
JUDGE_DAILY_BACKLOG_WINDOW_DAYS = 30
JUDGE_DAILY_RUNTIME_DIR = Path("data/judge_daily")
JUDGE_DAILY_STATE_PATH = JUDGE_DAILY_RUNTIME_DIR / "state.json"
JUDGE_DAILY_COVERAGE_HISTORY = JUDGE_DAILY_RUNTIME_DIR / "coverage_history.jsonl"
NO_ATTACHMENT_URL_ERROR = "no_attachment_url"
# 기준표가 빈 공고를 골라 보는 시험 단계의 결과 키입니다. 판정 결과를 바꾸지 않고
# 실패해도 판정 실행을 실패시키지 않습니다.
JUDGE_KEY_SHADOW_RESULT_KEY = "key_shadow"
# 운영 경로가 판정과 커버리지 기록을 마쳤다는 표식입니다. 시험 단계가 읽고 지웁니다.
JUDGE_KEY_SHADOW_READY_KEY = "key_shadow_ready"
# 잡 제한 앞에 남기는 여유와, 이보다 짧으면 시험 단계를 거르는 시간(초).
JUDGE_KEY_SHADOW_JOB_MARGIN_SECONDS = 120
JUDGE_KEY_SHADOW_MIN_SECONDS = 180


async def _run_key_shadow_step(result: dict[str, Any], *, started: float | None = None) -> None:
    """일일 판정 뒤에 기준표 시험 단계를 돌려 결과에 요약만 붙입니다.

    판정 결과(status·건수·알림)는 건드리지 않습니다. 단계가 실패·시간 초과·비활성이면
    그 사실만 `key_shadow` 에 적고 넘어갑니다.
    """
    from src.app.services.judge import key_shadow

    ready = result.pop(JUDGE_KEY_SHADOW_READY_KEY, False)
    if not key_shadow.enabled():
        result[JUDGE_KEY_SHADOW_RESULT_KEY] = {"status": "disabled"}
        return
    if not ready:
        # 판정과 커버리지 기록까지 끝난 회차에만 시험 단계를 붙입니다.
        result[JUDGE_KEY_SHADOW_RESULT_KEY] = {"status": "skipped", "reason": "daily_incomplete"}
        return
    timeout = key_shadow.timeout_setting()
    if started is not None:
        # arq 잡 제한 안에서 끝나야 합니다. 판정이 길었으면 시험 단계를 거릅니다.
        remaining = (
            JUDGE_DAILY_JOB_TIMEOUT_SECONDS
            - (time.monotonic() - started)
            - JUDGE_KEY_SHADOW_JOB_MARGIN_SECONDS
        )
        if remaining < JUDGE_KEY_SHADOW_MIN_SECONDS:
            logger.info("남은 잡 시간이 모자라 기준표 시험 단계를 건너뜁니다")
            result[JUDGE_KEY_SHADOW_RESULT_KEY] = {
                "status": "skipped",
                "reason": "job_time_exhausted",
            }
            return
        timeout = min(timeout, remaining)
    # 끊긴 뒤에도 스레드는 계속 돌므로 회차 예산을 제한 시간보다 짧게 둡니다.
    budget = min(
        key_shadow.time_budget_setting(),
        max(0.0, timeout - JUDGE_KEY_SHADOW_JOB_MARGIN_SECONDS),
    )
    try:
        from src.tasks.judge_key_shadow import run_after_daily

        shadow = await asyncio.wait_for(
            run_after_daily(result, time_budget_seconds=budget), timeout=timeout
        )
    except Exception as exc:
        logger.warning("기준표 시험 단계를 건너뜁니다: %s", type(exc).__name__)
        result[JUDGE_KEY_SHADOW_RESULT_KEY] = {"status": "error", "error": type(exc).__name__}
        return
    result[JUDGE_KEY_SHADOW_RESULT_KEY] = shadow


def _naive_utc(value: datetime) -> datetime:
    """DB 열과 비교할 수 있게 UTC naive 로 맞춥니다."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _judge_daily_enabled() -> bool:
    """켜짐/꺼짐을 판단합니다.

    설정 클래스에 필드가 있으면 그 값을 따르고, 없으면 `JUDGE_DAILY_ENABLED`
    환경변수를 읽습니다(기본 켜짐). 설정 필드 등록 전까지의 임시 경로입니다.
    """
    configured = getattr(settings, "JUDGE_DAILY_ENABLED", None)
    if configured is not None:
        return bool(configured)
    raw = os.environ.get("JUDGE_DAILY_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def judge_daily_since(
    now: datetime | None = None,
    *,
    window_days: int = JUDGE_DAILY_WINDOW_DAYS,
) -> datetime:
    """판정 창 시작(UTC naive)을 구합니다. 창은 당일 포함 window_days 일입니다."""
    moment = _naive_utc(now or utcnow())
    days = max(1, int(window_days))
    return (moment - timedelta(days=days - 1)).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )


def count_pending_core4_candidates(
    db: Any,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """판정 창의 4개 업종 후보(추가 유형 포함) 중 현 규칙 버전 미판정 건수를 셉니다.

    `_run_judge_daily` 와 같은 모집단(`iter_core4_daily_candidates`)과 같은 판정
    이력(`find_judged_notice_keys`, 현 `RULE_VERSION`)을 써서, 남은 후보가 0건이면
    판정 작업을 부르지 않도록 합니다.
    """
    from scripts import reclass_batch as batch

    since = judge_daily_since(now)
    candidates = batch.iter_core4_daily_candidates(db, since=since)
    judged_keys = batch.find_judged_notice_keys(
        db,
        [(target.bid_ntce_no, target.bid_ntce_ord) for target in candidates],
        rule_version=batch.RULE_VERSION,
    )
    judged = sum(
        1 for target in candidates if (target.bid_ntce_no, target.bid_ntce_ord) in judged_keys
    )
    return {
        "candidates": len(candidates),
        "judged": judged,
        "pending": len(candidates) - judged,
    }


def _is_download_failure(record: Mapping[str, Any]) -> bool:
    """내려받기 실패로 판정 근거를 얻지 못한 레코드인지 봅니다.

    첨부 URL 이 없어 근거가 없는 경우(`no_attachment_url`)는 연결 문제가 아니라
    공고 자체의 상태이므로 실패로 세지 않습니다. 연속 실패 중단이 네트워크
    장애만 잡도록 경계를 여기에 둡니다.
    """
    return "download_failed" in str(record.get("error") or "")


def _write_failure_log(runtime_dir: Path, payload: Mapping[str, Any]) -> str | None:
    """실패 목록을 런타임 파일로 남깁니다. 쓰기 실패는 실행을 막지 않습니다."""
    run_at = str(payload.get("run_at") or "")
    name = f"failures_{run_at.replace(':', '').replace('-', '').replace('+', '')}.json"
    try:
        runtime_dir.mkdir(parents=True, exist_ok=True)
        (runtime_dir / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        logger.warning("판정 실패 목록 파일을 쓰지 못했습니다: %s", runtime_dir)
        return None
    return name


def _load_state(path: Path) -> dict[str, Any]:
    """직전 실행 상태를 읽습니다. 없거나 깨졌으면 빈 dict 입니다."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_state(path: Path, payload: Mapping[str, Any]) -> None:
    """다음 실행이 잔량 추이를 볼 수 있게 상태를 남깁니다."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        logger.warning("판정 고리 상태 파일을 쓰지 못했습니다: %s", path)


def _alert_reason(result: Mapping[str, Any], previous_overdue: int | None) -> str | None:
    """알림을 보낼 사유를 정합니다. None 이면 조용히 끝냅니다."""
    status = str(result.get("status") or "failed")
    if status in {"failed", "partial", "error", "stale"}:
        return f"status:{status}"
    overdue = int(result.get("overdue_24h") or 0)
    if overdue > 0 and (previous_overdue is None or overdue >= int(previous_overdue)):
        return "backlog_not_decreasing"
    coverage = result.get("key_coverage")
    if isinstance(coverage, Mapping) and coverage.get("coverage_dropped"):
        return "key_coverage_dropped"
    return None


def _alert_title(result: Mapping[str, Any]) -> str:
    if str(result.get("status") or "") == "error":
        return "4개 업종 일일 판정 실행 실패"
    return "4개 업종 일일 판정 경고"


def _alert_lines(result: Mapping[str, Any], reason: str) -> list[str]:
    """웹훅 본문을 만듭니다. 사람이 바로 다음 행동을 고를 수 있게 씁니다."""
    failures = list(result.get("failures") or [])
    status = str(result.get("status") or "")
    candidates = int(result.get("candidates") or 0)
    if status == "error":
        error_type = str(result.get("error_type") or "Exception")
        error_summary = str(result.get("error") or "요약 없음")
        population = (
            f"모집단 수집 {candidates:,}건(미수집)"
            if candidates == 0
            else f"모집단 {candidates:,}건"
        )
        lines = [
            f"실행 실패: {error_type}: {error_summary} · {population} · "
            f"이번 판정 {int(result.get('judged') or 0):,}건(미집계) · "
            f"새 행 {int(result.get('written') or 0):,}건(미집계)",
            "미판정 잔량 미집계 · 24시간 초과 미집계",
        ]
    else:
        lines = [
            f"모집단 {candidates:,}건 · "
            f"이번 판정 {int(result.get('judged') or 0):,}건 · "
            f"새 행 {int(result.get('written') or 0):,}건",
            f"미판정 잔량 {int(result.get('unjudged') or 0):,}건 · "
            f"24시간 초과 {int(result.get('overdue_24h') or 0):,}건",
        ]
    if failures:
        sample = ", ".join(
            f"{item.get('bid_ntce_no')}_{item.get('bid_ntce_ord')}" for item in failures[:5]
        )
        lines.append(f"이번 실행 실패 {len(failures)}건: {sample}")
    if result.get("consecutive_failure_stop"):
        lines.append(
            f"연속 실패 {JUDGE_DAILY_MAX_CONSECUTIVE_FAILURES}건에서 중단했습니다. "
            "다음 실행 전에 원인을 확인하십시오."
        )
    extra_backlog = result.get("extra_core4_backlog")
    if isinstance(extra_backlog, Mapping) and int(extra_backlog.get("population") or 0) > 0:
        lines.append(
            f"추가 유형(낙030022·낙030004) 미판정 "
            f"{int(extra_backlog.get('unjudged') or 0):,}건 · "
            f"24시간 초과 {int(extra_backlog.get('overdue_24h') or 0):,}건"
        )
    if reason == "backlog_not_decreasing":
        lines.append("24시간을 넘긴 미판정 잔량이 줄지 않았습니다.")
    if result.get("failure_log"):
        lines.append(f"실패 목록: {JUDGE_DAILY_RUNTIME_DIR / str(result['failure_log'])}")
    coverage = result.get("key_coverage")
    if isinstance(coverage, Mapping) and coverage.get("coverage_pct") is not None:
        lines.append(
            f"4개 업종 키 커버리지 {float(coverage['coverage_pct']):.2f}% "
            f"(키 있음 {int(coverage.get('with_key') or 0):,}건 · "
            f"키 없음 {int(coverage.get('without_key') or 0):,}건 · "
            f"분모 {int(coverage.get('denominator') or 0):,}건 · "
            f"제외 {int(coverage.get('excluded') or 0):,}건)"
        )
        facility = coverage.get("facility")
        if isinstance(facility, Mapping) and facility.get("coverage_pct") is not None:
            lines.append(
                f"시설관리 키 커버리지 {float(facility['coverage_pct']):.2f}% "
                f"(키 있음 {int(facility.get('with_key') or 0):,}건 · "
                f"분모 {int(facility.get('denominator') or 0):,}건)"
            )
        if coverage.get("coverage_dropped"):
            lines.append(
                f"전일 커버리지 {float(coverage['previous_coverage_pct']):.2f}% 보다 떨어졌습니다."
            )
            missing = list(coverage.get("missing_keys") or [])
            if missing:
                sample = ", ".join(str(item.get("bid_ntce_no")) for item in missing[:5])
                lines.append(f"키 없음 {len(missing)}건: {sample}")
        if coverage.get("without_key"):
            lines.append(f"커버리지 이력: {JUDGE_DAILY_COVERAGE_HISTORY}")
    lines.extend(
        [
            "",
            "지연 확인: uv run python scripts/report_judge_freshness.py",
            "수동 백필: uv run python scripts/reclass_batch.py --core4-backfill "
            "--since YYYY-MM-DD --until YYYY-MM-DD",
            "절차 문서: docs/ops/judge_daily_loop.md",
        ]
    )
    return lines


def _failure_reason(failures: Sequence[Mapping[str, Any]], *, stopped: bool) -> str:
    """실행 이력에 남길 사유 한 줄입니다."""
    head = failures[0] if failures else {}
    detail = f"{head.get('bid_ntce_no')}_{head.get('bid_ntce_ord')} {head.get('error')}"
    if stopped:
        return f"연속 실패 {len(failures)}건으로 중단: {detail}"
    return f"실패 {len(failures)}건: {detail}"


def _backlog_report(db: Any, *, now: datetime) -> dict[str, Any]:
    """미판정 잔량 지표를 신선도 리포트 정의로 셉니다."""
    from scripts.report_judge_freshness import build_freshness_report

    return build_freshness_report(
        db,
        now=now,
        window_days=JUDGE_DAILY_BACKLOG_WINDOW_DAYS,
    )


def _extra_backlog_report(db: Any, *, now: datetime) -> dict[str, Any]:
    """추가 유형(낙030022·낙030004) 잔량을 기존 분모와 따로 셉니다."""
    from datetime import timedelta

    from scripts import reclass_batch as batch

    days = max(1, int(JUDGE_DAILY_BACKLOG_WINDOW_DAYS))
    since = now - timedelta(days=days)
    candidates = batch.iter_core4_extra_candidates(db, since=since)
    keys = [(target.bid_ntce_no, target.bid_ntce_ord) for target in candidates]
    judged_keys = batch.find_judged_notice_keys(
        db,
        keys,
        rule_version=batch.RULE_VERSION,
    )
    unjudged = [
        target
        for target in candidates
        if (target.bid_ntce_no, target.bid_ntce_ord) not in judged_keys
    ]
    overdue = 0
    max_delay = 0.0
    for target in unjudged:
        if target.bid_ntce_dt is None:
            continue
        dt = target.bid_ntce_dt
        if dt.tzinfo is not None:
            dt = dt.astimezone(UTC).replace(tzinfo=None)
        hours = round((now - dt).total_seconds() / 3600, 1)
        max_delay = max(max_delay, hours)
        if hours >= 24:
            overdue += 1
    population = len(candidates)
    return {
        "window_days": days,
        "since": since.isoformat(timespec="seconds"),
        "population": population,
        "judged": population - len(unjudged),
        "unjudged": len(unjudged),
        "overdue_24h": overdue,
        "max_delay_hours": round(max_delay, 1),
    }


def _run_judge_daily(
    db: Any,
    *,
    since: datetime,
    until: datetime | None = None,
    text_cache: Any,
    work_dir: Path,
    runtime_dir: Path,
    download: Callable[[str], bytes | None],
    extractor: Any = None,
    judge: Any = None,
    limit: int = 0,
    max_files: int | None = None,
    max_consecutive_failures: int = JUDGE_DAILY_MAX_CONSECUTIVE_FAILURES,
    now: datetime | None = None,
) -> dict[str, Any]:
    """판정 창의 새 공고를 골라 판정·적재하고 집계를 돌려줍니다.

    모집단은 기존 4개 업종 적격심사(`iter_core4_candidates`)에 추가 유형
    (`iter_core4_extra_candidates`)을 더합니다. 지연 집계는 기존 분모와 분리해
    별도 필드로 보고합니다.
    """
    from scripts import load_method_reclass
    from scripts import reclass_batch as batch

    moment = _naive_utc(now or utcnow())
    candidates = batch.iter_core4_daily_candidates(db, since=since, until=until)
    extra_candidates = batch.iter_core4_extra_candidates(db, since=since, until=until)
    extra_count = len(extra_candidates)
    core4_count = max(0, len(candidates) - extra_count)
    judged_keys = batch.find_judged_notice_keys(
        db,
        [(target.bid_ntce_no, target.bid_ntce_ord) for target in candidates],
        rule_version=batch.RULE_VERSION,
    )
    pending = [
        target
        for target in candidates
        if (target.bid_ntce_no, target.bid_ntce_ord) not in judged_keys
    ]
    skipped_existing = len(candidates) - len(pending)
    if limit and limit > 0:
        pending = pending[:limit]

    files_cap = batch.DEFAULT_MAX_FILES if max_files is None else max_files
    extract = batch.extract_text if extractor is None else extractor
    decide = batch.judge_notice_texts if judge is None else judge
    work_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    consecutive = 0
    stopped = False
    for target in pending:
        label = {
            "bid_ntce_no": target.bid_ntce_no,
            "bid_ntce_ord": target.bid_ntce_ord,
        }
        try:
            if batch.notice_has_attachment_urls(target):
                record = batch.process_notice(
                    target,
                    max_files=files_cap,
                    download=download,
                    extractor=extract,
                    judge=decide,
                    text_cache=text_cache,
                    work_dir=work_dir,
                )
            else:
                # 첨부가 없는 공고도 흔적을 남겨야 미판정 대기와 구분됩니다(G6).
                record = batch.build_record(
                    target,
                    batch.ReclassVerdict(
                        verdict=batch.VERDICT_UNDETERMINED,
                        reason=NO_ATTACHMENT_URL_ERROR,
                    ),
                    files_total=0,
                    files_used=0,
                    extract_failed=True,
                    error=NO_ATTACHMENT_URL_ERROR,
                )
        except Exception as exc:
            logger.exception(
                "공고 판정 예외: %s_%s",
                target.bid_ntce_no,
                target.bid_ntce_ord,
            )
            failures.append({**label, "error": safe_error(exc)})
            consecutive += 1
        else:
            if record is None:
                # 재판정 캐시가 없는 경우입니다. 다음 실행이 다시 집습니다.
                continue
            records.append(record)
            if _is_download_failure(record):
                failures.append({**label, "error": record.get("error")})
                consecutive += 1
            else:
                consecutive = 0
        if consecutive >= max(1, int(max_consecutive_failures)):
            stopped = True
            logger.warning(
                "연속 실패 %d건으로 일일 판정을 중단합니다",
                consecutive,
            )
            break

    applied = load_method_reclass.apply_judge_results(db, records)
    failure_log = (
        _write_failure_log(
            runtime_dir,
            {
                "run_at": moment.isoformat(timespec="seconds"),
                "since": since.isoformat(timespec="seconds"),
                "failures": failures,
            },
        )
        if failures
        else None
    )
    backlog = _backlog_report(db, now=moment)
    extra_backlog = _extra_backlog_report(db, now=moment)
    coverage: dict[str, Any] | None = None
    coverage_error: dict[str, str] | None = None
    try:
        coverage = record_coverage_history(db, runtime_dir=runtime_dir, now=moment)
    except Exception as exc:
        # 커버리지 이력은 부가 지표입니다. 실패해도 판정 실행은 계속합니다.
        logger.warning("4개 업종 키 커버리지 이력을 남기지 못했습니다: %s", exc)
        coverage_error = safe_error(exc)

    status = "failed" if stopped else ("partial" if failures else "success")
    result: dict[str, Any] = {
        "status": status,
        "since": since.isoformat(timespec="seconds"),
        "candidates": len(candidates),
        "core4_candidates": core4_count,
        "extra_candidates": extra_count,
        "skipped_existing": skipped_existing,
        "pending": len(pending),
        "judged": len(records),
        "written": applied["written"],
        "accepted": applied["accepted"],
        "record_errors": applied["errors"],
        "verdicts": applied["verdicts"],
        "undetermined": sum(
            1 for record in records if record["verdict"] == batch.VERDICT_UNDETERMINED
        ),
        "failures": failures,
        "consecutive_failure_stop": stopped,
        "failure_log": failure_log,
        "unjudged": backlog["unjudged"],
        "overdue_24h": backlog["overdue_24h"],
        "max_delay_hours": backlog["max_delay_hours"],
        "extra_core4_backlog": extra_backlog,
    }
    if coverage is not None:
        result["key_coverage"] = coverage
    if coverage_error is not None:
        result["key_coverage_error"] = coverage_error
    if failures:
        result["error"] = _failure_reason(failures, stopped=stopped)
    return result


def run_core4_backfill(
    db: Any,
    *,
    since: datetime,
    until: datetime | None = None,
    text_cache: Any,
    work_dir: Path,
    download: Callable[[str], bytes | None],
    runtime_dir: Path | None = None,
    extractor: Any = None,
    judge: Any = None,
    limit: int = 0,
    max_files: int | None = None,
    max_consecutive_failures: int = JUDGE_DAILY_MAX_CONSECUTIVE_FAILURES,
    now: datetime | None = None,
) -> dict[str, Any]:
    """기간을 지정한 1회 백필입니다. 일일 판정과 같은 경로로 판정·적재합니다."""
    return _run_judge_daily(
        db,
        since=since,
        until=until,
        text_cache=text_cache,
        work_dir=work_dir,
        runtime_dir=JUDGE_DAILY_RUNTIME_DIR if runtime_dir is None else runtime_dir,
        download=download,
        extractor=extractor,
        judge=judge,
        limit=limit,
        max_files=max_files,
        max_consecutive_failures=max_consecutive_failures,
        now=now,
    )


def _run_judge_daily_thread() -> dict[str, Any]:
    """운영 경로: 운영 DB·공유 텍스트 저장소·HTTP 내려받기로 한 번 돕니다."""
    from scripts import reclass_batch as batch

    db = SessionLocal()
    try:
        now = utcnow()
        text_cache = batch.TextStore(
            batch.resolve_text_store_root(),
            source=batch.SOURCE_EXTRACT,
            extractor_version=batch.extractor_version(),
        )
        fetcher = batch.HttpAttachmentFetcher(batch.RateLimiter())
        result = _run_judge_daily(
            db,
            since=judge_daily_since(now),
            text_cache=text_cache,
            work_dir=Path(batch.DEFAULT_WORK_DIR),
            runtime_dir=JUDGE_DAILY_RUNTIME_DIR,
            download=fetcher.get,
            now=now,
        )
        result[JUDGE_KEY_SHADOW_READY_KEY] = True
        return result
    finally:
        db.close()


def _acquire_judge_daily_claim() -> ScheduleClaimResult:
    """일일 판정 선점을 원자적으로 얻습니다. Redis 장애는 선점 없이 진행합니다."""
    return acquire_schedule_claim(
        JUDGE_DAILY_SCHEDULE_NAME,
        key=JUDGE_DAILY_CLAIM_KEY,
        ttl_seconds=JUDGE_DAILY_CLAIM_TTL_SECONDS,
    )


@traced_worker_task
@_record_schedule(JUDGE_DAILY_SCHEDULE_NAME)
async def judge_daily_task(ctx: dict[str, Any]) -> dict[str, Any]:
    """4개 업종 새 공고를 판정해 적재하고, 실패나 잔량 정체를 알립니다."""
    if not _judge_daily_enabled():
        return {"status": "skipped", "reason": "disabled", "candidates": 0}

    claim = _acquire_judge_daily_claim()
    if claim.status == ScheduleClaimStatus.ALREADY_CLAIMED:
        logger.info("일일 판정 고리가 이미 실행 중이라 이번 실행을 건너뜁니다")
        return {"status": "skipped", "reason": "already_running", "candidates": 0}
    if not claim.acquired:
        logger.warning("일일 판정 선점을 얻지 못해 선점 없이 진행합니다: %s", claim.status)

    from src.tasks.worker import heavy_task_guard

    started = time.monotonic()
    try:
        async with heavy_task_guard(JUDGE_DAILY_SCHEDULE_NAME):
            try:
                result = await asyncio.to_thread(_run_judge_daily_thread)
            except Exception as exc:
                logger.exception("일일 판정 고리 실행 실패")
                result = {
                    "status": "error",
                    "candidates": 0,
                    "judged": 0,
                    "written": 0,
                    "failures": [],
                    **safe_error(exc),
                }
            previous = _load_state(JUDGE_DAILY_STATE_PATH).get("overdue_24h")
            reason = _alert_reason(result, previous)
            if reason:
                await notify(
                    _alert_title(result),
                    _alert_lines(result, reason),
                    level="warning",
                )
                result["alert_sent"] = True
            _save_state(
                JUDGE_DAILY_STATE_PATH,
                {
                    "checked_at": utcnow().isoformat(timespec="seconds"),
                    "status": result.get("status"),
                    "overdue_24h": int(result.get("overdue_24h") or 0),
                    "unjudged": int(result.get("unjudged") or 0),
                    "alert_reason": reason,
                },
            )
    finally:
        if claim.acquired and claim.token:
            release_schedule_claim(key=JUDGE_DAILY_CLAIM_KEY, token=claim.token)
    # 판정의 알림·상태 저장을 끝내고 잠금을 푼 뒤에 시험 단계를 돌립니다.
    await _run_key_shadow_step(result, started=started)
    return result
