#!/usr/bin/env python3
"""사용자가 확정한 정답 라벨(data/gold)의 무승인 변경을 대조합니다.

기본 동작은 읽기 전용 대조입니다.
- data/gold 폴더가 없으면 건너뛰고 0 으로 끝납니다.
- 폴더가 있으면 config/gold_labels_manifest.json 의 SHA-256 목록과 대조해
  바뀐 파일, 없어진 파일, 목록에 없는 새 파일, 심볼릭 링크를 각각 알리고 1 로 끝납니다.
- 폴더는 있는데 비어 있으면 어긋남으로 보고 1 로 끝납니다.
- 목록 파일이 없거나 형식이 깨졌으면 2 로 끝납니다.
- --record --reason <근거> 는 사용자가 변경을 승인한 경우에만 목록을 다시 씁니다.
  이 스크립트는 어떤 경우에도 data/gold 폴더에 쓰지 않습니다.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GOLD_DIR_REL = Path("data") / "gold"
MANIFEST_REL = Path("config") / "gold_labels_manifest.json"
IGNORED_NAMES = frozenset({".DS_Store"})
IGNORED_DIR_NAMES = frozenset({"__pycache__"})
MANIFEST_SCHEMA = "GOLD_LABELS_MANIFEST_V1"
DEFAULT_APPROVED_DATE = "2026-12-29"
DEFAULT_APPROVAL_BASIS = "최초 등록, 사용자 승인"
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
RECORD_HINT = (
    "사용자가 이 라벨 변경을 명시적으로 승인한 경우에만 "
    "python3 scripts/check_gold_labels.py --record --reason '<승인 근거>' 를 실행하십시오."
)


class ManifestError(Exception):
    """목록 파일이 없거나 형식이 깨졌습니다."""


def is_ignored_name(name: str) -> bool:
    """대조에서 빼는 파일·디렉터리 이름입니다."""
    return name in IGNORED_NAMES or name in IGNORED_DIR_NAMES


def sha256_file(path: Path) -> str:
    """파일 내용의 SHA-256 해시를 계산합니다."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_gold_dir(gold_dir: Path) -> tuple[dict[str, str], list[str]]:
    """data/gold 를 읽기 전용으로 훑어 해시 목록과 심볼릭 링크 목록을 만듭니다."""
    hashes: dict[str, str] = {}
    symlinks: list[str] = []
    for current_root, dir_names, file_names in os.walk(gold_dir, followlinks=False):
        root_path = Path(current_root)
        kept_dirs: list[str] = []
        for dir_name in sorted(dir_names):
            if is_ignored_name(dir_name):
                continue
            candidate = root_path / dir_name
            rel = candidate.relative_to(gold_dir).as_posix()
            if candidate.is_symlink():
                symlinks.append(rel)
                continue
            kept_dirs.append(dir_name)
        dir_names[:] = kept_dirs
        for file_name in sorted(file_names):
            if is_ignored_name(file_name):
                continue
            candidate = root_path / file_name
            rel = candidate.relative_to(gold_dir).as_posix()
            if candidate.is_symlink():
                symlinks.append(rel)
                continue
            if not candidate.is_file():
                symlinks.append(rel)
                continue
            hashes[rel] = sha256_file(candidate)
    return hashes, sorted(symlinks)


def load_manifest(path: Path) -> dict[str, Any]:
    """목록 파일을 읽고 형식을 검사합니다."""
    if not path.is_file():
        raise ManifestError(f"목록 파일이 없습니다: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"목록 파일을 읽지 못했습니다: {path} ({exc})") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"목록 파일의 최상위가 객체가 아닙니다: {path}")
    files = data.get("files")
    if not isinstance(files, dict):
        raise ManifestError(f"목록 파일에 files 객체가 없습니다: {path}")
    for key, value in files.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ManifestError(f"목록 파일의 항목 형식이 잘못되었습니다: {key!r}")
        if not SHA256_PATTERN.fullmatch(value):
            raise ManifestError(f"목록 파일의 해시 형식이 잘못되었습니다: {key}")
    return data


def diff_manifests(old_files: dict[str, str], new_files: dict[str, str]) -> list[str]:
    """두 해시 목록의 차이를 사람이 읽는 줄 목록으로 만듭니다."""
    lines: list[str] = []
    for rel in sorted(set(old_files) - set(new_files)):
        lines.append(f"- 없어짐: {rel}")
    for rel in sorted(set(new_files) - set(old_files)):
        lines.append(f"+ 새 파일: {rel}")
    for rel in sorted(set(old_files) & set(new_files)):
        if old_files[rel] != new_files[rel]:
            lines.append(f"~ 바뀜: {rel}")
    return lines


def build_manifest(
    previous: dict[str, Any] | None,
    files: dict[str, str],
    reason: str,
) -> dict[str, Any]:
    """목록 파일에 기록할 객체를 만듭니다."""
    manifest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "root": GOLD_DIR_REL.as_posix(),
        "approved_date": DEFAULT_APPROVED_DATE,
        "approval_basis": DEFAULT_APPROVAL_BASIS,
        "files": dict(sorted(files.items())),
    }
    if previous is not None:
        manifest["approved_date"] = str(previous.get("approved_date", DEFAULT_APPROVED_DATE))
        manifest["approval_basis"] = str(previous.get("approval_basis", DEFAULT_APPROVAL_BASIS))
    manifest["recorded_date"] = datetime.date.today().isoformat()
    manifest["record_reason"] = reason
    return manifest


def report_mismatches(
    *,
    changed: list[str],
    missing: list[str],
    added: list[str],
    symlinks: list[str],
    empty: bool,
) -> bool:
    """어긋남을 출력하고 어긋남이 있었는지 돌려줍니다."""
    mismatched = bool(changed or missing or added or symlinks or empty)
    if changed:
        print("바뀐 파일:")
        for rel in changed:
            print(f"  ~ {rel}")
    if missing:
        print("없어진 파일:")
        for rel in missing:
            print(f"  - {rel}")
    if added:
        print("목록에 없는 새 파일:")
        for rel in added:
            print(f"  + {rel}")
    if symlinks:
        print("심볼릭 링크(또는 일반 파일이 아닌 항목):")
        for rel in symlinks:
            print(f"  ! {rel}")
    if empty:
        print("data/gold 폴더가 비어 있습니다.")
    if mismatched:
        print(
            "확정된 정답 라벨(data/gold)이 승인된 목록과 다릅니다. "
            "라벨을 되돌리거나, " + RECORD_HINT
        )
    return mismatched


def run_compare(root: Path, gold_dir: Path) -> int:
    """목록과 data/gold 를 읽기 전용으로 대조합니다."""
    manifest_path = root / MANIFEST_REL
    try:
        manifest = load_manifest(manifest_path)
    except ManifestError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    expected: dict[str, str] = manifest["files"]
    actual, symlinks = scan_gold_dir(gold_dir)
    linked = set(symlinks)
    changed = sorted(rel for rel in set(actual) & set(expected) if actual[rel] != expected[rel])
    missing = sorted(rel for rel in set(expected) - set(actual) - linked)
    added = sorted(rel for rel in set(actual) - set(expected))
    empty = not actual and not symlinks
    if report_mismatches(
        changed=changed,
        missing=missing,
        added=added,
        symlinks=symlinks,
        empty=empty,
    ):
        return 1
    print(f"정답 라벨 대조 통과: {len(actual)}개 파일이 목록과 같습니다.")
    return 0


def run_record(root: Path, gold_dir: Path, reason: str) -> int:
    """승인된 라벨 변경을 목록 파일에만 기록합니다."""
    if not reason.strip():
        print("오류: --record 에는 비어 있지 않은 --reason 이 필요합니다.", file=sys.stderr)
        return 2
    manifest_path = root / MANIFEST_REL
    previous: dict[str, Any] | None = None
    if manifest_path.is_file():
        try:
            previous = load_manifest(manifest_path)
        except ManifestError as exc:
            print(f"오류: 기존 목록을 읽지 못했습니다: {exc}", file=sys.stderr)
            return 2
    actual, symlinks = scan_gold_dir(gold_dir)
    if symlinks:
        print("오류: 심볼릭 링크는 목록에 기록할 수 없습니다.")
        for rel in symlinks:
            print(f"  ! {rel}")
        return 1
    if not actual:
        print("오류: data/gold 폴더가 비어 있어 목록을 기록하지 않습니다.")
        return 1
    old_files: dict[str, str] = previous["files"] if previous is not None else {}
    changes = diff_manifests(old_files, actual)
    manifest = build_manifest(previous, actual, reason.strip())
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    if changes:
        print("목록 변경 사항:")
        for line in changes:
            print(f"  {line}")
    else:
        print("목록 변경 사항 없음.")
    print(f"기록 완료: {len(actual)}개 파일, 근거: {reason.strip()}")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="확정 정답 라벨(data/gold) 변경 여부를 목록과 대조합니다."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="저장소 루트 (기본값: 현재 작업 디렉터리)",
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="승인된 현재 라벨 상태로 목록만 다시 씁니다",
    )
    parser.add_argument(
        "--reason",
        default="",
        help="--record 시 사용자 승인 근거",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = Path(args.repo_root).resolve()
    gold_dir = root / GOLD_DIR_REL
    if not gold_dir.exists():
        print("건너뜀: data/gold 폴더가 없어 정답 라벨 대조를 하지 않습니다.")
        return 0
    if args.record:
        return run_record(root, gold_dir, str(args.reason))
    return run_compare(root, gold_dir)


if __name__ == "__main__":
    raise SystemExit(main())
