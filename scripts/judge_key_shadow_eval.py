"""기준표 시험 모드(shadow)의 정확도를 재는 도구.

정답 세트는 둘입니다.

- 세트 A: 지금 규칙으로 `rule_key` 가 정해진 4개 업종 공고 150건. 기준표와 기관이
  고르게 섞이도록 층화 표본을 뽑고, 처음 한 번 정한 분할(조정용 50건 / 최종
  측정용 100건)을 `data/judge_key_shadow/set_a.lock.json` 에 굳혀 이후 실행은 그
  파일만 씁니다. 최종 측정용 100건은 `--final` 로 한 번만 돌리는 몫입니다.
  세트 A 의 정답은 사람이 아니라 **규칙이 만든 것**이라, 규칙이 틀린 공고에서는
  정답도 틀릴 수 있습니다. 이 한계는 문서에 적습니다.
- 세트 B: 사람이 원문을 조사해 확정한 22건(배정 가능 11 + 사람 확인 필요 11).
  코드에 고정되어 있어 DB 가 바뀌어도 흔들리지 않습니다.

정답 키는 절대 AI 입력에 넣지 않습니다. 선택지는 `key_shadow.build_options` 가
공고 정보(기관·공고일·추정가격·업종)만 보고 좁히고, 정답은 채점 단계에서만
씁니다. 측정 기록에는 프롬프트 버전·규칙 버전·측정 시각을 남기고, 고정 뒤에
프롬프트가 바뀌었으면 `prompt_changed_after_lock` 으로 표시합니다.

사용 예:
    uv run python scripts/judge_key_shadow_eval.py --set b
    uv run python scripts/judge_key_shadow_eval.py --set a --lock-set-a
    uv run python scripts/judge_key_shadow_eval.py --set both --final
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text as sql_text

from src.app.services.judge import key_shadow
from src.app.services.judge.key_shadow import (
    ASSIGNED,
    NEEDS_HUMAN,
    NO_STANDARD,
    NoticeContext,
    ShadowRequest,
    build_options,
    build_voters,
    classify_votes,
    notice_context_from_target,
    select_paragraphs,
)

SET_A_TUNING = 50
SET_A_FINAL = 100
SET_A_TOTAL = SET_A_TUNING + SET_A_FINAL
DEFAULT_DIR = Path("data/judge_key_shadow")
LOCK_NAME = "set_a.lock.json"
LEDGER_NAME = "measurements.jsonl"

# 정답 세트 표본을 뽑는 질의. 조건이 하나만 달라 문자열을 나눠 둡니다.
KEYED_POPULATION_SQL = (
    "SELECT bid_ntce_no, bid_ntce_ord, rule_key, institution FROM notice_method_reclassifications "
    "WHERE rule_version = :rule_version AND verdict = 'qualification' "
    "AND rule_key IS NOT NULL AND TRIM(rule_key) <> '' "
    "ORDER BY bid_ntce_no DESC, bid_ntce_ord DESC LIMIT :limit"
)

# 사람이 원문을 조사해 확정한 정답 세트 B 22건 (2026-12-24).
# 배정 가능 11건: 원문에 기준표 이름이 있고 등록 규칙과 하한율이 맞는다.
# 사람 확인 필요 11건: 기준 이름이 없거나 등록 규칙과 하한율이 어긋난다.
SET_B: tuple[dict[str, str], ...] = (
    {"bid_ntce_no": "R26BK01311488", "gold": "SERVC_QUAL_PRE_20250901_ATTACH_01"},
    {"bid_ntce_no": "R26BK01293386", "gold": "SERVC_QUAL_PRE_20250901_ATTACH_01"},
    {"bid_ntce_no": "R26BK01339539", "gold": "SERVC_QUAL_PRE_20250901_ATTACH_01"},
    {"bid_ntce_no": "R26BK01619052", "gold": "SERVC_QUAL_POST_20260526_ATTACH_19"},
    {"bid_ntce_no": "R26BK01659497", "gold": "SERVC_QUAL_POST_20260526_ATTACH_19"},
    {"bid_ntce_no": "R26BK01268757", "gold": "SERVC_LOCAL_SEOUL_20240812_ATTACH_01"},
    {"bid_ntce_no": "R26BK01816486", "gold": "SERVC_LOCAL_JNGJ_20260716_ATTACH_01"},
    {"bid_ntce_no": "R26BK01879162", "gold": "SERVC_LOCAL_CB_20231020_ATTACH_01"},
    {"bid_ntce_no": "R26BK01907765", "gold": "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"},
    {"bid_ntce_no": "R26BK01916466", "gold": "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"},
    {"bid_ntce_no": "R26BK01823373", "gold": "SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01"},
    {"bid_ntce_no": "R26BK01304229", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01396197", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01378792", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01395091", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01395099", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01296892", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01402792", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01396247", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01378902", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01719384", "gold": NO_STANDARD},
    {"bid_ntce_no": "R26BK01892432", "gold": NO_STANDARD},
)
SET_B_ANSWERABLE = sum(1 for entry in SET_B if entry["gold"] != NO_STANDARD)


def _rule_version() -> str:
    return key_shadow._rule_version()


def _session() -> Any:
    from src.app.core.db import SessionLocal

    return SessionLocal()


def _population_rows(session: Any, *, limit: int) -> list[dict[str, Any]]:
    """현행 규칙 버전에서 기준표가 정해진 판정 행을 읽습니다."""
    rows = list(
        session.execute(
            sql_text(KEYED_POPULATION_SQL),
            {"rule_version": _rule_version(), "limit": int(limit)},
        ).mappings()
    )
    return [dict(row) for row in rows]


def _latest_order(session: Any, bid_ntce_no: str) -> str | None:
    row = (
        session.execute(
            sql_text(
                "SELECT bid_ntce_ord FROM bid_announcements WHERE bid_ntce_no = :bid_ntce_no "
                "ORDER BY bid_ntce_ord DESC LIMIT 1"
            ),
            {"bid_ntce_no": bid_ntce_no},
        )
        .mappings()
        .first()
    )
    return None if row is None else str(row["bid_ntce_ord"])


def load_notices(session: Any, entries: Sequence[Mapping[str, Any]]) -> list[Any]:
    """공고번호(차수 생략 가능)로 공고 행을 읽어 채점용 객체로 바꿉니다."""
    notices: list[Any] = []
    for entry in entries:
        bid_no = str(entry["bid_ntce_no"])
        order = str(entry.get("bid_ntce_ord") or "") or _latest_order(session, bid_no)
        if not order:
            continue
        found = (
            session.execute(
                sql_text(
                    "SELECT bid_ntce_no, bid_ntce_ord, bid_ntce_dt, raw_data, dminstt_nm "
                    "FROM bid_announcements "
                    "WHERE bid_ntce_no = :bid_ntce_no AND bid_ntce_ord = :bid_ntce_ord "
                    "ORDER BY id DESC LIMIT 1"
                ),
                {"bid_ntce_no": bid_no, "bid_ntce_ord": order},
            )
            .mappings()
            .first()
        )
        if found is None:
            continue
        raw = found["raw_data"]
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = {}
        raw = dict(raw) if isinstance(raw, dict) else {}
        if found["dminstt_nm"] and not raw.get("dminsttNm"):
            raw["dminsttNm"] = found["dminstt_nm"]
        notices.append(
            SimpleNamespace(
                bid_ntce_no=str(found["bid_ntce_no"]),
                bid_ntce_ord=str(found["bid_ntce_ord"]),
                bid_ntce_dt=found["bid_ntce_dt"],
                raw_data=raw,
                gold_rule_key=entry.get("gold") or entry.get("rule_key"),
            )
        )
    return notices


def stratified_sample(
    rows: Sequence[Mapping[str, Any]],
    *,
    total: int = SET_A_TOTAL,
) -> list[dict[str, Any]]:
    """기준표와 기관이 고르게 섞이도록 층화 표본을 뽑습니다.

    층은 (rule_key, 기관명 첫 토큰)입니다. 층을 순서대로 돌며 한 건씩 뽑아
    한 기준표가 표본을 독점하지 않게 합니다. 난수를 쓰지 않아 같은 DB 에서는
    같은 표본이 나옵니다.
    """
    layers: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda item: (str(item["bid_ntce_no"]), str(item["bid_ntce_ord"]))):
        institution = str(row.get("institution") or "").split(" ")[0]
        layers.setdefault((str(row.get("rule_key") or ""), institution), []).append(dict(row))
    picked: list[dict[str, Any]] = []
    depth = 0
    keys = sorted(layers)
    while len(picked) < total:
        added = False
        for key in keys:
            bucket = layers[key]
            if depth < len(bucket) and len(picked) < total:
                picked.append(bucket[depth])
                added = True
        if not added:
            break
        depth += 1
    return picked


def lock_set_a(rows: Sequence[Mapping[str, Any]], *, path: Path) -> dict[str, Any]:
    """세트 A 분할을 고정합니다. 조정용 50건과 최종 100건을 먼저 나눕니다."""
    sample = stratified_sample(rows)
    payload = {
        "prompt_version": key_shadow.PROMPT_VERSION,
        "rule_version": _rule_version(),
        "locked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tuning": sample[:SET_A_TUNING],
        "final": sample[SET_A_TUNING : SET_A_TUNING + SET_A_FINAL],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def read_lock(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def evaluate_notice(
    notice: Any,
    *,
    voters: Sequence[Any],
    text_loader: Callable[[str, str], Sequence[Any]],
) -> dict[str, Any]:
    """공고 한 건을 투표·분류하고 정답과 비교합니다. 정답은 입력에 넣지 않습니다."""
    started = time.perf_counter()
    cost_before = sum(float(getattr(voter, "cost_usd", 0.0) or 0.0) for voter in voters)
    context: NoticeContext = notice_context_from_target(notice)
    segments = list(text_loader(context.bid_ntce_no, context.bid_ntce_ord))
    gold = getattr(notice, "gold_rule_key", None)
    result: dict[str, Any] = {
        "notice_key": context.notice_key,
        "title": context.title,
        "gold": gold,
        "text_found": bool(segments),
        "option_count": 0,
        "gold_in_options": None,
        "chosen": None,
        "classification": None,
        "reasons": [],
        "elapsed_seconds": 0.0,
        "cost_usd": 0.0,
    }
    if not segments:
        result["classification"] = NEEDS_HUMAN
        result["reasons"] = ["text_missing"]
        result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        return result
    options, option_reasons = build_options(context)
    request = ShadowRequest(notice=context, options=options, paragraphs=select_paragraphs(segments))
    result["option_count"] = len(options)
    result["option_reasons"] = list(option_reasons)
    keys = {option.rule_key for option in options}
    result["gold_in_options"] = gold in keys if gold is not None else None
    votes = key_shadow._ask_voters(request, voters)
    decision = classify_votes(
        request=request, votes=votes, segments=segments, extra_reasons=option_reasons
    )
    result["votes"] = [
        {
            "voter": vote.voter,
            "rule_key": vote.rule_key,
            "error": vote.error,
            "confidence": vote.confidence,
        }
        for vote in votes
    ]
    result["classification"] = decision.classification
    result["chosen"] = decision.rule_key if decision.assigned else None
    result["reasons"] = list(decision.reasons)
    result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
    result["cost_usd"] = round(
        sum(float(getattr(voter, "cost_usd", 0.0) or 0.0) for voter in voters) - cost_before, 6
    )
    return result


def summarize(items: Sequence[Mapping[str, Any]], *, label: str) -> dict[str, Any]:
    total = len(items)
    answerable = [item for item in items if item.get("gold") not in (None, NO_STANDARD)]
    unanswerable = [item for item in items if item.get("gold") == NO_STANDARD]

    def _rate(hits: int, base: int) -> float | None:
        return round(hits / base, 4) if base else None

    def _avg(values: Sequence[float]) -> float:
        return round(sum(values) / len(values), 4) if values else 0.0

    assigned = [item for item in items if item.get("classification") == ASSIGNED]
    wrong = [item for item in assigned if item.get("chosen") != item.get("gold")]
    reasons: dict[str, int] = {}
    for item in items:
        for reason in item.get("reasons") or ():
            reasons[str(reason)] = reasons.get(str(reason), 0) + 1
    return {
        "label": label,
        "entries": total,
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "text_found": sum(1 for item in items if item.get("text_found")),
        "assigned": len(assigned),
        "assign_rate": _rate(len(assigned), total),
        "needs_human": total - len(assigned),
        "needs_human_rate": _rate(total - len(assigned), total),
        "correct": sum(1 for item in items if item.get("chosen") == item.get("gold")),
        "accuracy": _rate(
            sum(1 for item in items if item.get("chosen") == item.get("gold")), total
        ),
        "answerable_assigned_accuracy": _rate(
            sum(1 for item in answerable if item.get("chosen") == item.get("gold")),
            len([item for item in answerable if item.get("classification") == ASSIGNED]),
        ),
        "unanswerable_held": sum(
            1 for item in unanswerable if item.get("classification") == NEEDS_HUMAN
        ),
        "false_assign": len(wrong),
        "false_assign_rate": _rate(len(wrong), total),
        "wrong_assignments": [
            {
                "notice_key": item.get("notice_key"),
                "gold": item.get("gold"),
                "chosen": item.get("chosen"),
            }
            for item in wrong
        ],
        "gold_in_options": sum(1 for item in items if item.get("gold_in_options")),
        "gold_in_options_rate": _rate(
            sum(1 for item in items if item.get("gold_in_options")), total
        ),
        "avg_seconds_per_notice": _avg(
            [float(item.get("elapsed_seconds") or 0.0) for item in items]
        ),
        "avg_cost_usd": _avg([float(item.get("cost_usd") or 0.0) for item in items]),
        "reasons": dict(sorted(reasons.items(), key=lambda pair: -pair[1])),
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="기준표 시험 모드 정확도 측정")
    parser.add_argument("--set", dest="which", choices=("a", "b", "both"), default="b")
    parser.add_argument("--dir", default=str(DEFAULT_DIR))
    parser.add_argument("--voters", default=None, help="쉼표로 구분한 투표자 이름")
    parser.add_argument("--limit", type=int, default=2400)
    parser.add_argument("--lock-set-a", action="store_true", help="세트 A 분할을 지금 고정한다")
    parser.add_argument(
        "--final",
        action="store_true",
        help="세트 A 최종 측정용 100건까지 돌린다(한 번만 쓸 몫)",
    )
    return parser.parse_args(argv)


def _measure(
    session: Any,
    entries: Sequence[Mapping[str, Any]],
    *,
    label: str,
    voters: Sequence[Any],
    text_loader: Callable[[str, str], Sequence[Any]],
) -> dict[str, Any]:
    notices = load_notices(session, entries)
    items = [evaluate_notice(notice, voters=voters, text_loader=text_loader) for notice in notices]
    report = summarize(items, label=label)
    report["items"] = items
    report["missing_notices"] = len(entries) - len(notices)
    return report


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    directory = Path(args.dir)
    lock_path = directory / LOCK_NAME
    session = _session()
    reports: list[dict[str, Any]] = []
    try:
        lock = read_lock(lock_path)
        if args.lock_set_a or (lock is None and args.which != "b"):
            lock = lock_set_a(_population_rows(session, limit=args.limit), path=lock_path)
            print(f"세트 A 분할 {SET_A_TOTAL}건을 {lock_path} 에 고정했습니다.")
        if lock is None:
            lock = {}
        prompt_changed = str(lock.get("prompt_version")) != key_shadow.PROMPT_VERSION

        from src.tasks.judge_key_shadow import load_stored_segments

        voters = build_voters(
            [name.strip() for name in args.voters.split(",")] if args.voters else None
        )
        if args.which in ("a", "both"):
            reports.append(
                _measure(
                    session,
                    lock.get("tuning") or (),
                    label="A-tuning",
                    voters=voters,
                    text_loader=load_stored_segments,
                )
            )
            if args.final:
                reports.append(
                    _measure(
                        session,
                        lock.get("final") or (),
                        label="A-final",
                        voters=voters,
                        text_loader=load_stored_segments,
                    )
                )
        if args.which in ("b", "both"):
            reports.append(
                _measure(
                    session,
                    SET_B,
                    label="B",
                    voters=voters,
                    text_loader=load_stored_segments,
                )
            )
    finally:
        session.close()

    measured_at = datetime.now(UTC).isoformat(timespec="seconds")
    payload = {
        "measured_at": measured_at,
        "prompt_version": key_shadow.PROMPT_VERSION,
        "rule_version": _rule_version(),
        "prompt_changed_after_lock": prompt_changed,
        "set_a_locked_at": lock.get("locked_at"),
        "set_b_source": "capsule 2026-12-24 (사람이 원문 조사)",
        "voters": [str(getattr(voter, "name", "unknown")) for voter in voters],
        "reports": reports,
    }
    directory.mkdir(parents=True, exist_ok=True)
    stamp = measured_at.replace(":", "").replace("-", "")
    out_path = directory / f"eval_{stamp}.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    labels = [report["label"] for report in reports]
    with (directory / LEDGER_NAME).open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "measured_at": measured_at,
                    "labels": labels,
                    "prompt_version": payload["prompt_version"],
                },
                ensure_ascii=False,
            )
            + "\n"
        )
    for report in reports:
        print(
            f"{report['label']}: {report['entries']}건 · 정확도 {report['accuracy']} · "
            f"배정 비율 {report['assign_rate']} · 오배정 {report['false_assign']}건 · "
            f"확인 필요 비율 {report['needs_human_rate']} · "
            f"정답이 선택지에 있음 {report['gold_in_options_rate']} · "
            f"건당 {report['avg_seconds_per_notice']}초 ${report['avg_cost_usd']}"
        )
        if report["wrong_assignments"]:
            print(f"  틀린 배정: {report['wrong_assignments']}")
        if report["reasons"]:
            print(f"  사유: {report['reasons']}")
    print(f"기록: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
