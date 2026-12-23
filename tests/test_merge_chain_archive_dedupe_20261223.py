"""작업 폴더 보관 중복 생략과 화면 빌드 산출물 정리 시험(2026-12-23).

주 저장소에 이미 있는 같은 내용의 파일은 복사하지 않고 manifest 로 원본을
찾을 수 있는지, 내용이 다르거나 없는 파일은 보관되는지, 심볼릭 링크를
따라가지 않는지 임시 Git 저장소에서 확인합니다.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MERGE_CHAIN = REPO_ROOT / "scripts" / "orca_merge_chain.py"

FAKE_LEVEL1 = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "level1", "argv": args, "cwd": os.getcwd()}) + chr(10))
print(json.dumps({"verdict": "pass", "gates": {}}))
"""

FAKE_FULL_SUITE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "full_suite", "argv": args, "cwd": os.getcwd()}) + chr(10))
print("7 passed in 1.00s")
"""

FAKE_VALIDATE = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"script": "validate", "argv": args, "cwd": os.getcwd()}) + chr(10))
print("통과")
"""


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - 고정 인자 목록으로 시험용 명령만 실행합니다
        argv,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    proc = _run(["git", *args], cwd)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return proc


def _executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _write_fake_orca(bindir: Path, body: str) -> None:
    if os.name == "nt":
        script = bindir / "orca_impl.py"
        script.write_text(body, encoding="utf-8")
        launcher = bindir / "orca.cmd"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        return
    script = bindir / "orca"
    script.write_text(body, encoding="utf-8")
    script.chmod(0o755)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "worker@example.com")
    _git(repo, "config", "user.name", "worker")


def _merge_fixture(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "repo"
    _init_repo(repo)
    scripts = repo / "scripts"
    scripts.mkdir()
    _executable(scripts / "orca_level1_gate.py", FAKE_LEVEL1)
    _executable(scripts / "premerge_full_suite_gate.py", FAKE_FULL_SUITE)
    _executable(scripts / "validate_agent_rules.py", FAKE_VALIDATE)
    state = repo / "docs" / "context" / "CURRENT_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text(
        "# 현재 상태\n\n> **updated_at**: 2026-12-23\n> **source_commit**: `aaaaaaaa`\n",
        encoding="utf-8",
    )
    (repo / "shared.txt").write_text("base\n", encoding="utf-8")
    (repo / ".gitignore").write_text(
        ".orca/\n.cache/\n.pytest_cache/\n__pycache__/\n.ruff_cache/\n.mypy_cache/\n"
        ".env\n.venv/\n.hypothesis/\nnode_modules/\nfrontend/dist/\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: 기준 커밋")

    remote = tmp_path / "remote.git"
    _run(["git", "init", "--bare", str(remote)], tmp_path)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "origin", "main")

    log = tmp_path / "fake.log"
    env = dict(os.environ)
    env["FAKE_LOG"] = str(log)

    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    _write_fake_orca(
        bindir,
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(os.environ['FAKE_LOG']).open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'script': 'orca', 'argv': args}) + chr(10))\n"
        "if args[:2] == ['worktree', 'rm']:\n"
        "    selector = args[args.index('--worktree') + 1] if '--worktree' in args else ''\n"
        "    wt = selector[5:] if selector.startswith('path:') else selector\n"
        "    if wt:\n"
        "        subprocess.run(\n"
        "            ['git', '-C', os.environ['FAKE_REPO'], 'worktree', 'remove', '--force', wt],\n"
        "            check=False,\n"
        "        )\n"
        "    print(json.dumps({'ok': True, 'result': {'removed': True}}))\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'ok': True, 'result': {}}))\n",
    )
    env["PATH"] = f"{bindir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_REPO"] = str(repo)
    return {"repo": repo, "remote": remote, "log": log, "env": env}


def _add_branch_worktree(
    repo: Path,
    wt: Path,
    branch: str,
    files: dict[str, str],
    message: str,
) -> None:
    _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
    for rel, content in files.items():
        target = wt / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(wt, "add", ".")
    _git(wt, "commit", "-m", message)
    _git(wt, "config", "extensions.worktreeConfig", "true")
    _git(
        wt,
        "config",
        "--worktree",
        "orca.capsule",
        str(wt / ".orca" / "capsules" / "task_demo" / "capsule.yaml"),
    )


def _run_chain(
    fixture: dict[str, Any], worktree: Path, branch: str
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = _run(
        [
            sys.executable,
            str(MERGE_CHAIN),
            "--repo",
            str(fixture["repo"]),
            branch,
            "--json",
        ],
        worktree.parent,
        env=fixture["env"],
    )
    return proc, json.loads(proc.stdout) if proc.stdout.strip() else {}


CAPSULE_TEXT = 'schema: ORCA_TASK_CAPSULE_V2\nallowed_write_files:\n  - "tests/test_one.py"\n'


def test_archive_skips_identical_files_and_records_manifest(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    repo_capsule = repo / ".orca" / "capsules" / "task_demo" / "capsule.yaml"
    repo_capsule.parent.mkdir(parents=True, exist_ok=True)
    repo_capsule.write_text(CAPSULE_TEXT, encoding="utf-8", newline="\n")

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    wt_capsule = wt_one / ".orca" / "capsules" / "task_demo" / "capsule.yaml"
    wt_capsule.parent.mkdir(parents=True, exist_ok=True)
    wt_capsule.write_text(CAPSULE_TEXT, encoding="utf-8", newline="\n")
    wt_diff = wt_one / ".orca" / "capsules" / "task_demo" / "branch_only.json"
    wt_diff.write_text('{"branch": "feat/one"}\n', encoding="utf-8")
    repo_diff = repo / ".orca" / "capsules" / "task_demo" / "branch_only.json"
    repo_diff.write_text('{"branch": "different"}\n', encoding="utf-8")
    wt_missing = wt_one / ".orca" / "capsules" / "task_demo" / "only_in_worktree.json"
    wt_missing.write_text('{"kept": true}\n', encoding="utf-8")

    proc, payload = _run_chain(fixture, wt_one, "feat/one")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert payload["ok"] is True
    assert not wt_one.exists()

    evidence_target = repo / ".orca" / "evidence" / "wt_wt_one"
    manifest_path = evidence_target / "archive_manifest.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    skipped = {entry["relative_path"]: entry for entry in manifest["skipped"]}
    assert set(skipped) == {".orca/capsules/task_demo/capsule.yaml"}
    skipped_entry = skipped[".orca/capsules/task_demo/capsule.yaml"]
    assert repo_capsule.read_bytes() == CAPSULE_TEXT.encode("utf-8")
    assert skipped_entry["sha256"] == hashlib.sha256(repo_capsule.read_bytes()).hexdigest()
    assert skipped_entry["original_path"] == str(repo_capsule)
    assert not (evidence_target / "capsules" / "task_demo" / "capsule.yaml").exists()

    copied = {entry["relative_path"]: entry for entry in manifest["copied"]}
    assert set(copied) == {
        ".orca/capsules/task_demo/branch_only.json",
        ".orca/capsules/task_demo/only_in_worktree.json",
    }
    assert (evidence_target / "capsules" / "task_demo" / "branch_only.json").read_text(
        encoding="utf-8"
    ) == '{"branch": "feat/one"}\n'
    assert (evidence_target / "capsules" / "task_demo" / "only_in_worktree.json").read_text(
        encoding="utf-8"
    ) == '{"kept": true}\n'
    assert manifest["copied_count"] == 2
    assert manifest["skipped_count"] == 1

    cleanup_steps = [step for step in payload["steps"] if step["step"] == "cleanup"]
    assert len(cleanup_steps) == 1
    assert cleanup_steps[0]["status"] == "ok"
    assert cleanup_steps[0]["archive_copied"] == 2
    assert cleanup_steps[0]["archive_skipped"] == 1


@pytest.mark.skipif(os.name == "nt", reason="Windows 심볼릭 링크 생성 권한이 필요합니다")
def test_archive_preserves_symlink_without_following(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    secret = repo / "secret.txt"
    secret.write_text("main repo secret\n", encoding="utf-8")

    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    wt_capsule = wt_one / ".orca" / "capsules" / "task_demo" / "capsule.yaml"
    wt_capsule.parent.mkdir(parents=True, exist_ok=True)
    wt_capsule.write_text(CAPSULE_TEXT, encoding="utf-8", newline="\n")
    link = wt_one / ".orca" / "capsules" / "task_demo" / "linked.txt"
    os.symlink(secret, link)

    proc, payload = _run_chain(fixture, wt_one, "feat/one")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert payload["ok"] is True

    archived_link = (
        repo / ".orca" / "evidence" / "wt_wt_one" / "capsules" / "task_demo" / "linked.txt"
    )
    assert archived_link.is_symlink()
    assert os.readlink(archived_link) == str(secret)
    manifest = json.loads(
        (repo / ".orca" / "evidence" / "wt_wt_one" / "archive_manifest.json").read_text(
            encoding="utf-8"
        )
    )
    copied = {entry["relative_path"]: entry for entry in manifest["copied"]}
    assert copied[".orca/capsules/task_demo/linked.txt"]["type"] == "symlink"


def test_archive_failure_keeps_worktree(tmp_path: Path) -> None:
    fixture = _merge_fixture(tmp_path)
    repo = fixture["repo"]
    wt_one = tmp_path / "wt_one"
    _add_branch_worktree(
        repo,
        wt_one,
        "feat/one",
        {"tests/test_one.py": "def test_one():\n    assert True\n"},
        "feat: 첫 번째 기능",
    )
    wt_capsule = wt_one / ".orca" / "capsules" / "task_demo" / "capsule.yaml"
    wt_capsule.parent.mkdir(parents=True, exist_ok=True)
    wt_capsule.write_text(CAPSULE_TEXT, encoding="utf-8", newline="\n")
    blocking = repo / ".orca" / "evidence" / "wt_wt_one"
    blocking.parent.mkdir(parents=True, exist_ok=True)
    blocking.write_text("blocked\n", encoding="utf-8")

    proc, payload = _run_chain(fixture, wt_one, "feat/one")
    assert proc.returncode != 0
    assert payload["ok"] is False
    assert payload["cleanup_pending"]
    assert wt_one.exists()
