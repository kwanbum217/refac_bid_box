"""scripts/check_prod_env.py 사전 점검 도구 시험.

새 심볼은 모두 시험 함수 안에서 가져옵니다(게이트 11).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_prod_env.py"
ENV_EXAMPLE = REPO_ROOT / ".env.prod.example"

REQUIRED_DUMMY: dict[str, str] = {
    "ENVIRONMENT": "production",
    "SECRET_KEY": "A" * 32,
    "CORS_ALLOWED_ORIGINS": "https://example.com",
    "DB_USER": "app_user",
    "DB_PASSWORD": "db-password-for-test-only",
    "DB_NAME": "bidbox_prod",
    "MYSQL_ROOT_PASSWORD": "root-password-for-test-only",
    "REDIS_PASSWORD": "redis-password-for-test-only",
    "MEILI_MASTER_KEY": "meili-master-key-for-test-only",
    "TRUSTED_PROXY_IPS": "172.30.0.0/24",
    "BACKUP_DB_USER": "backup_user",
    "BACKUP_DB_PASSWORD": "backup-password-for-test-only",
    "GF_SECURITY_ADMIN_PASSWORD": "admin-password-for-test-only",
    "TLS_DOMAIN": "example.com",
    "TLS_CERT_DIR": "./deploy/certs",
    "MODEL_MANIFEST_SIGNING_KEY": "signing-key-for-test-only",
}


def _write_env(tmp_path: Path, values: dict[str, str]) -> Path:
    lines = [f"{key}={value}" for key, value in values.items()]
    path = tmp_path / "env.prod"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_project_root(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    secret_dir = root / "docker" / "secrets"
    secret_dir.mkdir(parents=True)
    (secret_dir / "alertmanager_slack_url").write_text(
        "https://hooks.slack.com/services/test", encoding="utf-8"
    )
    (secret_dir / "alertmanager_slack_warning_url").write_text(
        "https://hooks.slack.com/services/test-warning", encoding="utf-8"
    )
    cert_dir = root / "deploy" / "certs"
    cert_dir.mkdir(parents=True)
    (cert_dir / "fullchain.pem").write_text("cert", encoding="utf-8")
    (cert_dir / "privkey.pem").write_text("key", encoding="utf-8")
    return root


def _run_checks(
    tmp_path: Path,
    env_values: dict[str, str],
    monkeypatch,
    *,
    memory_bytes: int = 8 * (2**30),
    disk_bytes: int = 100 * (2**30),
    machine: str = "x86_64",
    allowed_cpu: list[str] | None = None,
    with_secret_file: bool = True,
) -> list[str]:
    from scripts import check_prod_env

    monkeypatch.setattr(check_prod_env, "total_memory_bytes", lambda: memory_bytes)
    monkeypatch.setattr(check_prod_env, "disk_free_bytes", lambda: disk_bytes)
    monkeypatch.setattr(check_prod_env.platform, "machine", lambda: machine)

    env_file = _write_env(tmp_path, env_values)
    project_root = _make_project_root(tmp_path)
    if not with_secret_file:
        (project_root / "docker" / "secrets" / "alertmanager_slack_url").unlink()
    cpu = allowed_cpu or ["x86_64", "AMD64", "aarch64", "arm64"]
    return check_prod_env.run_checks(env_file, 30, 2, cpu, project_root=project_root)


def test_필수_값_누락_시_실패(tmp_path: Path, monkeypatch):
    from scripts import check_prod_env

    env_file = _write_env(tmp_path, {})
    project_root = _make_project_root(tmp_path)
    monkeypatch.setattr(check_prod_env, "total_memory_bytes", lambda: 8 * (2**30))
    monkeypatch.setattr(check_prod_env, "disk_free_bytes", lambda: 100 * (2**30))
    monkeypatch.setattr(check_prod_env.platform, "machine", lambda: "x86_64")
    findings = check_prod_env.run_checks(env_file, 30, 2, ["x86_64"], project_root=project_root)
    assert findings
    for name in check_prod_env.REQUIRED_VARS:
        assert any(f"비어 있습니다: {name}" in finding for finding in findings), name


def test_개발_기본값_잔여_시_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(
        tmp_path,
        {
            **REQUIRED_DUMMY,
            "ENVIRONMENT": "development",
            "DB_USER": "root",
            "SECRET_KEY": "short",
            "OLLAMA_BASE_URL": "http://localhost:11434",
        },
        monkeypatch,
    )
    messages = "\n".join(findings)
    assert "ENVIRONMENT=development" in messages
    assert "DB_USER=root" in messages
    assert "SECRET_KEY" in messages
    assert any("OLLAMA_BASE_URL" in finding for finding in findings)


def test_비밀_값_출력_금지(tmp_path: Path, capsys):
    from scripts.check_prod_env import main

    env_file = _write_env(
        tmp_path,
        {
            **REQUIRED_DUMMY,
            "SECRET_KEY": "super-secret-do-not-print-me-12345678",
            "DB_PASSWORD": "do-not-print-db-password-abcdef",
        },
    )
    code = main(
        [
            "--env-file",
            str(env_file),
            "--min-disk-gb",
            "30",
            "--min-memory-gb",
            "2",
            "--cpu",
            "x86_64,aarch64",
        ],
    )
    # secrets/* 와 deploy/certs 가 실제 저장소 루트에 없으므로 필수 값 누락으로
    # 종료 코드 1 이 예상됩니다. 중요 출력은 값 노출 여부입니다.
    assert code == 1
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "super-secret-do-not-print-me-12345678" not in output
    assert "do-not-print-db-password-abcdef" not in output


def test_env_prod_example_더미_값으로_통과(tmp_path: Path, monkeypatch):
    """`.env.prod.example` 만 채워도 구성 검사가 통과해야 한다(수락 기준 1)."""
    from scripts.check_prod_env import run_checks

    template = ENV_EXAMPLE.read_text(encoding="utf-8")
    filled_lines: list[str] = []
    for line in template.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, _, _ = stripped.partition("=")
            key = key.strip()
            if key in REQUIRED_DUMMY:
                filled_lines.append(f"{key}={REQUIRED_DUMMY[key]}")
            else:
                filled_lines.append(line)
        else:
            filled_lines.append(line)
    env_file = tmp_path / "env.prod"
    env_file.write_text("\n".join(filled_lines) + "\n", encoding="utf-8")

    project_root = _make_project_root(tmp_path)
    findings = run_checks(
        env_file, 30, 2, ["x86_64", "AMD64", "aarch64", "arm64"], project_root=project_root
    )
    assert not findings, findings


def test_웹훅_비밀_파일_누락_시_실패(tmp_path: Path, monkeypatch):
    values = dict(REQUIRED_DUMMY)
    values["ALERTMANAGER_SLACK_WEBHOOK_URL"] = "https://hooks.slack.com/services/test"
    findings = _run_checks(tmp_path, values, monkeypatch, with_secret_file=False)
    assert any("alertmanager_slack_url" in finding for finding in findings)
    assert not any("https://hooks.slack.com/services/test" in finding for finding in findings)


def test_tls_인증서_디렉터리_누락_시_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(
        tmp_path,
        {**REQUIRED_DUMMY, "TLS_CERT_DIR": "deploy/no-such-certs"},
        monkeypatch,
    )
    assert any("TLS 인증서 디렉터리가 없습니다" in finding for finding in findings)


def test_디스크_부족_시_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(tmp_path, REQUIRED_DUMMY, monkeypatch, disk_bytes=100 * (2**20))
    assert any("디스크 여유 공간" in finding for finding in findings)


def test_메모리_부족_시_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(tmp_path, REQUIRED_DUMMY, monkeypatch, memory_bytes=256 * (2**20))
    assert any("메모리" in finding for finding in findings)


def test_지원_하지_않는_CPU_시_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(tmp_path, REQUIRED_DUMMY, monkeypatch, machine="m68k")
    assert any("CPU 아키텍처" in finding for finding in findings)


def test_모델_서명_키_필수_누락_시_실패(tmp_path: Path, monkeypatch):
    values = dict(REQUIRED_DUMMY)
    del values["MODEL_MANIFEST_SIGNING_KEY"]
    findings = _run_checks(tmp_path, values, monkeypatch)
    assert any("MODEL_MANIFEST_SIGNING_KEY" in finding for finding in findings)


def test_리소스_전용_점검_환경_파일_없어도_필수_변수_보고_안함(tmp_path: Path, monkeypatch, capsys):
    from scripts import check_prod_env

    monkeypatch.setattr(check_prod_env, "total_memory_bytes", lambda: 16 * (2**30))
    monkeypatch.setattr(check_prod_env, "disk_free_bytes", lambda: 200 * (2**30))
    monkeypatch.setattr(check_prod_env.platform, "machine", lambda: "x86_64")
    project_root = _make_project_root(tmp_path)
    findings = check_prod_env.run_checks(
        tmp_path / "does-not-exist.env",
        100,
        16,
        ["x86_64"],
        project_root=project_root,
        resources_only=True,
    )
    captured = capsys.readouterr()
    assert any("환경 파일이 없습니다(건너뜀)" in line for line in captured.out.splitlines())
    assert not any("비어 있습니다:" in finding for finding in findings)
    assert not findings


def test_웹훅_비밀_파일_값_무관_존재_확인(tmp_path: Path, monkeypatch):
    from scripts import check_prod_env

    monkeypatch.setattr(check_prod_env, "total_memory_bytes", lambda: 16 * (2**30))
    monkeypatch.setattr(check_prod_env, "disk_free_bytes", lambda: 200 * (2**30))
    monkeypatch.setattr(check_prod_env.platform, "machine", lambda: "x86_64")
    env_file = _write_env(tmp_path, REQUIRED_DUMMY)
    # 알림 웹훅 값을 넣지 않아도 두 비밀 파일이 모두 존재해야 통과한다.
    project_root = _make_project_root(tmp_path)
    findings = check_prod_env.run_checks(env_file, 100, 16, ["x86_64"], project_root=project_root)
    assert not findings, findings
    (project_root / "docker" / "secrets" / "alertmanager_slack_url").unlink()
    findings = check_prod_env.run_checks(env_file, 100, 16, ["x86_64"], project_root=project_root)
    assert any("alertmanager_slack_url" in finding for finding in findings)


def test_환경_파일_없어도_죽지_않고_필수_건만_보고(tmp_path: Path, monkeypatch):
    from scripts import check_prod_env

    monkeypatch.setattr(check_prod_env, "total_memory_bytes", lambda: 8 * (2**30))
    monkeypatch.setattr(check_prod_env, "disk_free_bytes", lambda: 100 * (2**30))
    monkeypatch.setattr(check_prod_env.platform, "machine", lambda: "x86_64")
    project_root = _make_project_root(tmp_path)
    findings = check_prod_env.run_checks(
        tmp_path / "does-not-exist.env",
        30,
        2,
        ["x86_64"],
        project_root=project_root,
    )
    assert findings
    for name in check_prod_env.REQUIRED_VARS:
        assert any(f"비어 있습니다: {name}" in finding for finding in findings)


def test_cli_문제가_있으면_종료_코드_1(tmp_path: Path):
    env_file = _write_env(tmp_path, {})
    # 실제 저장소 루트를 점검하므로 필수 값 누락으로 종료 코드 1 이 예상됩니다.
    completed = subprocess.run(  # noqa: S603 - 고정된 시험 스크립트 경로만 실행합니다
        [sys.executable, str(SCRIPT), "--env-file", str(env_file)],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        timeout=30,
    )
    assert completed.returncode == 1


def test_운영이_아닌_환경_이름이면_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(tmp_path, {**REQUIRED_DUMMY, "ENVIRONMENT": "staging"}, monkeypatch)
    assert any("ENVIRONMENT" in finding and "production" in finding for finding in findings)


def test_인증서_폴더가_절대_경로여도_찾는다(tmp_path: Path, monkeypatch):
    cert_dir = tmp_path / "external-certs"
    cert_dir.mkdir()
    (cert_dir / "fullchain.pem").write_text("cert", encoding="utf-8")
    (cert_dir / "privkey.pem").write_text("key", encoding="utf-8")
    findings = _run_checks(tmp_path, {**REQUIRED_DUMMY, "TLS_CERT_DIR": str(cert_dir)}, monkeypatch)
    assert not any("TLS_CERT_DIR" in finding for finding in findings)


def test_환경_예시는_운영_compose_가_읽는_변수만_담는다():
    import re

    compose = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    compose_names = set(re.findall(r"\$\{([A-Z0-9_]+)", compose))
    rendered_by_script = {
        "ALERTMANAGER_SLACK_WEBHOOK_URL",
        "ALERTMANAGER_SLACK_WARNING_WEBHOOK_URL",
    }
    example = ENV_EXAMPLE.read_text(encoding="utf-8")
    names = set(re.findall(r"^(?:# )?([A-Z][A-Z0-9_]+)=", example, flags=re.MULTILINE))
    assert names - compose_names - rendered_by_script == set()
    required = set(re.findall(r"\$\{([A-Z0-9_]+):\?", compose))
    assert required - names == set()


def test_인증서_폴더가_볼륨_이름처럼_보이면_실패(tmp_path: Path, monkeypatch):
    findings = _run_checks(
        tmp_path, {**REQUIRED_DUMMY, "TLS_CERT_DIR": "deploy/certs"}, monkeypatch
    )
    assert any("TLS_CERT_DIR" in finding and "볼륨" in finding for finding in findings)


@pytest.mark.parametrize("cert_dir", ["C:\\certs", "C:/certs"])
def test_윈도우_절대_경로는_볼륨_이름으로_보지_않는다(tmp_path: Path, monkeypatch, cert_dir):
    findings = _run_checks(tmp_path, {**REQUIRED_DUMMY, "TLS_CERT_DIR": cert_dir}, monkeypatch)
    assert not any("볼륨" in finding for finding in findings)


@pytest.mark.parametrize("cert_dir", ["certs", "C:certs"])
def test_이름이나_드라이브만_있는_값은_거부한다(tmp_path: Path, monkeypatch, cert_dir):
    findings = _run_checks(tmp_path, {**REQUIRED_DUMMY, "TLS_CERT_DIR": cert_dir}, monkeypatch)
    assert any("TLS_CERT_DIR" in finding and "볼륨" in finding for finding in findings)


def test_웹훅을_비우고_렌더하면_점검이_채울_값을_알려준다(tmp_path: Path, monkeypatch):
    from scripts import render_alertmanager_secret as render

    for name in ("ALERTMANAGER_SLACK_WEBHOOK_URL", "ALERTMANAGER_SLACK_WARNING_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)
    values = {**REQUIRED_DUMMY, "ALERTMANAGER_SLACK_WEBHOOK_URL": ""}
    secret_file = tmp_path / "rendered" / "alertmanager_slack_url"
    secret_file.parent.mkdir()
    assert render.render_alertmanager_secret(_write_env(tmp_path, values), secret_file) is False
    assert not secret_file.exists()
    findings = _run_checks(tmp_path, values, monkeypatch, with_secret_file=False)
    assert any("ALERTMANAGER_SLACK_WEBHOOK_URL" in item for item in findings)


def test_환경_예시는_웹훅을_필수로_안내한다():
    example = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "\nALERTMANAGER_SLACK_WEBHOOK_URL=\n" in example


def test_배포_문서의_모델_이관_명령은_새로_받은_저장소에서도_통과한다():
    """data/model_files 에 추적 파일이 있어 --force 없이는 들여오기가 중단됩니다."""
    text = (REPO_ROOT / "docs" / "ops" / "production_deployment.md").read_text(encoding="utf-8")
    imports = [line for line in text.splitlines() if "sync_model_files.py import" in line]
    assert imports
    assert all("--force" in line for line in imports)
    assert "model_files_bundle.tar.gz.sha256" in text
