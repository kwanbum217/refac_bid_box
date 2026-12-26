"""대상 업종 키 커버리지 이력.

일일 판정 고리 끝에서 정본 모집단(2026-01-01 이후 4개 업종 적격심사 공고의 최신
차수) 가운데 규칙 키를 얻은 공고 비율을 재어
`data/judge_daily/coverage_history.jsonl` 에 한 줄씩 남깁니다.

- 모집단은 시설관리(1260)를 포함합니다. 최상위 값은 이전과 같은 4개 업종
  (MODEL_INDUSTRY_CODES 면허 코드 또는 공고명 낱말) 것이라 이력이 이어지고, 4개
  업종에 들지 않는 시설관리 공고는 `facility` 항목에 따로 셉니다.
- 모집단은 `scripts.reclass_batch.iter_core4_candidates` 한 곳만 씁니다. 정본
  `.orca/evidence/core4_prev/coverage.py` 와 같은 정의(최신 차수, 취소 제외,
  적격심사, 업종 코드·제목 라벨)입니다.
- 분모 제외는 결정 목록 `config/core4_coverage_exclusions.yaml` 으로만 뺍니다
  (사유: 원문 미지목, 적격심사 아님). 모집단 자체는 건드리지 않습니다.
- 키 있음은 `notice_method_reclassifications` 의 `rule_key` 로 봅니다. 정본
  정의와 같이 어느 차수든, 규칙 버전을 가리지 않고 키가 있는 행이 있으면 셉니다.
- 계산은 운영 DB 읽기만 합니다(SELECT). 쓰기는 이력 파일 한 줄뿐입니다.
- 100% 미만이면 키 없음 목록을 같은 기록에 남기고, 전날 기록보다 떨어지면
  호출부(`src/tasks/judge_daily_task.py`)가 기존 notifier 로 알립니다.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import bindparam
from sqlalchemy import text as sql_text

from src.app.core.config import PROJECT_ROOT
from src.app.core.timeutil import utcnow

logger = logging.getLogger(__name__)

# 정본 모집단 창. coverage.py 의 SINCE_2026 과 같습니다.
COVERAGE_SINCE = datetime(2026, 1, 1)
COVERAGE_HISTORY_NAME = "coverage_history.jsonl"
DEFAULT_EXCLUSIONS_PATH = PROJECT_ROOT / "config" / "core4_coverage_exclusions.yaml"
REASON_TEXT_NOT_FOUND = "text_not_found"
REASON_NOT_ELIGIBLE_SCREENING = "not_eligible_screening"
EXCLUSION_REASONS = (REASON_TEXT_NOT_FOUND, REASON_NOT_ELIGIBLE_SCREENING)
DEFAULT_QUERY_BATCH = 500


def _naive_utc(value: datetime) -> datetime:
    """DB 열과 비교할 수 있게 UTC naive 로 맞춥니다."""
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _normalize_bid_no(value: Any) -> str:
    return str(value or "").strip()


def load_exclusions(path: str | Path | None = None) -> dict[str, dict[str, str]]:
    """분모 제외 목록을 공고번호 표로 읽습니다.

    항목마다 `bid_ntce_no`·`decided_at`·`reason` 이 필요합니다. 사유 종류가 원문
    미지목·적격심사 아님 밖이면 ValueError 로 멈춥니다. 오타로 조용히 분모가
    빠지면 커버리지가 실제보다 좋아 보이기 때문입니다.
    """
    config_path = Path(path) if path is not None else DEFAULT_EXCLUSIONS_PATH
    document = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    entries = document.get("entries") or []
    table: dict[str, dict[str, str]] = {}
    for raw in entries:
        bid_no = _normalize_bid_no(raw.get("bid_ntce_no"))
        decided_at = str(raw.get("decided_at") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        if not bid_no or not decided_at:
            raise ValueError(f"분모 제외 항목에 공고번호나 결정 날짜가 없습니다: {raw!r}")
        if reason not in EXCLUSION_REASONS:
            raise ValueError(f"알 수 없는 분모 제외 사유입니다: {reason!r}")
        if bid_no in table:
            raise ValueError(f"분모 제외 목록에 같은 공고번호가 두 번 있습니다: {bid_no}")
        table[bid_no] = {
            "bid_ntce_no": bid_no,
            "decided_at": decided_at,
            "reason": reason,
            "note": str(raw.get("note") or ""),
        }
    return table


def _normalize_exclusions(
    exclusions: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, str]]:
    """호출부가 넘긴 제외 표를 공고번호 키와 같은 모양으로 맞춥니다."""
    table: dict[str, dict[str, str]] = {}
    for raw_bid_no, value in exclusions.items():
        bid_no = _normalize_bid_no(raw_bid_no)
        if not bid_no:
            continue
        table[bid_no] = {
            "bid_ntce_no": bid_no,
            "decided_at": str(value.get("decided_at") or ""),
            "reason": str(value.get("reason") or ""),
            "note": str(value.get("note") or ""),
        }
    return table


def find_keyed_bid_nos(db: Any, bid_nos: Sequence[str]) -> set[str]:
    """공고번호 가운데 어느 차수든 규칙 키가 있는 공고를 고릅니다."""
    wanted = {_normalize_bid_no(value) for value in bid_nos if _normalize_bid_no(value)}
    if not wanted:
        return set()
    ordered = sorted(wanted)
    found: set[str] = set()
    for start in range(0, len(ordered), DEFAULT_QUERY_BATCH):
        chunk = ordered[start : start + DEFAULT_QUERY_BATCH]
        stmt = sql_text(
            """
            SELECT DISTINCT bid_ntce_no
            FROM notice_method_reclassifications
            WHERE rule_key IS NOT NULL
              AND rule_key <> ''
              AND bid_ntce_no IN :bid_nos
            """
        ).bindparams(bindparam("bid_nos", expanding=True))
        for row in db.execute(stmt, {"bid_nos": chunk}).mappings():
            found.add(str(row["bid_ntce_no"]))
    return found


def _notice_titles(db: Any, targets: Sequence[Any]) -> dict[tuple[str, str], str]:
    """키 없음 목록에 붙일 공고명을 (공고번호, 차수) 열쇠로 찾습니다."""
    if not targets:
        return {}
    names: dict[tuple[str, str], str] = {}
    bid_nos = sorted({str(target.bid_ntce_no) for target in targets})
    for start in range(0, len(bid_nos), DEFAULT_QUERY_BATCH):
        chunk = bid_nos[start : start + DEFAULT_QUERY_BATCH]
        stmt = sql_text(
            """
            SELECT bid_ntce_no, bid_ntce_ord, bid_ntce_nm
            FROM bid_announcements
            WHERE bid_ntce_no IN :bid_nos
            """
        ).bindparams(bindparam("bid_nos", expanding=True))
        for row in db.execute(stmt, {"bid_nos": chunk}).mappings():
            key = (str(row["bid_ntce_no"]), str(row["bid_ntce_ord"]))
            names.setdefault(key, str(row["bid_ntce_nm"] or ""))
    return names


def compute_key_coverage(
    db: Any,
    *,
    now: datetime | None = None,
    exclusions: Mapping[str, Mapping[str, Any]] | None = None,
    since: datetime | None = None,
) -> dict[str, Any]:
    """정본 모집단의 키 커버리지를 계산합니다. 4개 업종과 시설관리를 나눠 셉니다."""
    from scripts.reclass_batch import iter_core4_candidates
    from src.app.services.bid_queries import MODEL_INDUSTRY_CODES

    moment = _naive_utc(now or utcnow())
    table = load_exclusions() if exclusions is None else _normalize_exclusions(exclusions)
    window_start = _naive_utc(since) if since is not None else COVERAGE_SINCE
    combined = iter_core4_candidates(db, since=window_start)
    core4_bid_nos = {
        target.bid_ntce_no
        for target in iter_core4_candidates(
            db, since=window_start, license_codes=MODEL_INDUSTRY_CODES
        )
    }
    population = [target for target in combined if target.bid_ntce_no in core4_bid_nos]
    facility = [target for target in combined if target.bid_ntce_no not in core4_bid_nos]

    record: dict[str, Any] = {
        "measured_at": moment.isoformat(timespec="seconds"),
        "measured_date": moment.date().isoformat(),
        "since": window_start.isoformat(timespec="seconds"),
        **_summarize_population(db, population, table),
        "facility": _summarize_population(db, facility, table),
    }
    return record


def _summarize_population(
    db: Any, population: Sequence[Any], table: Mapping[str, Mapping[str, str]]
) -> dict[str, Any]:
    """모집단 하나의 분모 제외·키 보유 집계를 만듭니다."""
    excluded_entries = [
        table[target.bid_ntce_no] for target in population if target.bid_ntce_no in table
    ]
    counted = [target for target in population if target.bid_ntce_no not in table]
    keyed = find_keyed_bid_nos(db, [target.bid_ntce_no for target in counted])
    missing = sorted(
        (target for target in counted if target.bid_ntce_no not in keyed),
        key=lambda target: target.bid_ntce_no,
    )
    denominator = len(counted)
    with_key = denominator - len(missing)
    coverage_pct = round(with_key / denominator * 100, 2) if denominator else None

    record: dict[str, Any] = {
        "population": len(population),
        "excluded": len(excluded_entries),
        "excluded_by_reason": dict(
            sorted(Counter(entry["reason"] for entry in excluded_entries).items())
        ),
        "excluded_notices": [
            {
                "bid_ntce_no": entry["bid_ntce_no"],
                "decided_at": entry["decided_at"],
                "reason": entry["reason"],
            }
            for entry in excluded_entries
        ],
        "denominator": denominator,
        "with_key": with_key,
        "without_key": len(missing),
        "coverage_pct": coverage_pct,
    }
    if missing:
        titles = _notice_titles(db, missing)
        record["missing_keys"] = [
            {
                "bid_ntce_no": target.bid_ntce_no,
                "bid_ntce_ord": target.bid_ntce_ord,
                "bid_ntce_nm": titles.get((target.bid_ntce_no, target.bid_ntce_ord), ""),
                "bid_ntce_dt": (
                    target.bid_ntce_dt.isoformat(timespec="seconds")
                    if target.bid_ntce_dt is not None
                    else None
                ),
            }
            for target in missing
        ]
    return record


def append_coverage_history(path: str | Path, record: Mapping[str, Any]) -> Path:
    """이력 파일 끝에 한 줄 덧붙입니다."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return target


def _read_history(path: Path) -> list[dict[str, Any]]:
    """이력 파일을 읽습니다. 깨진 줄은 건너뜁니다."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            records.append(payload)
    return records


def previous_day_coverage(path: str | Path, today: str) -> float | None:
    """오늘보다 앞선 가장 최근 날짜 기록의 커버리지를 돌려줍니다.

    같은 날 두 번째 실행은 그날 첫 실행이 아니라 전날 기록과 비교합니다.
    """
    day = str(today)
    previous: Mapping[str, Any] | None = None
    for payload in reversed(_read_history(Path(path))):
        measured_date = str(payload.get("measured_date") or "")
        if not measured_date or measured_date >= day:
            continue
        previous = payload
        break
    if previous is None:
        return None
    pct = previous.get("coverage_pct")
    if pct is None:
        return None
    try:
        return float(pct)
    except (TypeError, ValueError):
        return None


def record_coverage_history(
    db: Any,
    *,
    runtime_dir: str | Path,
    now: datetime | None = None,
    exclusions_path: str | Path | None = None,
    since: datetime | None = None,
) -> dict[str, Any]:
    """커버리지를 계산해 이력에 한 줄 남기고 전날 대비 하락 여부를 붙입니다."""
    moment = _naive_utc(now or utcnow())
    exclusions = load_exclusions(exclusions_path)
    record = compute_key_coverage(db, now=moment, exclusions=exclusions, since=since)
    history_path = Path(runtime_dir) / COVERAGE_HISTORY_NAME
    previous = previous_day_coverage(history_path, str(record["measured_date"]))
    pct = record.get("coverage_pct")
    record["previous_coverage_pct"] = previous
    record["coverage_dropped"] = bool(
        previous is not None and pct is not None and float(pct) < previous
    )
    append_coverage_history(history_path, record)
    return record
