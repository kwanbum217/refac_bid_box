"""
tests/test_ci_release_download_hardening_20261201.py

GitHub 릴리스 자산 다운로드 간헐 실패(HTTP 618 jwt:expired) 대응 계약을 정적으로 검증합니다.

  1. 릴리스 자산을 받는 모든 설치 스텝(actionlint, syft, gitleaks)은
     set -euo pipefail, curl 재시도, 공식 checksums 기반 sha256 검증을 갖는다.
  2. actionlint 와 syft 는 버전이 박힌 actions/cache 키로 캐시되어
     캐시 적중 시 다운로드 자체가 사라진다.
  3. 공급망 보안 검증 작업은 anchore/sbom-action 을 쓰지 않고 검증된 syft 를
     직접 실행하며, SBOM 파일명·형식·업로드 artifact 이름은 기존과 같다.
  4. 모든 uses 는 40자 커밋 SHA 로 고정한다.

워크플로를 실행하지 않고 파일 내용만 대조합니다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ci.yml"

SUPPLY_CHAIN_JOB = "supply-chain"
SBOM_FILE = "refac-bid-box-sbom.spdx.json"
SBOM_ARTIFACT = "supply-chain-sbom"
RELEASE_DOWNLOAD_STEPS = ("Install actionlint", "Install syft", "Install gitleaks")

RETRY_FLAGS = ("--retry 5", "--retry-all-errors", "--retry-delay 10", "--connect-timeout 10")


def _jobs() -> dict[str, Any]:
    data = yaml.safe_load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "ci.yml 최상위 YAML 은 딕셔너리여야 합니다."
    jobs = data.get("jobs")
    assert isinstance(jobs, dict), "ci.yml 에 jobs 테이블이 있어야 합니다."
    return jobs


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job.get("steps", [])
    assert isinstance(steps, list), "job steps 는 배열이어야 합니다."
    return [step for step in steps if isinstance(step, dict)]


def _all_steps() -> list[tuple[str, dict[str, Any]]]:
    return [(name, step) for name, job in _jobs().items() for step in _steps(job)]


def _step_named(job_name: str, step_name: str) -> dict[str, Any]:
    for step in _steps(_jobs()[job_name]):
        if step.get("name") == step_name:
            return step
    raise AssertionError(f"{job_name} 작업에 '{step_name}' 스텝이 없습니다.")


def test_release_download_steps_verify_checksum_and_retry() -> None:
    steps = {step.get("name"): step for _, step in _all_steps()}
    for name in RELEASE_DOWNLOAD_STEPS:
        assert name in steps, f"ci.yml 에 '{name}' 스텝이 없습니다."
        run = str(steps[name].get("run", ""))
        assert "set -euo pipefail" in run, (
            f"{name} 스텝이 실패를 삼키지 않도록 set -euo pipefail 이 필요합니다."
        )
        for flag in RETRY_FLAGS:
            assert flag in run, f"{name} 스텝의 curl 에 '{flag}' 옵션이 없습니다."
        assert "sha256sum -c -" in run, f"{name} 스텝에 체크섬 검증이 없습니다."
        install_at = max(run.find("tar -xzf"), run.find("sudo install"))
        assert run.index("sha256sum -c -") < install_at, (
            f"{name} 스텝이 체크섬 검증 전에 압축을 풀거나 설치합니다."
        )


def test_actionlint_and_syft_use_version_keyed_cache() -> None:
    expected = {
        "Cache actionlint binary": ("actionlint-", "1.7.12", "~/.local/bin/actionlint"),
        "Cache syft binary": ("syft-", "1.51.1", "~/.local/bin/syft"),
    }
    steps = {step.get("name"): (job_name, step) for job_name, step in _all_steps()}
    for step_name, (prefix, version, path) in expected.items():
        assert step_name in steps, f"ci.yml 에 '{step_name}' 스텝이 없습니다."
        job_name, step = steps[step_name]
        assert str(step.get("uses", "")).startswith("actions/cache@"), (
            f"{job_name} 작업의 '{step_name}' 는 actions/cache 여야 합니다."
        )
        inputs = step.get("with", {})
        assert inputs.get("path") == path, (
            f"'{step_name}' 캐시 경로가 다릅니다: {inputs.get('path')}"
        )
        key = str(inputs.get("key", ""))
        assert key.startswith(prefix), f"'{step_name}' 캐시 키 접두가 예상과 다릅니다: {key}"
        assert version in key, f"'{step_name}' 캐시 키에 고정 버전이 있어야 합니다: {key}"


def test_supply_chain_uses_verified_syft_instead_of_sbom_action() -> None:
    uses_lines = [str(step.get("uses", "")) for _, step in _all_steps()]
    assert not any("anchore/sbom-action" in line for line in uses_lines), (
        "ci.yml 에서 anchore/sbom-action 을 제거하고 syft 를 직접 실행해야 합니다."
    )

    syft_step = _step_named(SUPPLY_CHAIN_JOB, "Install syft")
    assert "SYFT_VERSION" in str(syft_step.get("env", {})), (
        "syft 버전이 환경변수로 고정되어야 합니다."
    )

    sbom = _step_named(SUPPLY_CHAIN_JOB, "Generate application SBOM")
    run = str(sbom.get("run", ""))
    assert "syft" in run, "SBOM 생성은 설치한 syft 로 실행해야 합니다."
    assert f"spdx-json={SBOM_FILE}" in run, f"SBOM 형식과 파일명이 기존과 달라졌습니다: {run}"
    assert sbom.get("if") == "always() && steps.build-image.outcome == 'success'", (
        "SBOM 생성 조건은 기존과 같아야 합니다."
    )

    upload = _step_named(SUPPLY_CHAIN_JOB, "Upload SBOM artifact")
    assert upload.get("uses", "").startswith("actions/upload-artifact@"), (
        "SBOM 업로드는 actions/upload-artifact 가 담당해야 합니다."
    )
    inputs = upload.get("with", {})
    assert inputs.get("name") == SBOM_ARTIFACT, "업로드 artifact 이름이 기존과 달라졌습니다."
    assert inputs.get("path") == SBOM_FILE, "업로드 경로가 기존과 달라졌습니다."
    assert inputs.get("if-no-files-found") == "error", "SBOM 이 없으면 실패해야 합니다."


TARBALL_ASSETS = {
    "Install actionlint": "actionlint_${ACTIONLINT_VERSION}_linux_amd64.tar.gz",
    "Install syft": "syft_${SYFT_VERSION}_linux_amd64.tar.gz",
    "Install gitleaks": "gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz",
}

STALE_TARBALL_PATHS = ("/tmp/actionlint.tar.gz", "/tmp/syft.tar.gz", "/tmp/gitleaks.tar.gz")


def test_saved_tarball_name_matches_checksum_asset() -> None:
    """내려받은 tarball 은 체크섬 파일이 가리키는 자산명 그대로 저장해야 한다.

    체크섬 파일의 각 줄은 `<해시>  <자산명>` 형식이므로, tarball 을 다른 이름으로
    저장하면 `sha256sum -c -` 가 `FAILED open or read` 로 실패한다.
    """
    steps = {step.get("name"): step for _, step in _all_steps()}
    for step_name, asset in TARBALL_ASSETS.items():
        assert step_name in steps, f"ci.yml 에 '{step_name}' 스텝이 없습니다."
        run = str(steps[step_name].get("run", ""))
        assert f'asset="{asset}"' in run, (
            f"{step_name} 스텝이 자산명을 '{asset}' 로 고정해야 합니다."
        )
        assert '-o "/tmp/${asset}"' in run, (
            f"{step_name} 스텝의 tarball 저장 경로 파일명이 체크섬 대상 자산명과 달라졌습니다."
        )
        assert 'grep " ${asset}$"' in run, (
            f"{step_name} 스텝의 체크섬 추출이 자산명 전체 줄 일치가 아닙니다."
        )
        assert 'tar -xzf "/tmp/${asset}"' in run, (
            f"{step_name} 스텝의 압축 해제 경로가 내려받은 자산명과 다릅니다."
        )
        for stale in STALE_TARBALL_PATHS:
            assert stale not in run, (
                f"{step_name} 스텝에 자산명을 무시한 저장 경로 {stale} 가 남아 있습니다."
            )


def test_all_actions_are_pinned_to_commit_sha() -> None:
    for _, step in _all_steps():
        uses = step.get("uses")
        if not uses:
            continue
        action, _, sha = str(uses).partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", sha), (
            f"{uses} 가 40자 커밋 SHA 로 고정되지 않았습니다."
        )
        assert action, f"{uses} 에 액션 이름이 없습니다."
