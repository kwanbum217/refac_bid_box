#!/usr/bin/env python3
"""옛 공고 첨부 추출 텍스트 캐시들을 공유 저장소 하나로 옮긴다.

``.cache/reclass_batch/texts``, ``.cache/k2/texts``, ``.cache/manual_eval/texts``
처럼 나뉘어 있던 평면 캐시를 ``scripts/text_store.py`` 의 공유 저장소 배치
(``notices/``, ``hashes/<해시 앞 2자>/``)로 복사한다.

원칙:

- 원천 캐시는 읽기만 한다. 쓰기·삭제 경로가 없다.
- 대상에 같은 공고·해시 파일이 이미 있으면 덮어쓰지 않는다.
- 원천을 ``--source`` 순서대로 읽고, 같은 공고·해시가 여러 원천에 있으면 앞
  원천의 내용을 쓴다. 뒤 원천의 내용이 다르면 불일치로 기록한다.
- 공고·해시 파일마다 ``source`` 키를 남긴다. ``units`` 내용은 그대로 둔다.

사용법::

    uv run python scripts/migrate_text_caches.py \\
        --dest /path/to/repo/data/text_store --dry-run
    uv run python scripts/migrate_text_caches.py \\
        --dest /path/to/repo/data/text_store

기본 원천 우선순위는 운영 판정이 실제로 읽는 순서(``reclass_batch`` > ``k2`` >
``manual_eval``)와 같다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.text_store import (  # noqa: E402
    TextStore,
    cache_unit_pairs,
    find_hash_file,
    find_notice_file,
    read_payload,
    resolve_text_store_root,
)

DEFAULT_SOURCES = (
    ".cache/reclass_batch/texts",
    ".cache/k2/texts",
    ".cache/manual_eval/texts",
)
NOTICE_SUFFIX = ".json.gz"
HASH_PREFIX = "sha256_"
REPORT_DIRNAME = "_migration"
PROGRESS_EVERY = 20000
REASON_UNREADABLE = "unreadable"
REASON_BAD_UNITS = "bad_units"


@dataclass
class _Stats:
    """원천 하나의 처리 결과."""

    label: str
    root: str
    notices: int = 0
    hashes: int = 0
    unreadable: int = 0


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _source_label(root: Path) -> str:
    """원천 캐시 이름. ``.cache/reclass_batch/texts`` 는 ``reclass_batch``."""
    return root.parent.name if root.name == "texts" else root.name


def _units_digest(units: Any) -> str:
    data = json.dumps(units, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _notice_key(name: str) -> tuple[str, str] | None:
    stem = name[: -len(NOTICE_SUFFIX)]
    bid_no, separator, order = stem.rpartition("_")
    if not separator or not bid_no or not order:
        return None
    return bid_no, order


def _hash_key(name: str) -> str | None:
    if not name.startswith(HASH_PREFIX):
        return None
    value = name[len(HASH_PREFIX) : -len(NOTICE_SUFFIX)]
    return value or None


def _hash_units(raw: Any) -> list[list[Any]] | None:
    """해시 캐시 unit 을 저장 형식으로 정리한다. 읽는 쪽과 같은 규칙을 쓴다."""
    if not isinstance(raw, list):
        return None
    out: list[list[Any]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 5:
            continue
        unit_type, index, content, table_index, cell_index = item
        out.append(
            [
                str(unit_type),
                int(index),
                str(content),
                int(table_index) if table_index is not None else None,
                int(cell_index) if cell_index is not None else None,
            ],
        )
    return out


def _hash_pairs(raw: list[list[Any]]) -> list[tuple[str, int, str, int | None, int | None]]:
    """정리한 unit 을 저장 메서드 인자 형태로 바꾼다."""
    return [(str(item[0]), int(item[1]), str(item[2]), item[3], item[4]) for item in raw]


def _write_report(directory: Path, name: str, items: list[dict[str, Any]]) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(path)


def migrate(
    dest: str | Path,
    sources: Sequence[str | Path] | None = None,
    *,
    dry_run: bool = False,
    limit: int = 0,
    report_dir: str | Path | None = None,
) -> dict[str, Any]:
    """옛 캐시들을 공유 저장소로 옮기고 요약을 돌려준다.

    ``limit`` 은 원천 하나에서 읽을 파일 수 상한이다(0 이면 전체). ``dry_run``
    이면 저장소에 쓰지 않고 셀 것만 세며, 진단 목록 파일은 그래도 남긴다.
    """
    dest_root = resolve_text_store_root(dest)
    specs: list[tuple[str, Path]] = []
    for item in sources if sources is not None else DEFAULT_SOURCES:
        root = resolve_text_store_root(item)
        specs.append((_source_label(root), root))
    reports = Path(report_dir) if report_dir is not None else dest_root / REPORT_DIRNAME
    started = time.monotonic()
    metrics: list[_Stats] = []
    seen_notices: dict[tuple[str, str], tuple[str, str, str]] = {}
    seen_hashes: dict[str, tuple[str, str, str]] = {}
    notice_differs: list[dict[str, Any]] = []
    hash_differs: list[dict[str, Any]] = []
    broken: list[dict[str, Any]] = []
    migrated = {"notices": 0, "hashes": 0}
    present = {"notices": 0, "hashes": 0}

    for label, root in specs:
        stats = _Stats(label=label, root=str(root))
        metrics.append(stats)
        if not root.is_dir():
            _log(f"원천 캐시가 없습니다: {root}")
            broken.append({"source": label, "path": str(root), "reason": "missing_root"})
            continue
        writer = TextStore(dest_root, source=label)
        processed = 0
        for path in sorted(root.glob(f"*{NOTICE_SUFFIX}")):
            if limit and processed >= limit:
                break
            processed += 1
            if processed % PROGRESS_EVERY == 0:
                _log(f"[{label}] {processed}개 확인, 공고 {stats.notices} 해시 {stats.hashes}")
            payload = read_payload(path)
            sha = _hash_key(path.name)
            if sha is not None:
                stats.hashes += 1
                if not isinstance(payload, dict):
                    stats.unreadable += 1
                    broken.append(
                        {"source": label, "path": str(path), "reason": REASON_UNREADABLE},
                    )
                    continue
                raw_units = _hash_units(payload.get("units"))
                if raw_units is None:
                    broken.append({"source": label, "path": str(path), "reason": REASON_BAD_UNITS})
                    continue
                digest = _units_digest(raw_units)
                previous = seen_hashes.get(sha)
                if previous is not None:
                    if previous[1] != digest:
                        hash_differs.append(
                            {
                                "key": sha,
                                "kept": {"source": previous[0], "path": previous[2]},
                                "differs": {"source": label, "path": str(path)},
                            },
                        )
                    continue
                seen_hashes[sha] = (label, digest, str(path))
                if find_hash_file(dest_root, sha) is not None:
                    present["hashes"] += 1
                    continue
                if dry_run:
                    migrated["hashes"] += 1
                    continue
                writer.save_hash(sha, _hash_pairs(raw_units))
                migrated["hashes"] += 1
                continue
            key = _notice_key(path.name)
            if key is None:
                broken.append({"source": label, "path": str(path), "reason": "unrecognized_name"})
                continue
            stats.notices += 1
            if not isinstance(payload, dict):
                stats.unreadable += 1
                broken.append({"source": label, "path": str(path), "reason": REASON_UNREADABLE})
                continue
            pairs = cache_unit_pairs(payload.get("units"))
            if pairs is None:
                broken.append({"source": label, "path": str(path), "reason": REASON_BAD_UNITS})
                continue
            digest = _units_digest([[loc, content] for loc, content in pairs])
            previous = seen_notices.get(key)
            if previous is not None:
                if previous[1] != digest:
                    notice_differs.append(
                        {
                            "key": f"{key[0]}_{key[1]}",
                            "kept": {"source": previous[0], "path": previous[2]},
                            "differs": {"source": label, "path": str(path)},
                        },
                    )
                continue
            seen_notices[key] = (label, digest, str(path))
            if find_notice_file(dest_root, key[0], key[1]) is not None:
                present["notices"] += 1
                continue
            if dry_run:
                migrated["notices"] += 1
                continue
            writer.save_notice(key[0], key[1], pairs)
            migrated["notices"] += 1

    return {
        "schema": "TEXT_STORE_MIGRATION_V1",
        "dest": str(dest_root),
        "dry_run": bool(dry_run),
        "limit": int(limit),
        "sources": [
            {
                "label": stats.label,
                "root": stats.root,
                "notices": stats.notices,
                "hashes": stats.hashes,
                "unreadable": stats.unreadable,
            }
            for stats in metrics
        ],
        "unique_notices": len(seen_notices),
        "unique_hashes": len(seen_hashes),
        "migrated": migrated,
        "already_present": present,
        "source_differs": {
            "notices": len(notice_differs),
            "hashes": len(hash_differs),
            "notice_path": _write_report(reports, "notice_conflicts.json", notice_differs),
            "hash_path": _write_report(reports, "hash_conflicts.json", hash_differs),
        },
        "broken": {
            "count": len(broken),
            "path": _write_report(reports, "broken_files.json", broken),
        },
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="옛 공고 첨부 텍스트 캐시를 공유 저장소 하나로 옮깁니다.",
    )
    parser.add_argument("--dest", required=True, help="대상 공유 저장소 루트")
    parser.add_argument(
        "--source",
        action="append",
        default=None,
        help="원천 캐시 경로. 우선순위 순서로 여러 번 줄 수 있습니다",
    )
    parser.add_argument("--dry-run", action="store_true", help="저장소에 쓰지 않고 셀 것만 셉니다")
    parser.add_argument("--limit", type=int, default=0, help="원천당 읽을 파일 수 상한. 0 은 전체")
    parser.add_argument("--report-dir", default=None, help="진단 목록 파일 디렉터리")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.limit < 0:
        print("--limit 은 0 이상이어야 합니다.", file=sys.stderr)
        return 2
    try:
        summary = migrate(
            args.dest,
            args.source,
            dry_run=bool(args.dry_run),
            limit=int(args.limit),
            report_dir=args.report_dir,
        )
    except (OSError, ValueError) as exc:
        print(f"텍스트 캐시 이전 실패: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
