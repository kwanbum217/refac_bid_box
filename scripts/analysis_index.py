#!/usr/bin/env python3
"""docs/analysis 문서 상태 원장 빌드·검사·렌더 스크립트.

문서 건수와 상태 집계는 이 스크립트가 세고, README 의 표와 건수는 손으로 적지 않습니다.

사용:
  uv run python scripts/analysis_index.py build    # 원장에 새 문서 추가, 삭제 문서 제거
  uv run python scripts/analysis_index.py check    # 원장과 실제 문서 집합 대조
  uv run python scripts/analysis_index.py render   # README 의 표·건수 블록 재생성

원장: docs/analysis/index.yaml
  path, date, topic, status(active·closed·superseded·rejected), superseded_by, note
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ANALYSIS_DIR = Path("docs/analysis")
LEDGER_PATH = ANALYSIS_DIR / "index.yaml"
README_PATH = ANALYSIS_DIR / "README.md"

SCHEMA = "analysis-index-v1"
STATUSES = ("active", "closed", "superseded", "rejected")

COUNTS_BEGIN = "<!-- ANALYSIS_INDEX_COUNTS_BEGIN -->"
COUNTS_END = "<!-- ANALYSIS_INDEX_COUNTS_END -->"
TABLE_BEGIN = "<!-- ANALYSIS_INDEX_TABLE_BEGIN -->"
TABLE_END = "<!-- ANALYSIS_INDEX_TABLE_END -->"

LEDGER_HEADER = (
    "# docs/analysis 문서 상태 원장 (기계 색인)\n"
    "# build 는 새 문서를 status: active 로 추가하고, 삭제된 문서를 제거하며, 기존 상태를 보존합니다.\n"
    "# status 값: active, closed, superseded, rejected\n"
)

FILENAME_DATE_RE = re.compile(r"(20\d{2})(\d{2})(\d{2})")
HEADER_DATE_RE = re.compile(r"작성일\**\s*:\s*(\d{4}-\d{2}-\d{2})")

# 파일명 키워드로 주제 라벨을 정합니다. 상태 판정과 달리 주제는 분류 편의값입니다.
TOPIC_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("기각·대안", ("reject", "rollback", "verdict", "revert", "drop")),
    (
        "성능·측정",
        (
            "benchmark",
            "latency",
            "measure",
            "perf",
            "throughput",
            "coldsql",
            "profil",
            "p95",
            "memory",
            "timing",
        ),
    ),
    (
        "KB·RAG",
        (
            "kb",
            "rag",
            "chroma",
            "vector",
            "embedding",
            "embed",
            "meili",
            "retriev",
            "ngram",
            "search",
            "llm",
            "ollama",
            "gemma",
        ),
    ),
    (
        "프론트엔드",
        ("ssr", "htmx", "frontend", "react", "ui", "template", "page", "dashboard", "e2e"),
    ),
    (
        "모델·예측",
        (
            "servc",
            "model",
            "predict",
            "feature",
            "train",
            "calibrat",
            "drift",
            "lgbm",
            "catboost",
            "quantile",
            "band",
            "rules",
            "score",
            "award",
            "price",
            "amount",
        ),
    ),
    (
        "인프라·데이터",
        (
            "docker",
            "redis",
            "arq",
            "queue",
            "worker",
            "mysql",
            "migration",
            "backup",
            "restore",
            "collect",
            "scheduler",
            "deploy",
            "db",
        ),
    ),
    (
        "품질·CI",
        (
            "audit",
            "gate",
            "ci",
            "test",
            "check",
            "orca",
            "agent",
            "handoff",
            "doc",
            "session",
            "task",
            "review",
            "policy",
            "rule",
        ),
    ),
)

DEFAULT_TOPIC = "기타"


def _root(value: str | None) -> Path:
    return Path(value).resolve() if value else Path(__file__).resolve().parent.parent


def _docs_dir(root: Path) -> Path:
    return root / ANALYSIS_DIR


def scan_document_paths(root: Path) -> list[str]:
    """docs/analysis 바로 아래의 마크다운 문서를 상대 경로로 정렬해 돌려줍니다."""
    docs_dir = _docs_dir(root)
    if not docs_dir.exists():
        return []
    return sorted(
        path.relative_to(root).as_posix() for path in docs_dir.glob("*.md") if path.is_file()
    )


def extract_date(path: Path) -> str:
    match = FILENAME_DATE_RE.search(path.stem)
    if match:
        year, month, day = match.groups()
        candidate = f"{year}-{month}-{day}"
        if 1 <= int(month) <= 12 and 1 <= int(day) <= 31:
            return candidate
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:800]
    except OSError:
        return ""
    match = HEADER_DATE_RE.search(head)
    return match.group(1) if match else ""


def classify_topic(path: Path) -> str:
    name = path.stem.lower()
    tokens = set(re.split(r"[^a-z0-9]+", name))
    for topic, keywords in TOPIC_RULES:
        for keyword in keywords:
            if keyword in tokens or (len(keyword) >= 4 and keyword in name):
                return topic
    return DEFAULT_TOPIC


def load_ledger(root: Path) -> dict[str, Any]:
    ledger_path = root / LEDGER_PATH
    if not ledger_path.exists():
        return {"schema": SCHEMA, "documents": []}
    data = yaml.safe_load(ledger_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("documents"), list):
        raise ValueError(f"{LEDGER_PATH.as_posix()}: documents 목록이 없는 원장입니다")
    return data


def write_ledger(root: Path, documents: list[dict[str, Any]]) -> None:
    ledger_path = root / LEDGER_PATH
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(
        {"schema": SCHEMA, "documents": documents},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=200,
    )
    ledger_path.write_text(LEDGER_HEADER + body, encoding="utf-8")


def build(root: Path) -> int:
    paths = scan_document_paths(root)
    if not paths:
        print("build 실패: docs/analysis 에 마크다운 문서가 없습니다", file=sys.stderr)
        return 1
    try:
        existing = {
            str(item.get("path")): item
            for item in load_ledger(root)["documents"]
            if isinstance(item, dict) and item.get("path")
        }
    except (ValueError, yaml.YAMLError) as exc:
        print(f"build 실패: {exc}", file=sys.stderr)
        return 1

    documents: list[dict[str, Any]] = []
    added = 0
    for relative in paths:
        old = existing.get(relative)
        if old:
            documents.append(
                {
                    "path": relative,
                    "date": extract_date(root / relative),
                    "topic": classify_topic(root / relative),
                    "status": str(old.get("status") or "active"),
                    "superseded_by": str(old.get("superseded_by") or ""),
                    "note": str(old.get("note") or ""),
                }
            )
        else:
            added += 1
            documents.append(
                {
                    "path": relative,
                    "date": extract_date(root / relative),
                    "topic": classify_topic(root / relative),
                    "status": "active",
                    "superseded_by": "",
                    "note": "",
                }
            )

    removed = len(existing.keys() - set(paths))
    write_ledger(root, documents)
    print(f"build 완료: 문서 {len(documents)}건 (추가 {added}, 제거 {removed})")
    return 0


def _is_date(value: str) -> bool:
    return value == "" or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is not None


def collect_problems(root: Path) -> list[str]:
    problems: list[str] = []
    try:
        documents = load_ledger(root)["documents"]
    except (ValueError, yaml.YAMLError) as exc:
        return [str(exc)]

    actual = set(scan_document_paths(root))
    seen: set[str] = set()
    ledger_paths: set[str] = set()

    for index, item in enumerate(documents):
        if not isinstance(item, dict):
            problems.append(f"documents[{index}]: 객체가 아닙니다")
            continue
        path = str(item.get("path") or "")
        if not path:
            problems.append(f"documents[{index}]: path 가 비어 있습니다")
            continue
        if path in seen:
            problems.append(f"{path}: 원장에 중복 등재되었습니다")
        seen.add(path)
        ledger_paths.add(path)
        if not path.startswith(ANALYSIS_DIR.as_posix() + "/") or not path.endswith(".md"):
            problems.append(f"{path}: docs/analysis/*.md 형식이 아닙니다")

        status = str(item.get("status") or "")
        if status not in STATUSES:
            problems.append(f"{path}: 잘못된 status '{status}'")

        if not _is_date(str(item.get("date") or "")):
            problems.append(f"{path}: date 형식이 YYYY-MM-DD 가 아닙니다")

        superseded_by = str(item.get("superseded_by") or "")
        if superseded_by:
            if superseded_by == path:
                problems.append(f"{path}: superseded_by 가 자기 자신입니다")
            elif superseded_by not in actual:
                problems.append(f"{path}: superseded_by 대상이 없습니다 ({superseded_by})")
            if status != "superseded":
                problems.append(f"{path}: status '{status}' 인데 superseded_by 가 있습니다")
        elif status == "superseded":
            problems.append(f"{path}: superseded 인데 superseded_by 가 비어 있습니다")

    for path in sorted(actual - ledger_paths):
        problems.append(f"{path}: 원장에 없는 문서입니다 (build 로 추가하십시오)")
    for path in sorted(ledger_paths - actual):
        problems.append(f"{path}: 원장에는 있으나 파일이 없습니다 (build 로 제거하십시오)")

    return problems


def check(root: Path) -> int:
    problems = collect_problems(root)
    if problems:
        print(f"check 실패: 문제 {len(problems)}건", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    documents = load_ledger(root)["documents"]
    counts = dict.fromkeys(STATUSES, 0)
    for item in documents:
        counts[str(item.get("status"))] = counts.get(str(item.get("status")), 0) + 1
    summary = ", ".join(f"{status} {counts[status]}" for status in STATUSES)
    print(f"check 통과: 문서 {len(documents)}건 ({summary})")
    return 0


def _replace_block(text: str, begin: str, end: str, body: str) -> str:
    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.DOTALL)
    if not pattern.search(text):
        raise ValueError(f"README 에 {begin} ... {end} 표식이 없습니다")
    replacement = f"{begin}\n{body.rstrip()}\n{end}"
    return pattern.sub(lambda _match: replacement, text, count=1)


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip() or "-"


def render(root: Path) -> int:
    problems = collect_problems(root)
    if problems:
        print(f"render 중단: 원장 문제 {len(problems)}건", file=sys.stderr)
        for problem in problems[:20]:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    documents = sorted(load_ledger(root)["documents"], key=lambda item: str(item["path"]))
    counts = dict.fromkeys(STATUSES, 0)
    for item in documents:
        counts[str(item.get("status"))] = counts.get(str(item.get("status")), 0) + 1
    summary = " / ".join(f"{status} {counts[status]}" for status in STATUSES)

    counts_body = (
        f"> **대상**: `docs/analysis/` 마크다운 {len(documents)}건 (이 문서 포함, 기계 집계)\n"
        f"> **상태 집계**: {summary}\n"
        "> **갱신**: `uv run python scripts/analysis_index.py build` 로 원장을 갱신한 뒤 "
        "`render` 로 이 블록과 아래 표를 다시 생성합니다."
    )

    rows = [
        "| 문서 | 상태 | 주제 | 일자 | 대체 대상 | 근거 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in documents:
        path = str(item["path"])
        name = path.rsplit("/", 1)[-1]
        superseded_by = str(item.get("superseded_by") or "")
        target = f"[`{superseded_by.rsplit('/', 1)[-1]}`]({superseded_by.rsplit('/', 1)[-1]})"
        rows.append(
            "| [`{name}`]({href}) | {status} | {topic} | {date} | {target} | {note} |".format(
                name=name,
                href=name,
                status=_cell(str(item["status"])),
                topic=_cell(str(item.get("topic") or "")),
                date=_cell(str(item.get("date") or "")),
                target=target if superseded_by else "-",
                note=_cell(str(item.get("note") or "")),
            )
        )

    readme_path = root / README_PATH
    text = readme_path.read_text(encoding="utf-8")
    try:
        text = _replace_block(text, COUNTS_BEGIN, COUNTS_END, counts_body)
        text = _replace_block(text, TABLE_BEGIN, TABLE_END, "\n".join(rows))
    except ValueError as exc:
        print(f"render 실패: {exc}", file=sys.stderr)
        return 1
    readme_path.write_text(text, encoding="utf-8")
    print(f"render 완료: 문서 {len(documents)}건")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="docs/analysis 문서 상태 원장 관리")
    parser.add_argument("command", choices=("build", "check", "render"))
    parser.add_argument("--root", default=None, help="저장소 루트 (기본: 스크립트 상위 디렉터리)")
    args = parser.parse_args(argv)
    root = _root(args.root)
    if args.command == "build":
        return build(root)
    if args.command == "check":
        return check(root)
    return render(root)


if __name__ == "__main__":
    sys.exit(main())
