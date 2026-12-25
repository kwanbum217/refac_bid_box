"""일일 판정 뒤에 기준표(rule_key) 없는 공고를 시험 모드로 훑는 단계.

`judge_daily_task` 가 판정·적재·커버리지 기록을 마친 뒤 이 모듈의
`run_after_daily` 를 부릅니다. 하는 일은 세 가지입니다.

1. 공유 텍스트 저장소에서 이미 받아 둔 공고 원문을 읽어 후보 문단을 만듭니다.
   네트워크를 다시 타지 않습니다(내려받기·추출은 일일 판정의 몫입니다).
2. 두 AI 투표와 규칙 검사로 기준표 배정 후보 / 사람 확인 필요를 가릅니다.
   판정 자체는 `src/app/services/judge/key_shadow.py` 가 정본입니다.
3. 결과를 `data/judge_key_shadow/` 아래 JSONL 과 상태 파일로 남기고, 새 사람
   확인 필요 건이 있을 때 하루 한 번만 알립니다.

운영 DB 는 읽기만 합니다. 판정 행을 쓰지 않고, 화면·예측 경로도 건드리지
않습니다. 어떤 예외도 일일 판정 결과로 전파되지 않습니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.app.core.config import settings
from src.app.services.judge import key_shadow
from src.tasks.notifier import notify

logger = logging.getLogger(__name__)

# 일일 판정 뒤에 도는 시험 단계의 이름. 스케줄 표시와 로그에 씁니다.
JUDGE_KEY_SHADOW_SCHEDULE_NAME = "judge_key_shadow"
STATE_FILE_NAME = "state.json"
MAX_NOTIFY_ITEMS = 5


@dataclass(frozen=True)
class StoredSegment:
    """텍스트 저장소에서 읽은 조각 하나. `select_paragraphs` 가 쓰는 모양입니다."""

    text: str
    location: str = ""
    file_name: str = ""


def shadow_dir() -> Path:
    return key_shadow.store_dir()


def enabled() -> bool:
    return key_shadow.enabled()


def load_stored_segments(
    bid_ntce_no: str,
    bid_ntce_ord: str,
    *,
    root: Path | Callable[[], Path] | None = None,
) -> list[StoredSegment]:
    """공유 텍스트 저장소에서 공고 원문 조각을 읽습니다. 없으면 빈 목록입니다."""
    try:
        from scripts import text_store
    except Exception as exc:  # 저장소 도구를 못 읽으면 시험 단계만 건너뜁니다.
        logger.debug("텍스트 저장소 도구를 읽지 못했습니다: %s", type(exc).__name__)
        return []
    store_root = root() if callable(root) else root
    if store_root is None:
        store_root = text_store.resolve_text_store_root()
    try:
        pairs = text_store.TextStore(Path(store_root)).load_notice(bid_ntce_no, bid_ntce_ord)
    except OSError as exc:
        logger.debug("공고 원문 읽기 실패(%s): %s", bid_ntce_no, type(exc).__name__)
        return []
    if not pairs:
        return []
    return [StoredSegment(text=str(content), location=str(location)) for location, content in pairs]


def _exclusion_numbers() -> list[str]:
    try:
        from src.tasks.core4_coverage_history import load_exclusions

        return list(load_exclusions().keys())
    except Exception as exc:  # 제외 목록을 못 읽어도 시험 단계는 돌립니다.
        logger.debug("커버리지 제외 목록을 읽지 못했습니다: %s", type(exc).__name__)
        return []


def run_shadow_once(
    *,
    session: Any = None,
    now: datetime | None = None,
    store_dir: Path | None = None,
    text_loader: Callable[[str, str], Sequence[Any]] | None = None,
    voters: Sequence[Any] | None = None,
    notices: Sequence[Any] | None = None,
    time_budget_seconds: float | None = None,
) -> dict[str, Any]:
    """회차 하나를 돌립니다. 예외를 밖으로 내보내지 않습니다."""
    target_dir = store_dir or shadow_dir()
    loader = text_loader or (lambda bid_no, order: load_stored_segments(bid_no, order))
    own_session = False
    try:
        if session is None and notices is None:
            from src.app.core.db import SessionLocal

            session = SessionLocal()
            own_session = True
        return key_shadow.run_shadow(
            notices=notices,
            session=session,
            text_loader=loader,
            voters=voters,
            store_dir=target_dir,
            now=now,
            time_budget_seconds=(
                key_shadow.time_budget_setting()
                if time_budget_seconds is None
                else time_budget_seconds
            ),
            max_notices=key_shadow.max_notices_setting(),
            exclude=_exclusion_numbers(),
        )
    except Exception as exc:  # 시험 단계 실패는 일일 판정을 바꾸지 않습니다.
        logger.warning("기준표 시험 모드 회차 실패: %s", type(exc).__name__)
        return {
            "status": "error",
            "error": type(exc).__name__,
            "processed": 0,
            "assigned": 0,
            "needs_human": 0,
            "new_needs_human": [],
        }
    finally:
        if own_session and session is not None:
            try:
                session.close()
            except Exception as exc:  # 정리 실패는 결과를 바꾸지 않습니다.
                logger.debug("세션 정리 실패: %s", type(exc).__name__)


def _notify_lines(summary: dict[str, Any], items: Sequence[dict[str, Any]]) -> list[str]:
    lines = [
        "시험 모드입니다. 화면·예측·운영 DB 는 바뀌지 않습니다.",
        f"모집단 {summary.get('candidates', 0):,}건 중 {summary.get('processed', 0):,}건 처리 · "
        f"배정 후보 {summary.get('assigned', 0):,}건 · "
        f"사람 확인 {summary.get('needs_human', 0):,}건",
        f"규칙 버전 {summary.get('rule_version')} · 프롬프트 {summary.get('prompt_version')} · "
        f"비용 ${float(summary.get('cost_usd') or 0):.4f}",
    ]
    for item in items[:MAX_NOTIFY_ITEMS]:
        reasons = ", ".join(str(reason) for reason in item.get("reasons", []))
        lines.append(
            f"- {item.get('bid_ntce_no')}-{item.get('bid_ntce_ord')} "
            f"{(item.get('title') or '')[:40]} ({reasons})"
        )
    return lines


def _pending_needs(state: dict[str, Any]) -> list[dict[str, Any]]:
    """확인 필요 기록 가운데 아직 알리지 못한 공고입니다. 앞 회차 것도 남아 있습니다."""
    sent = set(state.get("notified_keys") or [])
    pending: dict[str, dict[str, Any]] = {}
    try:
        lines = (shadow_dir() / "needs_human.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        key = item.get("notice_key") if isinstance(item, dict) else None
        if key and key not in sent:
            pending[str(key)] = item
    return list(pending.values())


async def _maybe_notify(summary: dict[str, Any], state: dict[str, Any], today: str) -> bool:
    """하루 한 번만 알리고, 알린 공고를 state 에 남깁니다."""
    if state.get("last_notified_date") == today or not settings.MLOPS_WEBHOOK_URL:
        return False
    items = _pending_needs(state)
    if not items:
        return False
    await notify(
        "기준표 시험 모드: 사람 확인 필요",
        [*_notify_lines(summary, items), f"아직 알리지 않은 확인 필요 {len(items):,}건"],
        level="info",
    )
    sent = set(state.get("notified_keys") or [])
    state["notified_keys"] = sorted(sent | {str(item["notice_key"]) for item in items})
    state["last_notified_date"] = today
    return True


async def run_after_daily(
    daily_result: dict[str, Any] | None = None,
    *,
    time_budget_seconds: float | None = None,
) -> dict[str, Any]:
    """일일 판정 뒤에 부르는 진입점. 실패해도 예외를 내보내지 않습니다."""
    if not enabled():
        return {"status": "disabled"}
    started = datetime.now(UTC)
    summary = await asyncio.to_thread(
        run_shadow_once, now=started, time_budget_seconds=time_budget_seconds
    )
    state_path = shadow_dir() / STATE_FILE_NAME
    state = key_shadow.load_state(state_path)
    today = started.date().isoformat()
    notified = False
    try:
        notified = await _maybe_notify(summary, state, today)
    except Exception as exc:  # 알림 실패는 시험 단계 결과를 바꾸지 않습니다.
        logger.debug("기준표 시험 모드 알림 실패: %s", type(exc).__name__)
    state.update(
        {
            "checked_at": started.isoformat(timespec="seconds"),
            "status": summary.get("status"),
            "processed": int(summary.get("processed") or 0),
            "assigned": int(summary.get("assigned") or 0),
            "needs_human": int(summary.get("needs_human") or 0),
            "candidates": int(summary.get("candidates") or 0),
            "rule_version": summary.get("rule_version"),
            "prompt_version": summary.get("prompt_version"),
            "cost_usd": float(summary.get("cost_usd") or 0.0),
            "notified": notified,
            "daily_status": None if daily_result is None else daily_result.get("status"),
        }
    )
    try:
        key_shadow.save_state(state_path, state)
    except OSError as exc:
        logger.warning("기준표 시험 모드 상태 기록 실패: %s", exc)
    summary["notified"] = notified
    return summary


def task_name() -> str:
    """스케줄 표시용 이름."""
    return JUDGE_KEY_SHADOW_SCHEDULE_NAME
