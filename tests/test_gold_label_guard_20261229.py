"""확정 정답 라벨(data/gold) 무승인 변경 차단 시험.

새 스크립트·목록 파일·훅 설정이 기준 코드에 없으므로 새 심볼은 시험 함수 안에서
불러오고, 파일 존재를 assert 로 먼저 확인합니다.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "scripts" / "check_gold_labels.py"
MANIFEST_PATH = ROOT / "config" / "gold_labels_manifest.json"
PRECOMMIT_CONFIG_PATH = ROOT / ".pre-commit-config.yaml"


def _run_cli(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    assert SCRIPT_PATH.is_file(), "scripts/check_gold_labels.py 가 없습니다"
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험 대상 스크립트를 호출합니다
        [sys.executable, str(SCRIPT_PATH), "--repo-root", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _write_gold(repo_root: Path, rel: str, content: str | bytes) -> Path:
    path = repo_root / "data" / "gold" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def _record(
    repo_root: Path, reason: str = "최초 등록, 사용자 승인"
) -> subprocess.CompletedProcess[str]:
    return _run_cli(repo_root, "--record", "--reason", reason)


def _make_repo(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    payload = (
        files if files is not None else {"a/one.json": '{"label": 1}\n', "two.csv": "x,y\n1,2\n"}
    )
    for rel, content in payload.items():
        _write_gold(tmp_path, rel, content)
    recorded = _record(tmp_path)
    assert recorded.returncode == 0, recorded.stdout + recorded.stderr
    return tmp_path


def _snapshot_gold(repo_root: Path) -> dict[str, tuple[bytes, int]]:
    gold_dir = repo_root / "data" / "gold"
    snapshot: dict[str, tuple[bytes, int]] = {}
    for path in sorted(gold_dir.rglob("*")):
        if path.is_file() and not path.is_symlink():
            stat = path.stat()
            snapshot[path.relative_to(gold_dir).as_posix()] = (
                path.read_bytes(),
                stat.st_mtime_ns,
            )
    return snapshot


def test_changed_content_is_rejected(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_gold(repo, "two.csv", "x,y\n1,3\n")

    result = _run_cli(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "two.csv" in output
    assert "바뀐" in output
    assert "--record" in output


def test_deleted_file_is_rejected(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "data" / "gold" / "a" / "one.json").unlink()

    result = _run_cli(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "a/one.json" in output
    assert "없어진" in output


def test_new_file_is_rejected(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_gold(repo, "extra/new.json", "{}\n")

    result = _run_cli(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "extra/new.json" in output
    assert "목록에 없는" in output


def test_renamed_file_is_rejected(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    source = repo / "data" / "gold" / "two.csv"
    target = repo / "data" / "gold" / "renamed.csv"
    source.rename(target)

    result = _run_cli(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "two.csv" in output
    assert "renamed.csv" in output


def test_symlink_is_rejected(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    target = repo / "data" / "gold" / "a" / "one.json"
    outside = tmp_path / "outside.json"
    outside.write_text('{"label": 1}\n', encoding="utf-8")
    target.unlink()
    os.symlink(outside, target)

    result = _run_cli(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "a/one.json" in output
    assert "심볼릭" in output


def test_missing_gold_dir_passes(tmp_path: Path) -> None:
    repo = tmp_path
    (repo / "config").mkdir()
    (repo / "config" / "gold_labels_manifest.json").write_text("{broken", encoding="utf-8")

    result = _run_cli(repo)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "건너" in result.stdout + result.stderr


@pytest.mark.parametrize("entries", [(), (".DS_Store", "__pycache__/x.pyc")])
def test_empty_gold_dir_is_rejected(tmp_path: Path, entries: tuple[str, ...]) -> None:
    (tmp_path / "data" / "gold").mkdir(parents=True, exist_ok=True)
    for rel in entries:
        _write_gold(tmp_path, rel, "noise")
    manifest = tmp_path / "config" / "gold_labels_manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"files": {}}), encoding="utf-8")

    result = _run_cli(tmp_path)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "비어" in result.stdout + result.stderr


def test_missing_or_broken_manifest_rejected_when_gold_exists(tmp_path: Path) -> None:
    repo = tmp_path
    _write_gold(repo, "a/one.json", '{"label": 1}\n')

    missing = _run_cli(repo)
    assert missing.returncode == 2, missing.stdout + missing.stderr

    manifest = repo / "config" / "gold_labels_manifest.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    for broken in ("{not json", json.dumps({"files": []}), json.dumps({"files": {"a": 1}})):
        manifest.write_text(broken, encoding="utf-8")
        result = _run_cli(repo)
        assert result.returncode == 2, result.stdout + result.stderr


def test_ds_store_and_pycache_are_ignored(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_gold(repo, ".DS_Store", "noise")
    _write_gold(repo, "a/__pycache__/cached.pyc", "noise")

    result = _run_cli(repo)

    assert result.returncode == 0, result.stdout + result.stderr


def test_compare_and_record_do_not_touch_gold(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_gold(repo, "two.csv", "x,y\n1,9\n")
    before = _snapshot_gold(repo)

    compared = _run_cli(repo)
    assert compared.returncode == 1
    assert _snapshot_gold(repo) == before

    recorded = _record(repo, "사용자 승인으로 라벨 변경 반영")
    assert recorded.returncode == 0, recorded.stdout + recorded.stderr
    assert _snapshot_gold(repo) == before


def test_record_requires_reason_and_updates_manifest(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    manifest_path = repo / "config" / "gold_labels_manifest.json"
    original = manifest_path.read_text(encoding="utf-8")
    _write_gold(repo, "two.csv", "x,y\n1,4\n")

    empty_reason = _run_cli(repo, "--record", "--reason", "   ")
    assert empty_reason.returncode != 0
    assert manifest_path.read_text(encoding="utf-8") == original

    recorded = _record(repo, "사용자 승인으로 정답 라벨 갱신")
    assert recorded.returncode == 0, recorded.stdout + recorded.stderr
    assert "two.csv" in recorded.stdout + recorded.stderr
    assert _run_cli(repo).returncode == 0

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["files"]["two.csv"] != json.loads(original)["files"]["two.csv"]
    assert manifest["approved_date"] == "2026-12-29"
    assert "사용자 승인" in manifest["approval_basis"]


def test_hook_config_runs_both_stages_every_commit(tmp_path: Path) -> None:
    assert PRECOMMIT_CONFIG_PATH.is_file(), ".pre-commit-config.yaml 이 없습니다"
    config_text = PRECOMMIT_CONFIG_PATH.read_text(encoding="utf-8")
    (tmp_path / ".pre-commit-config.yaml").write_text(config_text, encoding="utf-8")
    config: dict[str, Any] = yaml.safe_load(
        (tmp_path / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    global_exclude = config.get("exclude", "")

    hooks = [
        hook
        for repo in config.get("repos", [])
        for hook in repo.get("hooks", [])
        if "scripts/check_gold_labels.py" in str(hook.get("entry", ""))
    ]
    assert hooks, "gold labels 검사 훅이 등록되지 않았습니다"
    stages = {stage for hook in hooks for stage in hook.get("stages", [])}
    assert {"pre-commit", "prepare-commit-msg"} <= stages

    for hook in hooks:
        assert hook.get("pass_filenames") is False, hook["id"]
        assert hook.get("always_run") is True, hook["id"]
        hook_exclude = hook.get("exclude", global_exclude)
        assert not re.search(hook_exclude, "data/gold/copilot_risk_20261201/evidence/a.json"), hook[
            "id"
        ]


def test_repository_manifest_is_registered() -> None:
    assert MANIFEST_PATH.is_file(), "config/gold_labels_manifest.json 이 없습니다"
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["approved_date"] == "2026-12-29"
    assert "사용자 승인" in manifest["approval_basis"]
    files = manifest["files"]
    assert isinstance(files, dict)
    assert len(files) == 1011
    for rel, digest in files.items():
        assert not rel.startswith("/")
        assert not rel.startswith("data/gold")
        assert re.fullmatch(r"[0-9a-f]{64}", digest), rel
