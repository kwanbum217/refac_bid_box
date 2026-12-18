#!/usr/bin/env python3
"""
scripts/orca_skill_receipt.py

Orca 정본 스킬(orca skills get orchestration) 영수증 발급 및 실시간 검증 모듈.

2층 게이트 아키텍처:
  - 1층: 세션 시작 훅(.claude/settings.json SessionStart)으로 정본을 자동 주입 및 발급.
  - 2층: Task 생성(create) 및 워커 기동(dispatch) 시 정본 영수증의 유효성을 fail-closed 로 검증.

영수증 계약:
  - 정본 출력의 sha256 해시
  - Orca 런타임 appVersion
  - 발급 시각(issued_at)
  - 코디네이터 터미널 핸들(coordinator_handle)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess  # nosec B404 - 고정된 orca 명령만 실행합니다
import sys
import time
from contextlib import suppress
from datetime import datetime

try:
    from datetime import UTC
except ImportError:
    from datetime import timezone

    UTC = timezone.utc  # noqa: UP017

from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
# 세션별 영수증 보관 디렉터리. 코디네이터 세션(터미널 핸들)마다 파일이
# 하나씩 생기므로 다른 세션의 발급이 이 세션의 영수증을 지우지 못합니다.
DEFAULT_RECEIPT_DIR = PROJECT_ROOT / ".orca" / "skill_receipts"
# 이전 단일 파일 경로. 다른 세션에서 발급한 영수증을 이 세션 검증에 쓰지 않도록
# 읽기는 마이그레이션 용도로만 유지합니다. 새 발급은 세션 파일에 먼저 씁니다.
LEGACY_RECEIPT_PATH = PROJECT_ROOT / ".orca" / "skill_receipt.json"
DEFAULT_RECEIPT_PATH = LEGACY_RECEIPT_PATH
CANONICAL_COMMAND = "orca skills get orchestration"
RECEIPT_SCHEMA = "ORCA_SKILL_RECEIPT_V1"
RESOLUTION_COMMAND = "python3 scripts/orca_skill_receipt.py issue"
HANDLE_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]")


def sanitize_handle(handle: str) -> str:
    """터미널 핸들을 파일 이름으로 안전하게 바꿉니다."""
    cleaned = HANDLE_SAFE_RE.sub("-", (handle or "").strip())
    return cleaned.strip(".-") or "unknown-session"


def session_receipt_path(
    handle: str,
    receipt_dir: str | Path | None = None,
) -> Path:
    """코디네이터 핸들별 영수증 파일 경로를 돌려줍니다."""
    directory = Path(receipt_dir) if receipt_dir is not None else DEFAULT_RECEIPT_DIR
    return directory / f"{sanitize_handle(handle)}.json"


def resolve_receipt_path(
    receipt_path: str | Path | None = None,
    handle: str | None = None,
    receipt_dir: str | Path | None = None,
) -> tuple[Path, str]:
    """검증·발급에 쓸 영수증 경로와 그 범위(scope)를 정합니다.

    호출자가 경로를 명시하면 그 경로만 씁니다(시험·수동 복구용). 그 밖에는
    세션 파일을 우선하고, 세션 파일이 아직 없으면 마이그레이션을 위해 기존
    단일 파일을 봅니다.
    """
    if receipt_path is not None:
        return Path(receipt_path), "explicit"
    if handle:
        scoped = session_receipt_path(handle, receipt_dir)
        if scoped.exists() or not LEGACY_RECEIPT_PATH.exists():
            return scoped, "session"
        return LEGACY_RECEIPT_PATH, "legacy"
    return LEGACY_RECEIPT_PATH, "legacy"


def _run_cmd(cmd: list[str], timeout: int = 15) -> tuple[int, str, str]:
    """subprocess.run 래퍼로 (returncode, stdout, stderr) 를 반환합니다."""
    try:
        proc = subprocess.run(  # nosec B603 - 고정 인자 목록으로 호출합니다
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        return -1, stdout, stderr
    except FileNotFoundError as exc:
        return -2, "", f"실행 파일을 찾을 수 없음 ({cmd[0]}): {exc}"
    except Exception as exc:
        return -2, "", f"명령 실행 실패 ({' '.join(cmd)}): {exc}"


def get_canonical_skill_content(
    timeout: int = 15,
    orca_cmd: list[str] | None = None,
) -> tuple[str, str]:
    """Orca 정본 스킬 본문과 sha256 다이제스트를 취득합니다."""
    cmd = orca_cmd if orca_cmd is not None else ["orca", "skills", "get", "orchestration"]
    code, stdout, stderr = _run_cmd(cmd, timeout=timeout)
    if code != 0 or not stdout.strip():
        err = stderr.strip() or f"명령 종료 코드 {code}"
        raise RuntimeError(f"정본 스킬 조회 실패 ({' '.join(cmd)}): {err}")
    content = stdout
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return content, digest


def get_orca_app_version(
    timeout: int = 15,
    orca_cmd: list[str] | None = None,
) -> str:
    """Orca 런타임 상태에서 appVersion 을 취득합니다."""
    cmd = orca_cmd if orca_cmd is not None else ["orca", "status", "--json"]
    code, stdout, stderr = _run_cmd(cmd, timeout=timeout)
    if code != 0 or not stdout.strip():
        err = stderr.strip() or f"명령 종료 코드 {code}"
        raise RuntimeError(f"Orca 상태 조회 실패 ({' '.join(cmd)}): {err}")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Orca status JSON 파싱 실패: {exc}") from exc

    result = data.get("result", data)
    runtime = result.get("runtime", {}) if isinstance(result, dict) else {}
    app_version = runtime.get("appVersion") if isinstance(runtime, dict) else None
    if not app_version or not isinstance(app_version, str):
        raise RuntimeError(f"Orca status 에서 appVersion 을 찾을 수 없음: {stdout[:200]}")
    return app_version.strip()


def get_coordinator_handle(
    timeout: int = 15,
    orca_cmd: list[str] | None = None,
) -> str | None:
    """환경변수 또는 run-current 에서 코디네이터 터미널 핸들을 취득합니다."""
    env_handle = (
        os.environ.get("ORCA_TERMINAL_HANDLE")
        or os.environ.get("COORDINATOR_HANDLE")
        or os.environ.get("ORCA_HANDLE")
    )
    if env_handle and env_handle.strip():
        return env_handle.strip()

    cmd = orca_cmd if orca_cmd is not None else ["orca", "orchestration", "run-current", "--json"]
    code, stdout, _ = _run_cmd(cmd, timeout=timeout)
    if code == 0 and stdout.strip():
        with suppress(Exception):
            data = json.loads(stdout)
            result = data.get("result", data)
            run = result.get("run", result) if isinstance(result, dict) else {}
            handle = run.get("coordinator_handle") if isinstance(run, dict) else None
            if isinstance(handle, str) and handle.strip():
                return handle.strip()
    return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temp_path.replace(path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def issue_skill_receipt(
    receipt_path: Path | None = None,
    timeout: int = 15,
    orca_skill_cmd: list[str] | None = None,
    orca_status_cmd: list[str] | None = None,
    orca_run_cmd: list[str] | None = None,
    receipt_dir: Path | None = None,
) -> dict[str, Any]:
    """정본 스킬을 조회하여 표준출력으로 주입하고 영수증 파일을 발급합니다.

    본문 주입과 영수증 발급은 단일 원자적 동작으로 결합됩니다:
    - 정본 스킬 본문(~400줄)을 sys.stdout으로 성공적으로 완전히 방출한 경우에만
      영수증 파일(.orca/skill_receipts/<코디네이터 핸들>.json)이 발급됩니다.
    - 본문 조회 실패, 본문 비어있음, 표준출력 방출 실패 시에는 즉시 거부하며
      기존 잔류 영수증 파일이 있다면 즉시 삭제(unlink)합니다.
    - 영수증은 코디네이터 세션별로 나뉘어 저장됩니다. 다른 세션의 발급은
      이 세션 파일을 건드리지 않으므로 세션 간 덮어쓰기가 일어나지 않습니다.
    """
    target_path: Path | None = Path(receipt_path) if receipt_path is not None else None
    try:
        content, sha256_val = get_canonical_skill_content(timeout=timeout, orca_cmd=orca_skill_cmd)
        app_version = get_orca_app_version(timeout=timeout, orca_cmd=orca_status_cmd)
        coord_handle = get_coordinator_handle(timeout=timeout, orca_cmd=orca_run_cmd)

        # 경로 명시가 없으면 세션별 파일에 씁니다. 핸들을 모르면 기존 단일
        # 경로로 떨어지며, 그 경우에도 검증이 핸들을 대조합니다.
        if target_path is None:
            if coord_handle:
                target_path = session_receipt_path(coord_handle, receipt_dir)
            elif receipt_dir is not None:
                target_path = Path(receipt_dir) / "unspecified-session.json"
            else:
                target_path = DEFAULT_RECEIPT_PATH

        if not content.strip():
            raise RuntimeError("정본 스킬 본문이 비어 있습니다.")

        # 표준출력으로 정본 스킬 전문 방출 (우회 불가능한 단일 경로)
        sys.stdout.write(content)
        if not content.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()

        now_epoch = time.time()
        now_iso = datetime.now(UTC).isoformat()

        receipt_data = {
            "schema": RECEIPT_SCHEMA,
            "skill_name": "orchestration",
            "canonical_command": CANONICAL_COMMAND,
            "sha256": sha256_val,
            "app_version": app_version,
            "coordinator_handle": coord_handle,
            "issued_at": now_epoch,
            "issued_at_iso": now_iso,
            "content_bytes": len(content.encode("utf-8")),
            "content_chars": len(content),
            # 이 영수증이 어느 범위의 파일인지 남깁니다. 세션별 발급이면
            # coordinator_handle 과 파일 이름이 일치합니다.
            "receipt_scope": "explicit" if receipt_path is not None else "session",
        }

        _write_json_atomic(target_path, receipt_data)
        return {
            "ok": True,
            "receipt": receipt_data,
            "path": str(target_path),
            "reason": "정본 스킬 주입 및 영수증 발급 완료",
            "content_chars": len(content),
        }
    except Exception as exc:
        # 실패 시 잔류 영수증 제거 (fail-closed 보장). 다른 세션 파일은 지우지 않습니다.
        with suppress(Exception):
            if target_path is not None and target_path.exists():
                target_path.unlink(missing_ok=True)
        return {
            "ok": False,
            "error": "receipt_issue_failed",
            "reason": f"정본 스킬 영수증 발급 실패: {exc}",
            "fix_command": RESOLUTION_COMMAND,
        }


def verify_skill_receipt(
    receipt_path: Path | None = None,
    timeout: int = 15,
    orca_skill_cmd: list[str] | None = None,
    orca_status_cmd: list[str] | None = None,
    orca_run_cmd: list[str] | None = None,
    current_handle: str | None = None,
    receipt_dir: Path | None = None,
) -> dict[str, Any]:
    """정본 스킬 영수증의 유효성을 실시간 조회와 대조하여 fail-closed 로 검증합니다.

    경로를 명시하지 않으면 현재 코디네이터 세션의 영수증 파일을 봅니다. 세션 파일이
    아직 없고 기존 단일 파일만 있으면 마이그레이션을 위해 그 파일을 읽지만, 핸들이
    다른 영수증은 거부하므로 다른 세션의 발급으로 이 세션 검증이 통과하지 않습니다.
    """
    active_handle = (current_handle or "").strip()
    if not active_handle:
        with suppress(Exception):
            active_handle = (
                get_coordinator_handle(timeout=timeout, orca_cmd=orca_run_cmd) or ""
            ).strip()

    target_path, receipt_scope = resolve_receipt_path(receipt_path, active_handle, receipt_dir)
    if not target_path.exists():
        hint = (
            "세션별 영수증이 없습니다. 이 세션에서 정본 스킬을 재독하십시오."
            if receipt_scope == "session"
            else ""
        )
        return {
            "ok": False,
            "error": "receipt_missing",
            "reason": f"정본 스킬 영수증 파일이 없습니다 ({target_path}) {hint}".strip(),
            "receipt_path": str(target_path),
            "receipt_scope": receipt_scope,
            "fix_command": RESOLUTION_COMMAND,
        }

    try:
        text = target_path.read_text(encoding="utf-8")
        receipt = json.loads(text)
    except Exception as exc:
        return {
            "ok": False,
            "error": "receipt_corrupt",
            "reason": f"정본 스킬 영수증 파싱 실패 또는 손상: {exc}",
            "fix_command": RESOLUTION_COMMAND,
        }

    if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA:
        return {
            "ok": False,
            "error": "receipt_invalid_schema",
            "reason": f"정본 스킬 영수증 스키마 위반 ({receipt.get('schema')})",
            "fix_command": RESOLUTION_COMMAND,
        }

    # 1. appVersion 실시간 대조
    try:
        curr_version = get_orca_app_version(timeout=timeout, orca_cmd=orca_status_cmd)
    except Exception as exc:
        return {
            "ok": False,
            "error": "app_version_probe_failed",
            "reason": f"Orca 앱 버전 실시간 확인 실패: {exc}",
            "fix_command": RESOLUTION_COMMAND,
        }

    if receipt.get("app_version") != curr_version:
        return {
            "ok": False,
            "error": "app_version_mismatch",
            "reason": (
                f"Orca 앱 버전 불일치 (영수증: {receipt.get('app_version')} vs 실시간: {curr_version}). "
                "Orca 버전 변경 후 정본 스킬을 재독하지 않았습니다."
            ),
            "fix_command": RESOLUTION_COMMAND,
        }

    # 2. 정본 내용 SHA-256 실시간 대조
    try:
        _, curr_sha256 = get_canonical_skill_content(timeout=timeout, orca_cmd=orca_skill_cmd)
    except Exception as exc:
        return {
            "ok": False,
            "error": "canonical_skill_probe_failed",
            "reason": f"정본 스킬 실시간 조회 실패: {exc}",
            "fix_command": RESOLUTION_COMMAND,
        }

    if receipt.get("sha256") != curr_sha256:
        return {
            "ok": False,
            "error": "sha256_mismatch",
            "reason": (
                f"정본 스킬 SHA-256 불일치 (영수증: {receipt.get('sha256')} vs 실시간: {curr_sha256}). "
                "정본 스킬 내용이 갱신되었습니다. 최신 지침을 재독하십시오."
            ),
            "fix_command": RESOLUTION_COMMAND,
        }

    # 3. 코디네이터 터미널 핸들 대조 (가능한 경우)
    receipt_handle = receipt.get("coordinator_handle")
    active_handle = active_handle or get_coordinator_handle(timeout=timeout, orca_cmd=orca_run_cmd)

    handle_check_status = "skipped_unprobed"
    if active_handle and receipt_handle:
        if active_handle != receipt_handle:
            return {
                "ok": False,
                "error": "coordinator_handle_mismatch",
                "reason": (
                    f"코디네이터 핸들 불일치 (영수증: {receipt_handle} vs 현재: {active_handle}). "
                    "다른 세션에서 발급된 영수증 재사용 거부."
                ),
                "fix_command": RESOLUTION_COMMAND,
            }
        handle_check_status = "verified"

    return {
        "ok": True,
        "reason": "정본 스킬 영수증 유효 (appVersion, sha256 일치)",
        "receipt": receipt,
        "coordinator_handle_check": handle_check_status,
        "receipt_path": str(target_path),
        "receipt_scope": receipt_scope,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Orca 정본 스킬 영수증 관리")
    sub = parser.add_subparsers(dest="command", required=True)

    iss = sub.add_parser("issue", help="Orca 정본 스킬 영수증 발급 (정본 본문을 표준출력으로 주입)")
    iss.add_argument(
        "--receipt-path",
        type=Path,
        default=None,
        help="영수증 저장 경로 (미지정 시 세션별 .orca/skill_receipts/<핸들>.json)",
    )
    iss.add_argument(
        "--receipt-dir",
        type=Path,
        default=None,
        help="세션별 영수증 디렉터리 (기본: .orca/skill_receipts)",
    )
    iss.add_argument("--timeout", type=int, default=15, help="타임아웃(초)")

    ver = sub.add_parser("verify", help="Orca 정본 스킬 영수증 실시간 검증")
    ver.add_argument(
        "--receipt-path",
        type=Path,
        default=None,
        help="영수증 경로 (미지정 시 현재 세션 파일, 없으면 기존 단일 파일)",
    )
    ver.add_argument(
        "--receipt-dir",
        type=Path,
        default=None,
        help="세션별 영수증 디렉터리 (기본: .orca/skill_receipts)",
    )
    ver.add_argument("--timeout", type=int, default=15, help="타임아웃(초)")
    ver.add_argument("--json", action="store_true", help="JSON 출력")

    args = parser.parse_args(argv)

    if args.command == "issue":
        res = issue_skill_receipt(
            receipt_path=args.receipt_path,
            timeout=args.timeout,
            receipt_dir=args.receipt_dir,
        )
        if res["ok"]:
            r = res["receipt"]
            sys.stderr.write(
                f"[정본 영수증 발급 완료] sha256: {r['sha256'][:8]}..., "
                f"appVersion: {r['app_version']}, 세션: {r['coordinator_handle'] or '미지정'}\n"
            )
        else:
            sys.stderr.write(f"오류: {res['reason']}\n")
            sys.stderr.write(f"해소 명령: {res['fix_command']}\n")
        return 0 if res["ok"] else 1

    if args.command == "verify":
        res = verify_skill_receipt(
            receipt_path=args.receipt_path,
            timeout=args.timeout,
            receipt_dir=args.receipt_dir,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if res["ok"]:
                print(f"[정본 영수증 검증 통과] {res['reason']}")
            else:
                sys.stderr.write(f"오류: {res['reason']}\n")
                sys.stderr.write(f"해소 명령: {res['fix_command']}\n")
        return 0 if res["ok"] else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
