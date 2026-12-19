#!/usr/bin/env python3
"""docs/analysis/index.yaml 병합 충돌을 경로 기준 합집합으로 해소합니다.

Git 이 남긴 충돌 표시(`<<<<<<<`, `|||||||`, `=======`, `>>>>>>>`)가 있는 원장을
양쪽 버전으로 나눠 `path` 로 합집합을 만들고 중복을 제거한 뒤 경로 순으로 다시
기록합니다. 같은 경로가 양쪽에 있으면 현재 쪽(ours) 항목을 남깁니다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from analysis_index import LEDGER_HEADER, SCHEMA  # noqa: E402

LEDGER_REL_PATH = Path("docs/analysis/index.yaml")


class MergeConflictError(ValueError):
    """원장 충돌을 해소할 수 없을 때 발생합니다."""


def split_conflict_sides(text: str) -> tuple[str, str, int]:
    """충돌 표시를 기준으로 ours 와 theirs 텍스트를 재구성합니다."""
    ours_lines: list[str] = []
    theirs_lines: list[str] = []
    state = "normal"
    conflicts = 0
    for raw_line in text.splitlines(keepends=True):
        stripped = raw_line.rstrip("\r\n")
        if stripped.startswith("<<<<<<<"):
            if state != "normal":
                raise MergeConflictError("중첩된 충돌 표시(<<<<<<<)를 만났습니다")
            state = "ours"
            conflicts += 1
            continue
        if stripped.startswith("|||||||"):
            if state != "ours":
                raise MergeConflictError("예상하지 못한 기준 표시(|||||||)를 만났습니다")
            state = "base"
            continue
        if stripped == "=======":
            if state not in {"ours", "base"}:
                raise MergeConflictError("예상하지 못한 구분 표시(=======)를 만났습니다")
            state = "theirs"
            continue
        if stripped.startswith(">>>>>>>"):
            if state != "theirs":
                raise MergeConflictError("예상하지 못한 충돌 종료 표시(>>>>>>>)를 만났습니다")
            state = "normal"
            continue
        if state == "normal":
            ours_lines.append(raw_line)
            theirs_lines.append(raw_line)
        elif state == "ours":
            ours_lines.append(raw_line)
        elif state == "theirs":
            theirs_lines.append(raw_line)
    if state != "normal":
        raise MergeConflictError("충돌 구간이 닫히지 않았습니다")
    return "".join(ours_lines), "".join(theirs_lines), conflicts


def parse_documents(text: str, side: str) -> list[dict[str, Any]]:
    """YAML 원장 텍스트에서 documents 목록을 읽어 검증합니다."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise MergeConflictError(f"{side} 쪽 YAML 분석 실패: {exc}") from exc
    if data is None:
        return []
    if not isinstance(data, dict):
        raise MergeConflictError(f"{side} 쪽 원장 최상위가 매핑이 아닙니다")
    documents = data.get("documents")
    if documents is None:
        return []
    if not isinstance(documents, list):
        raise MergeConflictError(f"{side} 쪽 documents 가 목록이 아닙니다")
    result: list[dict[str, Any]] = []
    for index, item in enumerate(documents):
        if not isinstance(item, dict):
            raise MergeConflictError(f"{side} 쪽 documents[{index}] 가 매핑이 아닙니다")
        path = str(item.get("path") or "").strip()
        if not path:
            raise MergeConflictError(f"{side} 쪽 documents[{index}] 에 path 가 없습니다")
        result.append(item)
    return result


def union_documents(
    ours: list[dict[str, Any]], theirs: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """경로 기준 합집합과 중복 제거 결과를 반환합니다."""
    merged: dict[str, dict[str, Any]] = {}
    duplicates_removed = 0
    same_path_conflicts: list[str] = []
    for doc in ours:
        path = str(doc["path"]).strip()
        if path in merged:
            duplicates_removed += 1
            continue
        merged[path] = doc
    for doc in theirs:
        path = str(doc["path"]).strip()
        if path in merged:
            duplicates_removed += 1
            existing = merged[path]
            if existing != doc:
                same_path_conflicts.append(path)
            continue
        merged[path] = doc
    ordered = [merged[path] for path in sorted(merged)]
    return ordered, duplicates_removed, same_path_conflicts


def render_ledger(documents: list[dict[str, Any]]) -> str:
    """analysis_index.write_ledger 와 같은 형식으로 원장 텍스트를 만듭니다."""
    body = yaml.safe_dump(
        {"schema": SCHEMA, "documents": documents},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=200,
    )
    return LEDGER_HEADER + body


def resolve_ledger(root: Path, ledger_path: Path, *, dry_run: bool) -> dict[str, Any]:
    if not ledger_path.exists():
        raise MergeConflictError(f"원장 파일이 없습니다: {ledger_path}")
    text = ledger_path.read_text(encoding="utf-8")
    ours_text, theirs_text, conflicts_resolved = split_conflict_sides(text)
    ours_docs = parse_documents(ours_text, "ours")
    theirs_docs = parse_documents(theirs_text, "theirs") if conflicts_resolved else []
    merged, duplicates_removed, same_path_conflicts = union_documents(ours_docs, theirs_docs)
    if not dry_run:
        ledger_path.write_text(render_ledger(merged), encoding="utf-8")
    return {
        "ok": True,
        "ledger": str(ledger_path),
        "root": str(root),
        "conflicts_resolved": conflicts_resolved,
        "merged_paths": [str(doc["path"]).strip() for doc in merged],
        "duplicates_removed": duplicates_removed,
        "same_path_conflicts": same_path_conflicts,
        "written": not dry_run,
    }


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="docs/analysis/index.yaml 병합 충돌을 경로 합집합으로 해소합니다"
    )
    parser.add_argument("--root", default=None, help="저장소 루트 (기본: 스크립트 상위 디렉터리)")
    parser.add_argument(
        "--ledger",
        default=str(LEDGER_REL_PATH),
        help=f"루트 기준 원장 경로 (기본: {LEDGER_REL_PATH})",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="결과만 계산하고 파일을 쓰지 않습니다"
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)
    root = Path(args.root).resolve() if args.root else _SCRIPTS_DIR.parent
    ledger_path = Path(args.ledger)
    if not ledger_path.is_absolute():
        ledger_path = root / ledger_path
    try:
        payload = resolve_ledger(root, ledger_path, dry_run=bool(args.dry_run))
    except (MergeConflictError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"원장 병합 실패: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(
            f"원장 병합 완료: 문서 {len(payload['merged_paths'])}건, "
            f"충돌 {payload['conflicts_resolved']}건, 중복 제거 {payload['duplicates_removed']}건"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
