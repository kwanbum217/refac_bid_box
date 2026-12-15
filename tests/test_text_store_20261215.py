"""공유 텍스트 저장소, 이전 도구, 운영 기본 경로 전환을 확인한다.

세 곳(.cache/reclass_batch, .cache/k2, .cache/manual_eval)에 나뉘어 있던 공고
첨부 추출 텍스트를 ``data/text_store`` 하나로 합친다. 운영 판정이 읽는 텍스트가
한 글자도 바뀌지 않아야 하므로, 이전 우선순위(``reclass_batch`` > ``k2`` >
``manual_eval``)와 읽기 결과가 같은지를 시험한다.

운영 DB, 운영 Redis, 실제 캐시는 읽지 않는다. 모든 경로는 임시 디렉터리다.
새 심볼 import 는 시험 함수 안에서 한다.
"""

from __future__ import annotations

import gzip
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest


def _write_gz(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8")))


def _write_notice(root: Path, bid_no: str, order: str, content: str) -> Path:
    path = root / f"{bid_no}_{order}.json.gz"
    _write_gz(path, {"units": [["공고문.pdf#쪽 1", content]]})
    return path


def _write_hash(root: Path, sha: str, content: str) -> Path:
    path = root / f"sha256_{sha}.json.gz"
    _write_gz(path, {"units": [["paragraph", 0, content, None, None]]})
    return path


def _payload_of(path: Path) -> dict[str, Any]:
    return json.loads(gzip.decompress(path.read_bytes()))


def test_text_store_root_env_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.text_store import ENV_TEXT_STORE_ROOT, resolve_text_store_root

    shared = tmp_path / "shared_store"
    monkeypatch.setenv(ENV_TEXT_STORE_ROOT, str(shared))
    assert resolve_text_store_root() == shared
    explicit = tmp_path / "explicit_store"
    assert resolve_text_store_root(explicit) == explicit


def test_worktree_uses_main_repo_root(tmp_path: Path) -> None:
    """워크트리에서 실행해도 주 저장소 루트 아래 저장소를 본다."""
    from scripts.text_store import main_repo_root, resolve_text_store_root

    repo = tmp_path / "main_repo"
    repo.mkdir()
    identity = ("-c", "user.email=test@example.com", "-c", "user.name=test")

    def git(cwd: Path, *args: str) -> None:
        command = ["git", "-C", str(cwd), *identity, *args]
        subprocess.run(command, check=True, capture_output=True, text=True)  # noqa: S603

    git(repo, "init", "-b", "main")
    git(repo, "commit", "--allow-empty", "-m", "init")
    worktree = tmp_path / "linked_worktree"
    git(repo, "worktree", "add", str(worktree), "-b", "task-branch")

    assert main_repo_root(worktree) == repo.resolve()
    assert resolve_text_store_root("data/text_store", start=worktree) == (
        repo.resolve() / "data/text_store"
    )
    assert main_repo_root(tmp_path) == tmp_path.resolve()


def test_store_uses_sharded_layout_and_records_source(tmp_path: Path) -> None:
    from scripts.text_store import TextStore, hash_path, notice_path

    store = TextStore(tmp_path / "store", source="extract", extractor_version="ex-1")
    pairs = [("공고문.pdf#쪽 1", "적격심사 기준에 따른다."), ("과업지시서.hwp#문단 2", "80점")]
    store.save_notice("R26BK00000001", "000", pairs)
    sha = "a" * 64
    store.save_hash(sha, [("paragraph", 0, "본문", None, None)])

    path = notice_path(tmp_path / "store", "R26BK00000001", "000")
    assert path == tmp_path / "store/notices/R26BK00000001_000.json.gz"
    assert path.is_file()
    assert hash_path(tmp_path / "store", sha) == (
        tmp_path / "store/hashes/aa" / f"sha256_{sha}.json.gz"
    )
    assert store.load_notice("R26BK00000001", "000") == pairs
    assert store.load_hash(sha) == [("paragraph", 0, "본문", None, None)]
    assert _payload_of(path)["source"] == "extract"
    assert _payload_of(path)["extractor_version"] == "ex-1"
    assert _payload_of(path)["units"] == [list(pair) for pair in pairs]


def test_store_reads_legacy_layout_but_not_past_broken_shard(tmp_path: Path) -> None:
    from scripts.text_store import TextCache, TextStore, notice_path

    root = tmp_path / "store"
    legacy = _write_notice(root, "R26BK00000002", "000", "옛 배치 본문")
    store = TextStore(root)

    assert store.load_notice("R26BK00000002", "000") == TextCache(root).load_notice(
        "R26BK00000002",
        "000",
    )
    shard = notice_path(root, "R26BK00000002", "000")
    shard.parent.mkdir(parents=True, exist_ok=True)
    shard.write_bytes(b"not gzip")
    assert legacy.is_file()
    assert store.load_notice("R26BK00000002", "000") is None


def _three_sources(tmp_path: Path) -> tuple[Path, Path, Path]:
    primary = tmp_path / "reclass_batch" / "texts"
    secondary = tmp_path / "k2" / "texts"
    third = tmp_path / "manual_eval" / "texts"
    for root in (primary, secondary, third):
        root.mkdir(parents=True)
    return primary, secondary, third


def test_migration_follows_operating_priority(tmp_path: Path) -> None:
    """같은 공고가 여러 원천에 있으면 운영 판정이 읽는 순서로 고른다."""
    from scripts.migrate_text_caches import migrate
    from scripts.text_store import TextStore

    primary, secondary, third = _three_sources(tmp_path)
    _write_notice(primary, "R26BK00000010", "000", "reclass 본문")
    _write_notice(secondary, "R26BK00000010", "000", "k2 본문")
    _write_notice(secondary, "R26BK00000011", "000", "k2 만 있는 본문")
    _write_notice(third, "R26BK00000011", "000", "manual 본문")
    _write_notice(third, "R26BK00000012", "000", "manual 전용 본문")
    _write_hash(primary, "b" * 64, "reclass 해시")
    _write_hash(secondary, "b" * 64, "k2 해시")
    _write_hash(third, "c" * 64, "manual 해시")

    dest = tmp_path / "store"
    summary = migrate(dest, [primary, secondary, third], report_dir=tmp_path / "reports")

    store = TextStore(dest)
    assert store.load_notice("R26BK00000010", "000") == [("공고문.pdf#쪽 1", "reclass 본문")]
    assert store.load_notice("R26BK00000011", "000") == [("공고문.pdf#쪽 1", "k2 만 있는 본문")]
    assert store.load_notice("R26BK00000012", "000") == [("공고문.pdf#쪽 1", "manual 전용 본문")]
    assert store.load_hash("b" * 64) == [("paragraph", 0, "reclass 해시", None, None)]
    assert store.load_hash("c" * 64) == [("paragraph", 0, "manual 해시", None, None)]
    assert summary["migrated"] == {"notices": 3, "hashes": 2}
    assert summary["unique_notices"] == 3
    assert summary["source_differs"]["notices"] == 2
    assert summary["source_differs"]["hashes"] == 1
    conflicts = json.loads(Path(summary["source_differs"]["notice_path"]).read_text("utf-8"))
    assert {item["key"] for item in conflicts} == {"R26BK00000010_000", "R26BK00000011_000"}
    assert conflicts[0]["kept"]["source"] == "reclass_batch"
    assert _payload_of(dest / "notices" / "R26BK00000010_000.json.gz")["source"] == "reclass_batch"


def test_migration_keeps_existing_destination_and_sources(tmp_path: Path) -> None:
    """대상에 이미 있는 파일은 덮어쓰지 않고, 원천은 건드리지 않는다."""
    from scripts.migrate_text_caches import migrate
    from scripts.text_store import TextStore, notice_path

    primary, _secondary, _third = _three_sources(tmp_path)
    source_path = _write_notice(primary, "R26BK00000020", "000", "원천 본문")
    source_before = (source_path.stat().st_size, source_path.read_bytes())
    dest = tmp_path / "store"
    keep = notice_path(dest, "R26BK00000020", "000")
    _write_gz(keep, {"units": [["공고문.pdf#쪽 1", "대상 기존 본문"]]})

    summary = migrate(dest, [primary], report_dir=tmp_path / "reports")

    assert summary["migrated"] == {"notices": 0, "hashes": 0}
    assert summary["already_present"] == {"notices": 1, "hashes": 0}
    assert TextStore(dest).load_notice("R26BK00000020", "000") == [
        ("공고문.pdf#쪽 1", "대상 기존 본문")
    ]
    assert (source_path.stat().st_size, source_path.read_bytes()) == source_before


def test_migration_reports_broken_files_and_dry_run_writes_nothing(tmp_path: Path) -> None:
    from scripts.migrate_text_caches import migrate
    from scripts.text_store import find_notice_file

    primary, _secondary, _third = _three_sources(tmp_path)
    _write_notice(primary, "R26BK00000030", "000", "정상 본문")
    broken = primary / "R26BK00000031_000.json.gz"
    broken.write_bytes(b"\x1f\x8b broken")
    _write_gz(primary / "R26BK00000032_000.json.gz", {"units": [["공고문.pdf#쪽 1", "   "]]})

    dest = tmp_path / "dry_store"
    summary = migrate(dest, [primary], dry_run=True, report_dir=tmp_path / "reports")

    assert summary["migrated"] == {"notices": 1, "hashes": 0}
    assert summary["broken"]["count"] == 2
    assert find_notice_file(dest, "R26BK00000030", "000") is None
    broken_list = json.loads(Path(summary["broken"]["path"]).read_text("utf-8"))
    assert {Path(item["path"]).name for item in broken_list} == {
        "R26BK00000031_000.json.gz",
        "R26BK00000032_000.json.gz",
    }


def test_operational_paths_default_to_shared_store() -> None:
    """운영 판정 경로의 기본 텍스트 저장소가 공유 저장소이고 재정의가 동작한다."""
    from scripts import judge_autopilot, judge_shadow_load, reclass_batch
    from scripts.text_store import DEFAULT_TEXT_STORE

    assert reclass_batch.DEFAULT_TEXT_CACHE == DEFAULT_TEXT_STORE
    assert judge_shadow_load.DEFAULT_TEXT_CACHE == DEFAULT_TEXT_STORE
    assert judge_autopilot.GATE_TEXT_CACHE == DEFAULT_TEXT_STORE
    assert reclass_batch.TextCache is judge_shadow_load.TextStore.__mro__[1]

    override = "/tmp/legacy_text_cache_override"
    reclass_args = reclass_batch._parse_args(["--text-cache", override])
    assert reclass_args.text_cache == override
    shadow_args = judge_shadow_load.build_parser().parse_args(
        ["--domain", "method_reclass", "--base-version", "method-old", "--text-cache", override]
    )
    assert shadow_args.text_cache == override
    assert shadow_args.text_cache_fallback == []
