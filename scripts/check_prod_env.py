#!/usr/bin/env python3
"""운영 배포 전 환경 구성 사전 점검 도구.

.env.prod (또는 --env-file 로 지정한 환경 파일)의 다음 항목을 점검합니다.

1. 필수 환경 변수 누락
2. 개발 기본값 잔여(root 계정, development 모드, localhost 주소, 짧은 비밀 키)
3. 인증서 및 알림 비밀 파일 존재
4. 디스크/메모리 여유, CPU 아키텍처

점검 결과는 변수 이름만 언급하고, 비밀 값 자체는 절대 출력하지 않습니다.
문제가 있으면 종료 코드 1 을 반환합니다.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import sys
from pathlib import Path, PureWindowsPath

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# docker-compose.prod.yml 의 :? 필수 환경 변수와 대응합니다.
REQUIRED_VARS: list[str] = [
    "ENVIRONMENT",
    "SECRET_KEY",
    "CORS_ALLOWED_ORIGINS",
    "DB_USER",
    "DB_PASSWORD",
    "DB_NAME",
    "MYSQL_ROOT_PASSWORD",
    "REDIS_PASSWORD",
    "MEILI_MASTER_KEY",
    "TRUSTED_PROXY_IPS",
    "BACKUP_DB_USER",
    "BACKUP_DB_PASSWORD",
    "GF_SECURITY_ADMIN_PASSWORD",
    "TLS_DOMAIN",
    "TLS_CERT_DIR",
    "MODEL_MANIFEST_SIGNING_KEY",
]

# 값이 그대로 남아 있으면 위험한 개발 기본값입니다.
DEV_DEFAULT_ENVIRONMENT = "development"
PRODUCTION_ENVIRONMENT = "production"
DEV_DEFAULT_DB_USER = "root"
MIN_SECRET_KEY_LEN = 32

# 이 주소가 값에 포함되어 있으면 개발 환경 잔여로 간주합니다.
DEV_HOST_HINTS = ("localhost", "127.0.0.1")

# 2026-12-25 개발 서버 측정값 기준: named volume(MySQL 약 52GB + Meilisearch 약 24GB),
# 7세대 백업, 이미지·빌드 캐시, OOM 여유를 고려한 최소 사양.
DEFAULT_MIN_DISK_GB = 100
DEFAULT_MIN_MEMORY_GB = 16
ALLOWED_CPU: list[str] = ["x86_64", "AMD64", "aarch64", "arm64"]

ALERTMANAGER_SECRET_DIR = PROJECT_ROOT / "docker" / "secrets"
ALERTMANAGER_CRITICAL_FILE = "alertmanager_slack_url"
ALERTMANAGER_WARNING_FILE = "alertmanager_slack_warning_url"

TLS_CERT_FILE_NAME = "fullchain.pem"
TLS_KEY_FILE_NAME = "privkey.pem"


def load_env_file(path: Path) -> dict[str, str]:
    """간단한 .env 파서. 주석과 빈 줄은 건너뜁니다. 값은 반환하지 않습니다(호출자 확인용)."""
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1].strip()
        env[key] = value
    return env


def total_memory_bytes() -> int:
    """물리 메모리 바이트를 반환합니다. 판독 실패 시 0 입니다(점검 건너뜀)."""
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return pages * page_size
    except (AttributeError, ValueError, OSError):
        return 0


def disk_free_bytes(path: Path = PROJECT_ROOT) -> int:
    """경로의 디스크 여유 바이트를 반환합니다."""
    return shutil.disk_usage(str(path)).free


def check_required(values: dict[str, str], findings: list[str]) -> None:
    for name in REQUIRED_VARS:
        if not values.get(name):
            findings.append(f"필수 환경 변수가 비어 있습니다: {name}")


def check_dev_defaults(values: dict[str, str], findings: list[str]) -> None:
    environment = values.get("ENVIRONMENT", "")
    if environment == DEV_DEFAULT_ENVIRONMENT:
        findings.append(
            f"개발 기본값이 여전히 남아 있습니다: ENVIRONMENT={DEV_DEFAULT_ENVIRONMENT}"
        )
    elif environment and environment != PRODUCTION_ENVIRONMENT:
        findings.append(f"ENVIRONMENT 값은 {PRODUCTION_ENVIRONMENT} 이어야 합니다")
    if values.get("DB_USER") == DEV_DEFAULT_DB_USER:
        findings.append(f"개발 기본값이 여전히 남아 있습니다: DB_USER={DEV_DEFAULT_DB_USER}")
    secret_key = values.get("SECRET_KEY", "")
    if secret_key and len(secret_key) < MIN_SECRET_KEY_LEN:
        findings.append(f"비밀 키가 너무 짧습니다({MIN_SECRET_KEY_LEN}자 이상 필요): SECRET_KEY")
    for name, value in values.items():
        lowered = value.lower()
        if any(hint in lowered for hint in DEV_HOST_HINTS):
            findings.append(f"개발용 주소가 남아 있을 수 있습니다: {name}")


def check_secret_files(values: dict[str, str], project_root: Path, findings: list[str]) -> None:
    tls_cert_dir = values.get("TLS_CERT_DIR")
    if tls_cert_dir:
        is_path = (
            tls_cert_dir.startswith(("/", "./", "../"))
            or PureWindowsPath(tls_cert_dir).is_absolute()
        )
        if not is_path:
            findings.append(
                "TLS_CERT_DIR 은 / 또는 ./ 로 시작해야 합니다(아니면 볼륨 이름으로 해석됨)"
            )
        cert_dir = project_root / tls_cert_dir
        if not cert_dir.is_dir():
            findings.append(f"TLS 인증서 디렉터리가 없습니다: TLS_CERT_DIR={tls_cert_dir}")
        else:
            for file_name in (TLS_CERT_FILE_NAME, TLS_KEY_FILE_NAME):
                if not (cert_dir / file_name).is_file():
                    findings.append(f"인증서 파일이 없습니다: TLS_CERT_DIR/{file_name}")

    secret_dir = project_root / "docker" / "secrets"
    if not (secret_dir / ALERTMANAGER_CRITICAL_FILE).is_file():
        findings.append(
            f"알림 비밀 파일이 없습니다: {ALERTMANAGER_CRITICAL_FILE}"
            " (ALERTMANAGER_SLACK_WEBHOOK_URL 을 채우고"
            " scripts/render_alertmanager_secret.py 를 실행하십시오)"
        )
    if not (secret_dir / ALERTMANAGER_WARNING_FILE).is_file():
        findings.append(f"알림 비밀 파일이 없습니다: {ALERTMANAGER_WARNING_FILE}")


def check_resources(min_disk_gb: int, min_memory_gb: int, findings: list[str]) -> None:
    free = disk_free_bytes()
    if free < min_disk_gb * (2**30):
        findings.append(f"디스크 여유 공간이 부족합니다(필요 약 {min_disk_gb}GB)")
    memory = total_memory_bytes()
    if memory and memory < min_memory_gb * (2**30):
        findings.append(f"메모리가 부족합니다(필요 약 {min_memory_gb}GB)")


def check_cpu(allowed_cpu: list[str], findings: list[str]) -> None:
    machine = platform.machine()
    allowed = {item.upper() for item in allowed_cpu}
    if machine.upper() not in allowed:
        findings.append(f"지원하지 않는 CPU 아키텍처입니다: {machine}")


def run_checks(
    env_file_path: Path,
    min_disk_gb: int,
    min_memory_gb: int,
    allowed_cpu: list[str],
    project_root: Path = PROJECT_ROOT,
    resources_only: bool = False,
) -> list[str]:
    values = load_env_file(env_file_path)
    findings: list[str] = []
    if resources_only:
        if not env_file_path.is_file():
            print(f"환경 파일이 없습니다(건너뜀): {env_file_path}")
    else:
        check_required(values, findings)
        check_dev_defaults(values, findings)
        check_secret_files(values, project_root, findings)
    check_resources(min_disk_gb, min_memory_gb, findings)
    check_cpu(allowed_cpu, findings)
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="운영 배포 전 환경 구성 사전 점검 도구")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=PROJECT_ROOT / ".env.prod",
        help="점검할 환경 파일 경로(기본: .env.prod)",
    )
    parser.add_argument(
        "--min-disk-gb",
        type=int,
        default=DEFAULT_MIN_DISK_GB,
        help=f"최소 디스크 여유 공간(GB, 기본 {DEFAULT_MIN_DISK_GB})",
    )
    parser.add_argument(
        "--min-memory-gb",
        type=int,
        default=DEFAULT_MIN_MEMORY_GB,
        help=f"최소 메모리(GB, 기본 {DEFAULT_MIN_MEMORY_GB})",
    )
    parser.add_argument(
        "--cpu",
        type=str,
        default=",".join(ALLOWED_CPU),
        help="허용 CPU 아키텍처(쉼표 구분, 기본 x86_64,AMD64,aarch64,arm64)",
    )
    parser.add_argument(
        "--resources-only",
        action="store_true",
        help="환경 파일/비밀 파일 점검 없이 디스크·메모리·CPU 만 점검합니다",
    )
    args = parser.parse_args(argv)

    allowed_cpu = [item.strip() for item in args.cpu.split(",") if item.strip()]
    findings = run_checks(
        args.env_file,
        args.min_disk_gb,
        args.min_memory_gb,
        allowed_cpu,
        resources_only=args.resources_only,
    )

    for finding in findings:
        print(finding)
    if findings:
        print(f"구성 검사 실패: 문제 {len(findings)}건")
        return 1
    print("구성 검사 통과: 문제 없음")
    return 0


if __name__ == "__main__":
    sys.exit(main())
