"""실행 중인 app·worker 컨테이너에 구워진 코드가 저장소 HEAD 와 같은지 확인합니다.

docker-compose.yml 은 src, data, ml_registry, chroma_db 만 바인드 마운트하므로
scripts 와 이미지에 COPY 된 나머지 파일과 의존성 파일은 이미지 빌드 시점에
고정됩니다. 이 도구는 컨테이너마다 한 번씩만 도커 명령을 실행해 /app 의 파일
해시를 모으고, git HEAD 의 blob 해시와 비교합니다. 종료 코드는 0 일치,
1 불일치, 2 확인 불가입니다.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess  # nosec B404 - 고정 인자 목록으로 읽기 전용 조회만 실행합니다
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

EXIT_MATCH = 0
EXIT_MISMATCH = 1
EXIT_UNVERIFIABLE = 2
DEFAULT_TIMEOUT_SECONDS = 30.0
CONTAINERS = ("app", "worker")
MOUNTED_PREFIXES = ("src/", "ml_registry/", "data/", "chroma_db/")
FIX_COMMANDS = (
    "docker compose build app worker",
    "docker compose up -d --no-deps app worker",
)
REASON_LABELS = {
    "content_differs": "내용이 저장소 HEAD 와 다릅니다",
    "missing_in_container": "컨테이너에 없습니다(저장소에 새로 추가됨)",
    "extra_in_container": "컨테이너에만 있습니다(저장소에서 삭제됨)",
}
REFERENCE_ONLY_DIRS = ("ops/", ".github/")
REFERENCE_ONLY_FILES = (".gitignore", ".ignore", ".env.example")

# 컨테이너 안에서 한 번 실행해 바인드 마운트를 뺀 /app 전체 파일의
# git blob sha1(저장소 HEAD blob 해시와 같은 형식)을 모읍니다.
CONTAINER_HASH_SCRIPT = """
import hashlib
import json
import os

SKIP_TOP = {"src", "ml_registry", "data", "chroma_db"}
out = {}
for root, dirs, files in os.walk("/app"):
    rel_root = os.path.relpath(root, "/app")
    if rel_root == ".":
        dirs[:] = [name for name in dirs if name not in SKIP_TOP]
    elif rel_root.split(os.sep)[0] in SKIP_TOP:
        dirs[:] = []
        continue
    for name in files:
        path = os.path.join(root, name)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        rel = os.path.relpath(path, "/app").replace(os.sep, "/")
        size = os.path.getsize(path)
        digest = hashlib.sha1(f"blob {size}\\0".encode("ascii"))
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        out[rel] = digest.hexdigest()
print(json.dumps(out, sort_keys=True))
""".strip()

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


class CheckUnavailable(RuntimeError):
    """저장소 기준 파일 목록을 얻지 못해 비교 자체가 불가능합니다."""


def _run_subprocess(
    argv: Sequence[str], *, cwd: Path, timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 - 고정 인자 목록으로 읽기 전용 조회만 합니다
        list(argv),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def parse_dockerignore_patterns(text: str) -> list[str]:
    patterns: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        patterns.append(line)
    return patterns


def _pattern_matches(rel_path: str, pattern: str) -> bool:
    pat = pattern.strip().lstrip("/")
    directory_only = pat.endswith("/")
    pat = pat.rstrip("/")
    if not pat:
        return False
    if "/" in pat:
        if directory_only:
            return rel_path == pat or rel_path.startswith(pat + "/")
        return fnmatch.fnmatch(rel_path, pat)
    segments = rel_path.split("/")
    if directory_only:
        return pat in segments
    return any(fnmatch.fnmatch(segment, pat) for segment in segments)


def is_dockerignored(rel_path: str, patterns: Sequence[str]) -> bool:
    ignored = False
    for raw in patterns:
        negated = raw.startswith("!")
        pattern = raw[1:] if negated else raw
        if _pattern_matches(rel_path, pattern):
            ignored = not negated
    return ignored


def _scripts_module_paths(dotted: str) -> set[str]:
    base = "scripts/" + dotted.replace(".", "/")
    return {f"{base}.py", f"{base}/__init__.py"}


def scripts_modules_imported_by_src(repo: Path) -> set[str]:
    modules: set[str] = set()
    src = repo / "src"
    if not src.is_dir():
        return modules
    for path in src.rglob("*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for raw_line in text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            match = re.match(r"from\s+scripts\s+import\s+(.+)$", line)
            if match:
                for item in match.group(1).strip("()").split(","):
                    name = item.strip().split(" as ")[0].strip().split(" ")[0]
                    if name and name != "*":
                        modules.update(_scripts_module_paths(name))
                continue
            match = re.match(r"from\s+scripts\.([A-Za-z0-9_.]+)\s+import\b", line)
            if match:
                modules.update(_scripts_module_paths(match.group(1)))
                continue
            match = re.match(r"import\s+scripts\.([A-Za-z0-9_.]+)", line)
            if match:
                modules.update(_scripts_module_paths(match.group(1)))
            for dynamic in re.finditer(
                r"import_module\s*\(\s*['\"]scripts\.([A-Za-z0-9_.]+)['\"]", line
            ):
                modules.update(_scripts_module_paths(dynamic.group(1)))
    return modules


def is_reference_only(rel_path: str) -> bool:
    """실행에 영향이 없는 참고 파일인지 판별합니다."""
    path = rel_path.strip("/")
    if path.startswith(REFERENCE_ONLY_DIRS):
        return True
    name = path.rsplit("/", 1)[-1]
    if name in REFERENCE_ONLY_FILES:
        return True
    if fnmatch.fnmatch(name, "*.md"):
        return True
    return fnmatch.fnmatch(name, "docker-compose*.yml")


def _difference_order(item: Mapping[str, Any]) -> tuple[int, str, str, str]:
    path = str(item.get("path") or "")
    if item.get("severity") == "imported_by_src":
        group = 0
    elif path.startswith("scripts/"):
        group = 1
    elif path in {"pyproject.toml", "uv.lock", "Dockerfile"}:
        group = 2
    elif path.startswith(("config/", "migrations/")):
        group = 3
    else:
        group = 4
    return (
        group,
        path,
        str(item.get("service") or ""),
        str(item.get("reason") or ""),
    )


def head_blob_hashes(
    repo: Path,
    runner: CommandRunner,
    timeout: float,
) -> dict[str, str]:
    try:
        proc = runner(
            ["git", "-C", str(repo), "ls-tree", "-r", "-z", "HEAD"],
            cwd=repo,
            timeout=max(timeout, 0.1),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckUnavailable(f"git HEAD 조회 불가: {exc}") from exc
    if proc.returncode != 0:
        detail = _last_line(proc.stderr or proc.stdout or "")
        raise CheckUnavailable(f"git HEAD 조회 실패: {detail or '알 수 없음'}")
    hashes: dict[str, str] = {}
    for record in (proc.stdout or "").split("\0"):
        if not record:
            continue
        meta, sep, path = record.partition("\t")
        parts = meta.split()
        if not sep or len(parts) < 3 or parts[1] != "blob":
            continue
        hashes[path] = parts[2]
    return hashes


def _last_line(text: str, limit: int = 160) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    return lines[-1][:limit]


def _container_hashes(
    repo: Path,
    service: str,
    runner: CommandRunner,
    timeout: float,
) -> tuple[dict[str, str] | None, str | None]:
    argv = [
        "docker",
        "compose",
        "-f",
        str(repo / "docker-compose.yml"),
        "exec",
        "-T",
        service,
        "python3",
        "-c",
        CONTAINER_HASH_SCRIPT,
    ]
    try:
        proc = runner(argv, cwd=repo, timeout=max(timeout, 0.1))
    except FileNotFoundError:
        return None, "docker 명령을 찾을 수 없습니다"
    except subprocess.TimeoutExpired:
        return None, f"{service} 컨테이너 해시 수집 시간 초과"
    except OSError as exc:
        return None, f"docker 실행 실패: {exc}"
    if proc.returncode != 0:
        detail = _last_line(proc.stderr or proc.stdout or "")
        return None, f"{service} 컨테이너를 확인할 수 없습니다: {detail or '실행 실패'}"
    try:
        parsed = json.loads(proc.stdout or "")
    except json.JSONDecodeError:
        return None, f"{service} 컨테이너 해시 출력을 해석하지 못했습니다"
    if not isinstance(parsed, Mapping):
        return None, f"{service} 컨테이너 해시 출력 형식이 잘못되었습니다"
    return {str(key): str(value) for key, value in parsed.items()}, None


def _summary(
    differences: list[dict[str, Any]],
    unavailable: list[str],
    reference_count: int = 0,
) -> str:
    if differences:
        sample = ", ".join(
            f"{item['service']}:{item['path']}({item['reason']})" for item in differences[:5]
        )
        extra = f" 외 {len(differences) - 5}건" if len(differences) > 5 else ""
        base = f"컨테이너 코드 불일치 {len(differences)}건: {sample}{extra}"
        if reference_count:
            base += f" · 참고(실행 영향 없음) {reference_count}건"
        if unavailable:
            base += f" · 확인 불가: {'; '.join(unavailable)}"
        return base
    if unavailable:
        return f"컨테이너 코드 확인 불가: {'; '.join(unavailable)}"
    if reference_count:
        return (
            "실행 영향 파일은 저장소 HEAD 와 일치합니다. "
            f"참고: 실행 영향 없는 파일 {reference_count}건 다름"
        )
    return "app, worker 컨테이너의 구워진 코드가 저장소 HEAD 와 일치합니다."


def check_container_code(
    repo: Path | str = ".",
    *,
    runner: CommandRunner | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    repo_path = Path(repo).resolve()
    run = runner or _run_subprocess
    started = time.monotonic()

    def remaining() -> float:
        return timeout - (time.monotonic() - started)

    try:
        head = head_blob_hashes(repo_path, run, max(remaining(), 0.1))
    except CheckUnavailable as exc:
        unavailable = [str(exc)]
        return {
            "status": "unverifiable",
            "exit_code": EXIT_UNVERIFIABLE,
            "summary": _summary([], unavailable),
            "differences": [],
            "reference_differences": [],
            "reference_count": 0,
            "imported_by_src_mismatches": [],
            "unverifiable": unavailable,
            "fix_commands": [],
        }

    ignore_path = repo_path / ".dockerignore"
    patterns = (
        parse_dockerignore_patterns(ignore_path.read_text(encoding="utf-8"))
        if ignore_path.is_file()
        else []
    )
    expected = {
        path: blob
        for path, blob in head.items()
        if not path.startswith(MOUNTED_PREFIXES) and not is_dockerignored(path, patterns)
    }
    imported_modules = scripts_modules_imported_by_src(repo_path)

    all_differences: list[dict[str, Any]] = []
    unavailable: list[str] = []
    if not (repo_path / "docker-compose.yml").is_file():
        unavailable.append("docker-compose.yml 파일이 저장소에 없습니다")
    else:
        for service in CONTAINERS:
            if remaining() <= 0:
                unavailable.append(f"{service} 컨테이너 확인 시간 초과({timeout:g}초)")
                continue
            container, error = _container_hashes(repo_path, service, run, remaining())
            if error or container is None:
                unavailable.append(error or f"{service} 컨테이너 확인 불가")
                continue
            visible = {
                path: blob
                for path, blob in container.items()
                if not is_dockerignored(path, patterns)
            }
            for path, expected_blob in expected.items():
                if path not in visible:
                    reason = "missing_in_container"
                elif visible[path] != expected_blob:
                    reason = "content_differs"
                else:
                    continue
                all_differences.append(
                    {
                        "service": service,
                        "path": path,
                        "reason": reason,
                        "severity": ("imported_by_src" if path in imported_modules else "normal"),
                        "reference_only": is_reference_only(path),
                    }
                )
            for path in sorted(visible):
                if not path.startswith("scripts/") or path in expected:
                    continue
                all_differences.append(
                    {
                        "service": service,
                        "path": path,
                        "reason": "extra_in_container",
                        "severity": ("imported_by_src" if path in imported_modules else "normal"),
                        "reference_only": is_reference_only(path),
                    }
                )

    differences = [item for item in all_differences if not item["reference_only"]]
    reference_differences = [item for item in all_differences if item["reference_only"]]
    differences.sort(key=_difference_order)
    reference_differences.sort(key=lambda item: (item["path"], item["service"], item["reason"]))
    reference_count = len(reference_differences)
    imported_mismatches = [item for item in differences if item["severity"] == "imported_by_src"]
    if differences:
        status = "mismatch"
        exit_code = EXIT_MISMATCH
    elif unavailable:
        status = "unverifiable"
        exit_code = EXIT_UNVERIFIABLE
    else:
        status = "match"
        exit_code = EXIT_MATCH
    return {
        "status": status,
        "exit_code": exit_code,
        "summary": _summary(differences, unavailable, reference_count),
        "differences": differences,
        "reference_differences": reference_differences,
        "reference_count": reference_count,
        "imported_by_src_mismatches": imported_mismatches,
        "unverifiable": unavailable,
        "fix_commands": list(FIX_COMMANDS) if differences else [],
    }


def format_output(result: Mapping[str, Any]) -> list[str]:
    status = str(result.get("status") or "")
    if status == "match":
        return [f"OK 일치: {result.get('summary')}"]
    if status == "unverifiable":
        return [f"UNVERIFIABLE 확인 불가: {result.get('summary')}"]
    lines = [f"MISMATCH 불일치: {result.get('summary')}"]
    for item in result.get("differences") or []:
        reason = str(item.get("reason") or "")
        label = REASON_LABELS.get(reason, reason)
        suffix = (
            " [심각: src 가 직접 import 하는 scripts 모듈]"
            if (item.get("severity") == "imported_by_src")
            else ""
        )
        lines.append(f"- {item.get('service')} {item.get('path')}: {label}{suffix}")
    imported = list(result.get("imported_by_src_mismatches") or [])
    if imported:
        names = ", ".join(f"{item.get('service')}:{item.get('path')}" for item in imported[:10])
        lines.append(f"심각: src 가 직접 import 하는 scripts 모듈이 다릅니다: {names}")
    unavailable = list(result.get("unverifiable") or [])
    if unavailable:
        lines.append(f"확인 불가: {'; '.join(str(item) for item in unavailable)}")
    commands = list(result.get("fix_commands") or [])
    if commands:
        lines.append("해결 명령:")
        lines.extend(f"  {command}" for command in commands)
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="실행 중인 app·worker 컨테이너의 구워진 코드가 저장소 HEAD 와 같은지 확인합니다."
    )
    parser.add_argument("--repo", default=".", help="저장소 경로 (기본: 현재 디렉터리)")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="컨테이너 확인 전체 제한 시간(초)",
    )
    parser.add_argument("--json", action="store_true", help="결과를 JSON 으로 출력합니다")
    args = parser.parse_args(argv)
    result = check_container_code(Path(args.repo), timeout=args.timeout)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        for line in format_output(result):
            print(line)
    return int(result["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
