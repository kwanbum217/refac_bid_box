#!/usr/bin/env python3
"""시스템 기능 점검표 주간 launchd plist 를 절대 경로로 채워 설치합니다."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess  # nosec B404
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.refacbidbox.system-checklist"
DEFAULT_TEMPLATE = ROOT / "ops" / "launchd" / f"{LABEL}.plist"
DEFAULT_DESTINATION = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _find_uv(explicit: str | None) -> Path | None:
    if explicit:
        candidate = Path(explicit).expanduser()
        return candidate.resolve() if candidate.is_file() else None
    found = shutil.which("uv")
    candidates = [Path(found)] if found else []
    candidates.append(Path.home() / ".local" / "bin" / "uv")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.absolute()
    return None


def _filled_plist(template: Path, repo: Path, uv: Path) -> str:
    text = template.read_text(encoding="utf-8")
    text = text.replace("__UV__", str(uv))
    text = text.replace("__REPO_ROOT__", str(repo))
    if "__UV__" in text or "__REPO_ROOT__" in text or "<string>.</string>" in text:
        raise ValueError("plist 에 채우지 못한 경로 표식이 남아 있습니다.")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="시스템 기능 점검표 주간 launchd 작업을 절대 경로로 채워 설치합니다."
    )
    parser.add_argument("--repo", default=str(Path.cwd()), help="저장소 절대 경로 기준")
    parser.add_argument(
        "--template",
        default=str(DEFAULT_TEMPLATE),
        help="치환 표식이 있는 plist 템플릿 경로",
    )
    parser.add_argument(
        "--destination",
        default=str(DEFAULT_DESTINATION),
        help="설치할 LaunchAgents plist 경로",
    )
    parser.add_argument("--uv", default=None, help="uv 실행 파일 경로 (기본: PATH 탐색)")
    parser.add_argument(
        "--dry-run",
        "--print-only",
        dest="dry_run",
        action="store_true",
        help="launchctl 을 부르지 않고 채운 plist 만 출력합니다",
    )
    args = parser.parse_args(argv)

    repo = Path(args.repo).expanduser().resolve()
    template = Path(args.template).expanduser()
    if not template.is_file():
        print(f"plist 템플릿이 없습니다: {template}", file=sys.stderr)
        return 1
    uv = _find_uv(args.uv)
    if uv is None:
        print("uv 실행 파일을 찾지 못했습니다. --uv 로 절대 경로를 지정하세요.", file=sys.stderr)
        return 1
    try:
        filled = _filled_plist(template, repo, uv)
    except (OSError, ValueError) as exc:
        print(f"plist 를 채우지 못했습니다: {exc}", file=sys.stderr)
        return 1

    log_dir = repo / ".cache" / "system_checklist"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"로그 폴더를 만들지 못했습니다: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        sys.stdout.write(filled)
        return 0

    destination = Path(args.destination).expanduser()
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(filled, encoding="utf-8")
    except OSError as exc:
        print(f"plist 설치에 실패했습니다: {exc}", file=sys.stderr)
        return 1

    uid = os.getuid() if hasattr(os, "getuid") else 0
    service = f"gui/{uid}/{LABEL}"
    domain = f"gui/{uid}"
    subprocess.run(  # nosec B603, B607
        ["launchctl", "bootout", service],
        capture_output=True,
        text=True,
        check=False,
    )
    proc = subprocess.run(  # nosec B603, B607
        ["launchctl", "bootstrap", domain, str(destination)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        print(
            f"launchctl bootstrap 실패(종료 코드 {proc.returncode})"
            + (f": {detail}" if detail else ""),
            file=sys.stderr,
        )
        return proc.returncode
    print(f"설치 완료: {destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
