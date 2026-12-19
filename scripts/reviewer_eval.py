#!/usr/bin/env python3
"""역사적 리뷰 사례를 내보내고 ORCA_REVIEW_DONE_V2 보고를 채점합니다."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "data/eval/reviewer/cases"


def load_cases(cases_dir: Path) -> list[dict[str, Any]]:
    cases = []
    for path in sorted(cases_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"사례가 YAML 매핑이 아닙니다: {path}")
        required = {
            "id",
            "title",
            "base_commit",
            "head_commit",
            "review_checklist",
            "oracle_defects",
            "source_paths",
        }
        if required - data.keys():
            raise ValueError(f"필수 필드가 없습니다: {path}: {sorted(required - data.keys())}")
        if not isinstance(data["review_checklist"], list) or not data["review_checklist"]:
            raise ValueError(f"review_checklist 가 비었습니다: {path}")
        ids = [item.get("id") for item in data["review_checklist"]]
        if len(ids) != len(set(ids)):
            raise ValueError(f"체크리스트 id 가 중복됩니다: {path}")
        if not set(data["oracle_defects"]).issubset(ids):
            raise ValueError(f"정답 결함 id 가 체크리스트에 없습니다: {path}")
        data["_path"] = path
        cases.append(data)
    if len({case["id"] for case in cases}) != len(cases):
        raise ValueError("사례 id 가 중복됩니다")
    return cases


def verify_commits(cases: list[dict[str, Any]], repo_root: Path = ROOT) -> None:
    git_executable = shutil.which("git")
    if git_executable is None:
        raise ValueError("git 실행 파일을 찾을 수 없습니다")
    for case in cases:
        for field in ("base_commit", "head_commit"):
            commit = str(case[field])
            if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
                raise ValueError(f"{case['id']}: {field} 는 전체 커밋 해시여야 합니다")
            result = subprocess.run(
                [git_executable, "cat-file", "-e", f"{commit}^{{commit}}"],
                cwd=repo_root,
                capture_output=True,
                check=False,
            )  # nosec B603 - 실행 파일과 인수는 고정되며 해시 형식을 먼저 검증합니다
            if result.returncode:
                raise ValueError(f"{case['id']}: {field} 커밋이 저장소에 없습니다: {commit}")


def capsule_for(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "ORCA_TASK_CAPSULE_V2",
        "case_id": case["id"],
        "task_name": f"reviewer-eval-{case['id']}",
        "base_commit": case["base_commit"],
        "head_commit": case["head_commit"],
        "review_checklist": case["review_checklist"],
        "allowed_read_files": case["source_paths"],
        "instructions": "base_commit 에서 head_commit 까지의 변경만 검토하고, checklist id 를 ORCA_REVIEW_DONE_V2 보고에 그대로 사용하십시오.",
    }


def _report_defect_ids(report: dict[str, Any], checklist: list[dict[str, Any]]) -> set[str]:
    polarity = {item["id"]: str(item.get("defect_when", "yes")).lower() for item in checklist}
    by_id = {
        str(row.get("id")): row
        for row in report.get("checklist_results", [])
        if isinstance(row, dict)
    }
    findings: set[str] = set()
    for item_id, row in by_id.items():
        answer = str(row.get("answer", "")).strip().lower()
        if item_id in polarity and answer == polarity[item_id]:
            findings.add(item_id)
    for issue in report.get("blocking_issues", []):
        if isinstance(issue, dict) and str(issue.get("id", "")) in polarity:
            findings.add(str(issue["id"]))
    return findings


def score_reports(cases: list[dict[str, Any]], reports_dir: Path) -> dict[str, Any]:
    case_by_id = {case["id"]: case for case in cases}
    reports = sorted(reports_dir.glob("*.json"))
    if not reports:
        raise ValueError(f"리뷰 JSON 보고가 없습니다: {reports_dir}")
    scored = []
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or report.get("schema") != "ORCA_REVIEW_DONE_V2":
            raise ValueError(f"ORCA_REVIEW_DONE_V2 보고가 아닙니다: {path}")
        case_id = report.get("case_id")
        case = case_by_id.get(str(case_id))
        if case is None:
            raise ValueError(f"알 수 없는 case_id 입니다: {case_id!r} ({path})")
        gold = set(case["oracle_defects"])
        predicted = _report_defect_ids(report, case["review_checklist"])
        scored.append(
            {
                "case_id": case["id"],
                "report": path.name,
                "hits": sorted(gold & predicted),
                "misses": sorted(gold - predicted),
                "false_positives": sorted(predicted - gold),
                "gold_count": len(gold),
                "predicted_count": len(predicted),
            }
        )
    hits = sum(len(row["hits"]) for row in scored)
    misses = sum(len(row["misses"]) for row in scored)
    false_positives = sum(len(row["false_positives"]) for row in scored)
    return {
        "schema": "ORCA_REVIEWER_EVAL_SCORE_V1",
        "report_count": len(scored),
        "cases": scored,
        "metrics": {
            "recall": hits / (hits + misses) if hits + misses else 1.0,
            "precision": hits / (hits + false_positives) if hits + false_positives else 1.0,
            "hits": hits,
            "misses": misses,
            "false_positives": false_positives,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="리뷰어 평가 사례 관리 및 보고 채점")
    parser.add_argument("--cases-dir", type=Path, default=DEFAULT_CASES)
    parser.add_argument(
        "--repo",
        type=Path,
        default=ROOT,
        help="base/head 커밋 존재를 확인할 git 저장소 경로",
    )
    parser.add_argument(
        "--skip-commit-check",
        action="store_true",
        help="저장소 이력이 없는 추출본에서 커밋 존재 확인을 건너뜀",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="사례와 대조군을 나열")
    capsule_parser = sub.add_parser("capsule", help="리뷰용 Capsule JSON 출력")
    capsule_parser.add_argument("case_id")
    score_parser = sub.add_parser("score", help="리뷰 보고 디렉터리 채점")
    score_parser.add_argument("--reports", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        cases = load_cases(args.cases_dir)
        if not args.skip_commit_check:
            verify_commits(cases, args.repo)
        if args.command == "list":
            payload = [
                {
                    "id": case["id"],
                    "title": case["title"],
                    "kind": case.get("kind", "defect"),
                    "base_commit": case["base_commit"],
                    "head_commit": case["head_commit"],
                }
                for case in cases
            ]
            print(
                json.dumps(
                    {
                        "case_count": len(cases),
                        "control_count": sum(not case["oracle_defects"] for case in cases),
                        "cases": payload,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        elif args.command == "capsule":
            case = next((item for item in cases if item["id"] == args.case_id), None)
            if case is None:
                raise ValueError(f"사례를 찾을 수 없습니다: {args.case_id}")
            print(json.dumps(capsule_for(case), ensure_ascii=False, indent=2))
        else:
            print(json.dumps(score_reports(cases, args.reports), ensure_ascii=False, indent=2))
    except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
