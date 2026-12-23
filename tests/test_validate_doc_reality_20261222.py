from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "validate_doc_reality.py"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_fixture(root: Path) -> None:
    _write(root / ".gitignore", "__pycache__/\n.venv/\n")
    _write(
        root / "Makefile",
        ".PHONY: build\n\nbuild:\n\t@echo build\n",
    )
    _write(
        root / "docker-compose.yml",
        "services:\n  app:\n    image: app\n  db:\n    image: db\n",
    )
    _write(
        root / "docker-compose.prod.yml",
        "services:\n  app:\n    image: app\n  worker:\n    image: worker\n  meilisearch:\n    image: meili\n",
    )
    _write(root / ".env.example", "APP_ENV=development\nSECRET_KEY=change-me\n")
    _write(root / "scripts" / "tool.py", "print('ok')\n")
    _write(
        root / "README.md",
        "# fixture\n\n기준 문서다.\n",
    )
    _write(
        root / "docs" / "ops" / "runbook.md",
        "\n".join(
            [
                "# 운영 절차",
                "",
                "정상 참조: `scripts/tool.py`, `make build`, `.env`의 `APP_ENV`, `docker compose up -d app`",
                "없는 파일: `scripts/missing.py`",
                "없는 make 대상: `make deploy`",
                "없는 환경변수: `.env`의 `MISSING_ENV` 설정",
                "없는 서비스: `docker compose -f docker-compose.prod.yml up -d web worker`",
                "",
            ]
        ),
    )
    _write(
        root / "docs" / "analysis" / "ignored.md",
        "제외 문서: `scripts/not-scanned.py`\n",
    )
    _write(
        root / ".agents" / "skills" / "demo" / "SKILL.md",
        "스킬 참조: `scripts/tool.py`\n",
    )


def _run(
    root: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    run_env = None
    if env is not None:
        run_env = {**os.environ, **env}
        run_env.pop("GIT_DIR", None)
        run_env.pop("GIT_WORK_TREE", None)
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        text=True,
        capture_output=True,
        check=False,
        env=run_env,
    )


def _isolated_env(root: Path) -> dict[str, str]:
    return {"GIT_CEILING_DIRECTORIES": str(root.parent)}


def test_reports_all_four_categories_and_fails_on_new_mismatches(tmp_path: Path) -> None:
    _make_fixture(tmp_path)
    proc = _run(tmp_path, "--json")

    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    findings = payload["findings"]
    categories = {item["category"] for item in findings}
    assert categories == {"path", "make_target", "env_var", "compose_service"}

    targets = {(item["category"], item["target"]) for item in findings}
    assert ("path", "scripts/missing.py") in targets
    assert ("make_target", "deploy") in targets
    assert ("env_var", "MISSING_ENV") in targets
    assert ("compose_service", "web") in targets

    assert ("path", "scripts/tool.py") not in targets
    assert ("make_target", "build") not in targets
    assert ("env_var", "APP_ENV") not in targets
    assert ("compose_service", "app") not in targets
    assert all("ignored.md" not in item["file"] for item in findings)
    assert all("not-scanned.py" not in item["target"] for item in findings)


def test_baseline_waives_existing_and_only_new_mismatch_fails(tmp_path: Path) -> None:
    _make_fixture(tmp_path)
    baseline = tmp_path / "config" / "doc_reality_baseline.json"

    write_proc = _run(tmp_path, "--baseline", str(baseline), "--write-baseline")
    assert write_proc.returncode == 0, write_proc.stderr
    saved = json.loads(baseline.read_text(encoding="utf-8"))
    assert len(saved["waivers"]) == 4

    clean_proc = _run(tmp_path, "--baseline", str(baseline), "--json")
    assert clean_proc.returncode == 0, clean_proc.stderr
    clean_payload = json.loads(clean_proc.stdout)
    assert clean_payload["new_findings"] == []
    assert len(clean_payload["findings"]) == 4

    _write(
        tmp_path / "docs" / "ops" / "new_regression.md",
        "새 참조: `scripts/new_missing.py`\n",
    )
    bad_proc = _run(tmp_path, "--baseline", str(baseline), "--json")
    assert bad_proc.returncode == 1, bad_proc.stderr
    bad_payload = json.loads(bad_proc.stdout)
    new_targets = {(item["category"], item["target"]) for item in bad_payload["new_findings"]}
    assert new_targets == {("path", "scripts/new_missing.py")}


def test_ignore_marker_skips_same_and_previous_line(tmp_path: Path) -> None:
    _write(tmp_path / ".gitignore", "# fixture\n")
    _write(tmp_path / "README.md", "# fixture\n")
    _write(
        tmp_path / "docs" / "ops" / "ignore.md",
        "\n".join(
            [
                "`scripts/ignored_same.py` <!-- command-reality-ignore -->",
                "<!-- command-reality-ignore -->",
                "`scripts/ignored_prev.py`",
                "일반 문장",
                "`scripts/flagged_third.py`",
                "",
            ]
        ),
    )
    proc = _run(tmp_path, "--json")
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    paths = {item["target"] for item in payload["findings"] if item["category"] == "path"}
    assert paths == {"scripts/flagged_third.py"}


def test_gitignore_fallback_matches_git_without_repository(tmp_path: Path) -> None:
    _write(
        tmp_path / ".gitignore",
        "\n".join(
            [
                "dist/",
                ".orca/",
                "logs/",
                "*.log",
                "data/backups/**/*.sql",
                "benchmarks/*.md",
                "!benchmarks/keep.md",
            ]
        )
        + "\n",
    )
    _write(
        tmp_path / "docs" / "ops" / "ignore_fallback.md",
        "\n".join(
            [
                "무시 대상: `frontend/dist/bundle.js`, `.orca/evidence/trace.json`, "
                "`logs/app.log`, `data/backups/model.sql`, `data/backups/nested/model.sql`, "
                "`benchmarks/drop.md`",
                "보고 대상: `scripts/missing.py`, `benchmarks/keep.md`",
                "",
            ]
        ),
    )
    proc = _run(tmp_path, "--json", env=_isolated_env(tmp_path))

    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    path_targets = {item["target"] for item in payload["findings"] if item["category"] == "path"}
    assert path_targets == {"scripts/missing.py", "benchmarks/keep.md"}
    assert payload.get("ignore_source") == "gitignore"
    assert payload["stats"].get("skipped_path_checks") == 0


def test_unjudgeable_ignore_skips_reporting_and_prints_count(tmp_path: Path) -> None:
    _write(
        tmp_path / "docs" / "ops" / "no_ignore.md",
        "누락 참조: `scripts/missing_one.py`, `scripts/missing_two.py`\n",
    )
    proc = _run(tmp_path, "--json", env=_isolated_env(tmp_path))

    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    path_findings = [item for item in payload["findings"] if item["category"] == "path"]
    assert path_findings == []
    assert payload["stats"].get("skipped_path_checks") == 2
    assert payload.get("ignore_source") == "unavailable"

    human = _run(tmp_path, env=_isolated_env(tmp_path))
    assert human.returncode == 0, human.stderr
    assert "건너뜀 2건" in human.stdout


def test_compose_yaml_parse_failure_warns_instead_of_silent_skip(tmp_path: Path) -> None:
    _write(
        tmp_path / "docs" / "ops" / "compose_broken.md",
        "서비스 기동: `docker compose up -d app`\n",
    )
    _write(tmp_path / "docker-compose.yml", "services:\n  app: [unclosed\n")
    proc = _run(tmp_path, "--json", env=_isolated_env(tmp_path))

    assert proc.returncode == 0, proc.stderr
    assert "경고" in proc.stderr
    assert "docker-compose.yml" in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["stats"].get("skipped_compose_refs") == 1
    assert any("docker-compose.yml" in item for item in payload.get("warnings", []))
    assert not any(item["category"] == "compose_service" for item in payload["findings"])


def test_git_archive_copy_matches_working_tree(tmp_path: Path) -> None:
    archive_root = tmp_path / "archive"
    archive_root.mkdir()
    # 병합 도구는 병합 결과를 커밋하기 전(staged) 상태에서 시험하므로 HEAD 가 아니라
    # 색인 트리를 복제합니다. HEAD 를 쓰면 새 문서를 더하는 병합이 항상 실패합니다.
    tree_proc = subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO_ROOT), "write-tree"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    archive_ref = tree_proc.stdout.strip() if tree_proc.returncode == 0 else "HEAD"
    archive_proc = subprocess.run(  # noqa: S603
        ["git", "-C", str(REPO_ROOT), "archive", "--format=tar", archive_ref],  # noqa: S607
        capture_output=True,
        check=False,
    )
    if archive_proc.returncode == 0 and archive_proc.stdout:
        with tarfile.open(fileobj=io.BytesIO(archive_proc.stdout), mode="r:") as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(archive_root, filter="data")
            else:
                tar.extractall(archive_root)  # noqa: S202
    else:
        shutil.copytree(
            REPO_ROOT,
            archive_root,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                ".git",
                ".orca",
                ".venv",
                "node_modules",
                "__pycache__",
                ".pytest_cache",
                ".mypy_cache",
                ".ruff_cache",
            ),
        )

    working = _run(REPO_ROOT, "--json")
    copied = _run(archive_root, "--json")

    assert working.returncode == 0, working.stdout + working.stderr
    assert copied.returncode == 0, copied.stdout + copied.stderr
    working_payload = json.loads(working.stdout)
    copied_payload = json.loads(copied.stdout)
    assert copied_payload["findings"] == working_payload["findings"]
    assert copied_payload["new_findings"] == working_payload["new_findings"] == []
    assert copied_payload["stale_baseline"] == working_payload["stale_baseline"]
    assert copied_payload["stats"]["scanned_docs"] == working_payload["stats"]["scanned_docs"]
    assert copied_payload["stats"]["categories"] == working_payload["stats"]["categories"]
    assert copied_payload["stats"].get("skipped_total") == 0
    assert working_payload["stats"].get("skipped_total") == 0


def test_real_repo_scan_finishes_under_sixty_seconds_with_clean_baseline() -> None:
    baseline = REPO_ROOT / "config" / "doc_reality_baseline.json"
    assert baseline.exists(), "실제 저장소 기준 목록이 있어야 한다"

    started = time.monotonic()
    proc = _run(REPO_ROOT, "--json")
    elapsed = time.monotonic() - started

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert elapsed < 60.0, f"문서 전체 검사가 {elapsed:.2f}초 걸렸다"
    payload = json.loads(proc.stdout)
    assert payload["stats"]["scanned_docs"] >= 100
    waiver_keys = {
        (item["category"], item["file"], item["target"])
        for item in json.loads(baseline.read_text(encoding="utf-8"))["waivers"]
    }
    finding_keys = {
        (item["category"], item["file"], item["target"]) for item in payload["findings"]
    }
    assert finding_keys == waiver_keys
    assert len(finding_keys) > 0
    assert payload["new_findings"] == []


def _load_validator_module() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location("validate_doc_reality_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_git_ignored_paths_passes_nul_bytes_without_carriage_returns(
    tmp_path: Path, monkeypatch: Any
) -> None:
    module = _load_validator_module()
    ignored_path = "docs/운영 비밀/메모.md"
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(
            argv, 0, stdout=ignored_path.encode("utf-8") + b"\0", stderr=b""
        )

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    ignored = module._git_ignored_paths(tmp_path, {ignored_path, "scripts/tool.py"})

    assert ignored == {ignored_path}
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert "-z" in argv
    assert kwargs.get("text") in (None, False)
    payload = kwargs.get("input")
    assert isinstance(payload, bytes)
    assert b"\r" not in payload
    assert payload.endswith(b"\0")
    entries = payload.split(b"\0")[:-1]
    assert ignored_path.encode("utf-8") in entries
    assert b"scripts/tool.py" in entries


def test_git_check_ignore_recognizes_korean_and_space_paths_in_temp_repo(
    tmp_path: Path,
) -> None:
    subprocess.run(
        ["git", "init"],  # noqa: S607
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    _write(tmp_path / ".gitignore", "docs/운영 비밀/\n")
    ignored_path = "docs/운영 비밀/메모.md"
    _write(tmp_path / ignored_path, "비밀\n")

    module = _load_validator_module()
    ignored, source = module._ignored_paths(tmp_path, {ignored_path, "scripts/tool.py"})

    assert source == "git"
    assert ignored == {ignored_path}
