from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "validate_doc_reality.py"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_fixture(root: Path) -> None:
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


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        text=True,
        capture_output=True,
        check=False,
    )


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
    assert len(payload["findings"]) >= 20
    assert payload["new_findings"] == []
