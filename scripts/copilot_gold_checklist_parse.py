#!/usr/bin/env python3
"""독소조항 정답 세트 검수지(txt)를 병합 결정 CSV 로 바꿉니다.

사람이 텍스트 편집기로 채운 검수지(`[001] 공고키 / 조항 이름 / 이유` 항목의
`판정:`·`정답값:`·`메모:` 세 줄)를 읽어, `scripts/copilot_gold_merge.py` 의
`read_decisions`·`_human_result`·`_sample_review` 가 읽는 결정 CSV 를 씁니다.
열 이름·조항 키·이유 값은 병합 스크립트의 상수를 그대로 따릅니다.

검수지 항목 형식(생성기 `.cache/n6/mk_review_ind.py` 와 같음):
    [001] R26BK01758692_000 / 용역·계약기간 / 불일치
      공고명: ...
      [A] 있음, 값: 365 일
      [B] 없음
      원문(...):
           ...
      판정: A
      정답값:
      메모: 확인함
    ------------------------------------------------------------

판정 값은 A, B, 없음, 직접 또는 빈칸입니다. 앞뒤 공백·전각 공백과 소문자
a/b 는 정규화합니다. 다음은 오류로 처리하며 0 이 아닌 종료 코드를 냅니다.
    - 판정 값이 A, B, 없음, 직접, 빈칸 밖인 경우
    - 직접인데 정답값이 빈 경우
    - 같은 (공고, 조항) 이 두 번 나오는 경우
    - 머리 줄 수와 판정 줄 수가 다른 경우(사람이 줄을 지운 경우)
오류가 있으면 결정 CSV 는 쓰지 않고 보고서에 오류 목록만 남깁니다.

사용법:
    uv run python scripts/copilot_gold_checklist_parse.py \
        --checklist .cache/n6/checklist_sample.txt \
        --out data/gold/copilot_risk_industry_20261203/gold_review_decisions.csv \
        --report .cache/n6/parse_report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.copilot_gold_merge import (  # noqa: E402
    CHOICE_A,
    CHOICE_B,
    CHOICE_DIRECT,
    CHOICES,
    REASON_SAMPLE,
)

# 검수지에 적히는 조항 표시명과 labels.csv 조항 키의 대응. 표시명은 생성기
# `.cache/n6/mk_review_ind.py` 의 CL 목록과 같습니다.
CLAUSE_KEYS = {
    "용역·계약기간": "period",
    "지체상금률": "delay_penalty",
    "하자담보책임기간": "defect_liability",
    "일방적 과업 변경": "unilateral_change",
    "실적 제한 금액": "performance_limit",
    "인력 교체 요구": "staff_replacement",
    "발주기관 즉시·일방 해지": "unilateral_termination",
    "귀책 대금 삭감·결원 공제": "payment_deduction",
    "포괄 책임 전가": "liability_shift",
    "계약보증금 초과 추가 변상": "extra_compensation",
}
REASON_MISMATCH = "불일치"
REASON_VALUE_MISMATCH = "값 불일치"
REASONS = (REASON_MISMATCH, REASON_VALUE_MISMATCH, REASON_SAMPLE)
DECISION_COLUMNS = ("공고", "조항", "이유", "결정", "정답값", "메모")
BLANK = "빈칸"
ALLOWED_DECISIONS = (*CHOICES, "")
COUNTED_DECISIONS = (*CHOICES, BLANK)

HEAD_PATTERN = re.compile(r"^\[(\d{3,})\]\s+(\S+)\s*/\s*(.+?)\s*/\s*(.+?)\s*$")
# 판정·정답값·메모 세 줄은 정확히 두 칸 들여쓰기입니다. 원문 줄은 네 칸으로
# 들어가므로 원문 안의 "판정:" 글자를 고정 줄로 잘못 읽지 않습니다.
FIELD_PATTERN = re.compile(r"^ {2}(판정|정답값|메모)\s*:(.*)$")
SEPARATOR_PATTERN = re.compile(r"^-{10,}\s*$")
NOTICE_KEY_PATTERN = re.compile(r"^\S+_\d+$")
FIELD_NAMES = ("판정", "정답값", "메모")
FULLWIDTH_TABLE = str.maketrans({chr(0xFF01 + i): chr(0x21 + i) for i in range(94)})


@dataclass
class ChecklistItem:
    """검수지 항목 하나를 결정 CSV 한 행으로 옮길 값."""

    line_no: int
    notice: str
    clause: str
    reason: str
    decision: str
    answer: str
    memo: str
    decision_line: int
    answer_line: int


def _clean(value: str) -> str:
    """전각 문자·전각 공백을 반각으로 바꾸고 앞뒤 공백을 걷어냅니다."""
    return value.translate(FULLWIDTH_TABLE).replace("\u3000", " ").strip()


def normalize_decision(value: str) -> str:
    """판정 값을 정규화합니다. A/B 소문자와 전각 표기는 대문자로 맞춥니다."""
    text = _clean(value)
    upper = text.upper()
    if upper in (CHOICE_A, CHOICE_B):
        return upper
    return text


def _field_name(line: str) -> str | None:
    match = FIELD_PATTERN.match(line)
    return match.group(1) if match is not None else None


def _field_value(line: str) -> str:
    match = FIELD_PATTERN.match(line)
    return match.group(2) if match is not None else ""


def _locate_fields(body: Sequence[tuple[int, str]]) -> tuple[int, int, int] | None:
    """본문에서 판정·정답값·메모 줄의 위치를 찾습니다.

    고정 세 줄이 연달아 있는 정상 형식을 먼저 찾고, 값이 다음 줄로 내려간
    경우를 위해 마지막 메모·정답값·판정 줄 순서로도 찾습니다.
    """
    names = [_field_name(line) for _, line in body]
    for start in range(len(body) - 2):
        if names[start] == "판정" and names[start + 1] == "정답값" and names[start + 2] == "메모":
            return start, start + 1, start + 2
    memo = next((i for i in range(len(body) - 1, -1, -1) if names[i] == "메모"), None)
    if memo is None:
        return None
    answer = next((i for i in range(memo - 1, -1, -1) if names[i] == "정답값"), None)
    if answer is None:
        return None
    decision = next((i for i in range(answer - 1, -1, -1) if names[i] == "판정"), None)
    if decision is None:
        return None
    return decision, answer, memo


def _joined(body: Sequence[tuple[int, str]], start: int, stop: int, first_value: str) -> str:
    parts = [_clean(first_value)]
    parts.extend(_clean(line) for _, line in body[start + 1 : stop])
    return "\n".join(part for part in parts if part)


def _build_item(
    line_no: int,
    head: re.Match[str],
    body: Sequence[tuple[int, str]],
    errors: list[dict[str, Any]],
) -> ChecklistItem | None:
    notice = head.group(2).strip()
    clause_name = re.sub(r"\s+", " ", _clean(head.group(3)))
    reason = re.sub(r"\s+", " ", _clean(head.group(4)))

    if NOTICE_KEY_PATTERN.fullmatch(notice) is None:
        errors.append({"line": line_no, "message": f"공고 키 형식이 아닙니다: {notice}"})
        return None
    clause = CLAUSE_KEYS.get(clause_name)
    if clause is None:
        errors.append({"line": line_no, "message": f"알 수 없는 조항 이름입니다: {clause_name}"})
        return None
    if reason not in REASONS:
        errors.append({"line": line_no, "message": f"알 수 없는 이유입니다: {reason}"})
        return None

    located = _locate_fields(body)
    if located is None:
        errors.append(
            {
                "line": line_no,
                "message": "판정·정답값·메모 세 줄을 찾지 못했습니다(줄이 지워졌는지 확인)",
            }
        )
        return None
    decision_index, answer_index, memo_index = located
    decision_line, decision_text = body[decision_index]
    answer_line, answer_text = body[answer_index]
    memo_text = body[memo_index][1]

    decision = normalize_decision(
        _joined(body, decision_index, answer_index, _field_value(decision_text))
    )
    answer = _joined(body, answer_index, memo_index, _field_value(answer_text))
    memo = _joined(body, memo_index, len(body), _field_value(memo_text))

    if decision not in ALLOWED_DECISIONS:
        errors.append({"line": decision_line, "message": f"알 수 없는 판정 값입니다: {decision}"})
        return None
    if decision == CHOICE_DIRECT and not answer:
        errors.append({"line": answer_line, "message": "직접 판정에는 정답값이 필요합니다"})
        return None

    return ChecklistItem(
        line_no=line_no,
        notice=notice,
        clause=clause,
        reason=reason,
        decision=decision,
        answer=answer,
        memo=memo,
        decision_line=decision_line,
        answer_line=answer_line,
    )


def parse_checklist(text: str) -> tuple[list[ChecklistItem], list[dict[str, Any]]]:
    """검수지 본문을 항목 목록과 오류 목록으로 나눕니다."""
    items: list[ChecklistItem] = []
    errors: list[dict[str, Any]] = []
    heads = 0
    decision_fields = 0
    current: tuple[int, re.Match[str], list[tuple[int, str]]] | None = None

    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n")
        head = HEAD_PATTERN.match(line)
        if head is not None:
            if current is not None:
                item = _build_item(current[0], current[1], current[2], errors)
                if item is not None:
                    items.append(item)
            heads += 1
            current = (line_no, head, [])
            continue
        if SEPARATOR_PATTERN.match(line):
            if current is not None:
                item = _build_item(current[0], current[1], current[2], errors)
                if item is not None:
                    items.append(item)
                current = None
            continue
        if current is None:
            if FIELD_PATTERN.match(line):
                decision_fields += 1
                errors.append({"line": line_no, "message": "항목 머리 줄 없이 판정 줄이 있습니다"})
            continue
        if _field_name(line) == "판정":
            decision_fields += 1
        current[2].append((line_no, line))

    if current is not None:
        item = _build_item(current[0], current[1], current[2], errors)
        if item is not None:
            items.append(item)

    if heads == 0:
        errors.append({"line": 1, "message": "검수 항목 머리 줄을 찾지 못했습니다"})
    elif heads != decision_fields:
        errors.append(
            {
                "line": 1,
                "message": f"머리 줄 {heads}건과 판정 줄 {decision_fields}건 수가 다릅니다",
            }
        )

    seen: set[tuple[str, str]] = set()
    for item in items:
        pair = (item.notice, item.clause)
        if pair in seen:
            errors.append(
                {
                    "line": item.line_no,
                    "message": f"중복 항목입니다: {item.notice}|{item.clause}",
                }
            )
        seen.add(pair)

    return items, errors


def summarize(items: Sequence[ChecklistItem]) -> dict[str, Any]:
    """항목 수와 이유별·판정별 건수를 셉니다."""
    by_reason = dict.fromkeys(REASONS, 0)
    by_decision = dict.fromkeys(COUNTED_DECISIONS, 0)
    filled = 0
    for item in items:
        by_reason[item.reason] += 1
        by_decision[item.decision or BLANK] += 1
        if item.decision:
            filled += 1
    return {
        "items": len(items),
        "filled": filled,
        "blank": len(items) - filled,
        "by_reason": by_reason,
        "by_decision": by_decision,
    }


def write_decisions(path: str | Path, items: Sequence[ChecklistItem]) -> None:
    """결정 CSV 를 병합 스크립트가 읽는 열 순서로 씁니다."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(DECISION_COLUMNS))
        writer.writeheader()
        for item in items:
            writer.writerow(
                {
                    "공고": item.notice,
                    "조항": item.clause,
                    "이유": item.reason,
                    "결정": item.decision,
                    "정답값": item.answer,
                    "메모": item.memo,
                }
            )


def write_report(path: str | Path, report: Mapping[str, Any]) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _count_line(label: str, counts: Mapping[str, int]) -> str:
    return f"{label}: " + ", ".join(f"{name} {count}건" for name, count in counts.items())


def format_summary(summary: Mapping[str, Any]) -> str:
    return "\n".join(
        [
            (
                f"검수지 파싱 완료: 항목 {summary['items']}건, "
                f"판정 채움 {summary['filled']}건, 빈칸 {summary['blank']}건"
            ),
            _count_line("이유별", summary["by_reason"]),
            _count_line("판정별", summary["by_decision"]),
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="독소조항 정답 세트 검수지(txt)를 병합 결정 CSV 로 바꿉니다."
    )
    parser.add_argument("--checklist", required=True, help="사람이 채운 검수지 txt 경로")
    parser.add_argument("--out", required=True, help="결정 CSV 출력 경로")
    parser.add_argument("--report", default="", help="JSON 요약 보고서 경로(선택)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    checklist_path = Path(args.checklist)
    out_path = Path(args.out)

    try:
        text = checklist_path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        print(f"검수지를 읽지 못했습니다: {exc}", file=sys.stderr)
        return 2

    items, errors = parse_checklist(text)
    summary = summarize(items)
    report: dict[str, Any] = {
        "checklist": str(checklist_path),
        "out": str(out_path),
        "report": args.report,
        "status": "error" if errors else "ok",
        "written": not errors,
        "errors": errors,
        **summary,
    }

    if errors:
        for error in errors:
            print(f"오류: {error['line']}행 {error['message']}", file=sys.stderr)
        if args.report:
            write_report(args.report, report)
            print(f"보고서: {args.report}", file=sys.stderr)
        print("결정 CSV 를 쓰지 않았습니다.", file=sys.stderr)
        return 1

    write_decisions(out_path, items)
    if args.report:
        write_report(args.report, report)

    print(format_summary(summary))
    print(f"출력: {out_path}")
    if args.report:
        print(f"보고서: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
