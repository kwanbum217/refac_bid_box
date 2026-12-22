#!/usr/bin/env python3
"""문서 인라인 코드가 가리키는 파일, make 대상, 환경변수, compose 서비스를 실제 저장소와 대조한다."""

from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404 - git check-ignore 확인용 고정 명령 실행
import sys
from pathlib import Path

import yaml

DOC_FILES = ("README.md", "AGENTS.md", "SKILLS.md")
DOC_DIRS = ("docs/ops", "docs/design", "docs/context", ".agents/skills")

PATH_PREFIXES = (
    "scripts",
    "src",
    "tests",
    "docs",
    "config",
    "frontend",
    "ops",
    "deploy",
    "docker",
    "migrations",
    "artifacts",
    "benchmarks",
    "ml_registry",
    "data",
    ".agents",
    ".orca",
)
PATH_RE = re.compile(
    r"(?<![\w./-])(?:\./)?(?:"
    + "|".join(re.escape(prefix) for prefix in PATH_PREFIXES)
    + r")/[^\s`'\"(),;|]+"
)
PATH_PLACEHOLDER_RE = re.compile(r"[<>{}*?~$|\[\]…%]|YYYY|MMDD|\.\.")
EXAMPLE_BASENAMES = {"x.py", "x.md", "file", "foo.py", "foo.md", "bar.py", "bar.md"}
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
IGNORE_MARKER = "command-reality-ignore"

MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*):(?![:=])", re.MULTILINE)
MAKE_COMMAND_RE = re.compile(r"(?<![\w-])make\s+([^`;|&\n]+)")
MAKE_VALUE_OPTS = {
    "-C",
    "--directory",
    "-f",
    "--file",
    "--makefile",
    "-I",
    "--include-dir",
    "-j",
    "--jobs",
    "-l",
    "--load-average",
    "-o",
    "--old-file",
    "-W",
    "--what-if",
}

COMPOSE_SUBCOMMANDS = {
    "up",
    "down",
    "start",
    "stop",
    "restart",
    "logs",
    "ps",
    "exec",
    "run",
    "pull",
    "build",
    "rm",
    "kill",
    "wait",
    "scale",
    "top",
    "port",
    "cp",
    "config",
    "version",
    "create",
    "images",
    "events",
    "pause",
    "unpause",
}
COMPOSE_SERVICE_SUBCOMMANDS = {
    "up",
    "down",
    "start",
    "stop",
    "restart",
    "logs",
    "ps",
    "exec",
    "run",
    "pull",
    "build",
    "rm",
    "kill",
    "wait",
    "scale",
    "top",
    "port",
    "cp",
    "create",
    "pause",
    "unpause",
}
COMPOSE_VALUE_OPTS = {
    "-f",
    "--file",
    "-p",
    "--project-name",
    "--env-file",
    "--project-directory",
    "--profile",
    "--ansi",
    "--progress",
    "--parallel",
    "--tail",
    "--since",
    "--until",
    "--format",
    "--filter",
    "-e",
    "--env",
    "--name",
    "--entrypoint",
    "-u",
    "--user",
    "-w",
    "--workdir",
    "--scale",
    "--timeout",
    "-t",
    "--signal",
    "--index",
    "--interval",
    "--lines",
    "--log-opt",
}

ENV_EXTRACT_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{2,})=(?!=)([^\s`]*)")
ENV_BRACE_RE = re.compile(r"\$\{([A-Z][A-Z0-9_]+)")
ENV_EXPORT_RE = re.compile(r"\b(?:export|unset)\s+([A-Z][A-Z0-9_]+)")
ENV_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]{2,})(?![A-Za-z0-9_])")
ENV_CONTEXT_RE = re.compile(
    r"환경\s*변수|환경변수|\.env\b|\benv\b|environment\s+variable|process\.env", re.IGNORECASE
)
GENERIC_ENV_PLACEHOLDERS = {"FOO", "BAR", "BAZ", "VAR", "NAME", "VALUE", "TEST", "EXAMPLE"}
EXTERNAL_ENV_EXACT = {
    "HOME",
    "LANG",
    "PATH",
    "PWD",
    "SHELL",
    "TERM",
    "TZ",
    "USER",
    "CI",
    "COLUMNS",
    "LINES",
    "TMPDIR",
    "VIRTUAL_ENV",
    "MYSQL_PWD",
    "MYSQL_TEST_URL",
}
EXTERNAL_ENV_PREFIXES = (
    "ORCA_",
    "CLINE_",
    "HARNESS_",
    "GITHUB_",
    "GIT_",
    "PYTHON",
    "PYTEST_",
    "UV_",
    "PIP_",
    "NODE_",
    "NPM_",
    "DOCKER_",
    "OPENCODE_",
    "CEREBRAS_",
    "KIMI_",
    "LC_",
)

CODE_SCAN_DIRS = (
    "src",
    "scripts",
    "tests",
    "config",
    "docker",
    "frontend/src",
    ".github/workflows",
)
CODE_SCAN_FILES = ("Makefile", "pyproject.toml", "opencode.json", ".env.example")
CODE_EXTS = {
    ".py",
    ".sh",
    ".yml",
    ".yaml",
    ".json",
    ".toml",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".txt",
    ".ini",
}


def _iter_docs(root: Path) -> list[Path]:
    docs: set[Path] = set()
    for name in DOC_FILES:
        candidate = root / name
        if candidate.is_file():
            docs.add(candidate)
    for directory in DOC_DIRS:
        base = root / directory
        if base.is_dir():
            docs.update(path for path in base.rglob("*.md") if path.is_file())
    return sorted(docs, key=lambda path: path.relative_to(root).as_posix())


def _load_make_targets(root: Path) -> set[str]:
    makefile = root / "Makefile"
    if not makefile.is_file():
        return set()
    text = makefile.read_text(encoding="utf-8", errors="replace")
    return set(MAKE_TARGET_RE.findall(text))


def _load_yaml(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except yaml.YAMLError:
        return None


def _load_compose_services(root: Path) -> dict[str, set[str]]:
    services: dict[str, set[str]] = {}
    compose_files = sorted(
        set(root.glob("docker-compose*.yml")) | set(root.glob("docker-compose*.yaml"))
    )
    for path in compose_files:
        data = _load_yaml(path)
        if not isinstance(data, dict):
            continue
        raw_services = data.get("services")
        if isinstance(raw_services, dict):
            services[path.name] = set(raw_services)
    return services


def _code_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in CODE_SCAN_FILES:
        path = root / name
        if path.is_file():
            files.append(path)
    files.extend(root.glob("docker-compose*.yml"))
    files.extend(root.glob("docker-compose*.yaml"))
    for directory in CODE_SCAN_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.name == "doc_reality_baseline.json":
                continue
            if path.suffix in CODE_EXTS:
                files.append(path)
    return files


def _load_known_symbols(root: Path) -> set[str]:
    known: set[str] = set()
    for path in _code_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        known.update(re.findall(r"\b[A-Z][A-Z0-9_]{2,}\b", text))
        known.update(
            re.findall(
                r"(?:getenv|environ(?:\.get)?)\s*\(?\s*\[?\s*['\"]([A-Z][A-Z0-9_]+)['\"]",
                text,
            )
        )
        if "BaseSettings" in text:
            known.update(re.findall(r"^\s+([A-Z][A-Z0-9_]+)\s*:", text, re.MULTILINE))
    return known


def _normalize_path_token(raw: str) -> str:
    token = raw
    if token.startswith("./"):
        token = token[2:]
    token = token.rstrip(".,;:)")
    token = token.split("#", 1)[0]
    if "::" in token:
        token = token.split("::", 1)[0]
    token = re.sub(r":\d+(?:-\d+)?$", "", token)
    token = re.sub(r":[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$", "", token)
    return token


def _path_exists(root: Path, target: str) -> bool:
    if (root / target.rstrip("/")).exists():
        return True
    parts = [part for part in target.strip("/").split("/") if part]
    if len(parts) > 1 and all((root / part).exists() for part in parts):
        return True
    name = Path(target).name
    if "." in name:
        module = name.split(".", 1)[0]
        parent = target[: -len(name)]
        for suffix in (".py", ".ts", ".tsx", ".js"):
            if (root / f"{parent}{module}{suffix}").exists():
                return True
    return False


def _git_ignored_paths(root: Path, paths: set[str]) -> set[str]:
    if not paths:
        return set()
    inputs: list[str] = []
    for path in sorted(paths):
        inputs.append(path)
        if not path.endswith("/"):
            inputs.append(path + "/")
    try:
        proc = subprocess.run(  # nosec B603 B607 - 쉘 없이 고정 git 명령만 실행
            ["git", "-C", str(root), "check-ignore", "--stdin"],
            input="\n".join(inputs) + "\n",
            text=True,
            capture_output=True,
            check=False,
        )
    except OSError:
        return set()
    if proc.returncode not in (0, 1):
        return set()
    ignored: set[str] = set()
    for line in proc.stdout.splitlines():
        value = line.strip()
        if value:
            ignored.add(value.rstrip("/"))
    return ignored


def _compose_refs(code: str) -> list[tuple[str, str, list[str]]]:
    refs: list[tuple[str, str, list[str]]] = []
    for segment in re.split(r"&&|\|\||;|\|", code):
        match = re.search(r"docker(?:-| )compose\b(.*)$", segment)
        if not match:
            continue
        tokens = match.group(1).split()
        compose_file = "docker-compose.yml"
        index = 0
        subcommand: str | None = None
        while index < len(tokens):
            token = tokens[index].strip("`'\"(),")
            if token in ("-f", "--file") and index + 1 < len(tokens):
                compose_file = Path(tokens[index + 1].strip("`'\"(),")).name
                index += 2
                continue
            if token.startswith("--file="):
                compose_file = Path(token.split("=", 1)[1].strip("`'\"(),")).name
                index += 1
                continue
            if token in COMPOSE_VALUE_OPTS:
                index += 2
                continue
            if token.startswith("-"):
                index += 1
                continue
            if token in COMPOSE_SUBCOMMANDS:
                subcommand = token
                index += 1
                break
            break
        if subcommand not in COMPOSE_SERVICE_SUBCOMMANDS:
            continue
        services: list[str] = []
        while index < len(tokens):
            token = tokens[index].strip("`'\"(),")
            if not token:
                index += 1
                continue
            if token in COMPOSE_VALUE_OPTS:
                index += 2
                continue
            if token.startswith("-"):
                index += 1
                continue
            if any(ch in token for ch in "<>{}*$=…"):
                index += 1
                continue
            token = token.rstrip(".,;:)")
            if not re.fullmatch(r"[a-z][a-z0-9_-]*", token):
                break
            services.append(token)
            if subcommand in ("exec", "run"):
                break
            index += 1
        refs.append((compose_file, subcommand, services))
    return refs


def _is_known_env(name: str, known_symbols: set[str]) -> bool:
    if name in GENERIC_ENV_PLACEHOLDERS:
        return True
    if name in known_symbols or name in EXTERNAL_ENV_EXACT:
        return True
    return any(name.startswith(prefix) for prefix in EXTERNAL_ENV_PREFIXES)


def _scan_docs(
    root: Path,
    docs: list[Path],
    make_targets: set[str],
    compose_services: dict[str, set[str]],
    known_symbols: set[str],
) -> list[dict[str, object]]:
    findings: list[dict[str, object]] = []
    seen: set[tuple[str, str, int, str]] = set()

    def add(category: str, rel_file: str, line_no: int, target: str, detail: str) -> None:
        key = (category, rel_file, line_no, target)
        if key in seen:
            return
        seen.add(key)
        findings.append(
            {
                "category": category,
                "file": rel_file,
                "line": line_no,
                "target": target,
                "detail": detail,
            }
        )

    for doc in docs:
        rel_file = doc.relative_to(root).as_posix()
        lines = doc.read_text(encoding="utf-8", errors="replace").splitlines()
        fence: str | None = None
        for line_no, line in enumerate(lines, 1):
            stripped = line.lstrip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                marker = stripped[:3]
                if fence is None:
                    fence = marker
                elif stripped.startswith(fence):
                    fence = None
                continue
            if fence is not None:
                continue
            previous = lines[line_no - 2] if line_no >= 2 else ""
            if IGNORE_MARKER in line or IGNORE_MARKER in previous:
                continue
            env_doc = doc.name == "environment_variables.md"
            for code in INLINE_CODE_RE.findall(line):
                for match in PATH_RE.finditer(code):
                    target = _normalize_path_token(match.group(0))
                    if not target or PATH_PLACEHOLDER_RE.search(target):
                        continue
                    if Path(target.rstrip("/")).name in EXAMPLE_BASENAMES:
                        continue
                    if not _path_exists(root, target):
                        add("path", rel_file, line_no, target, "저장소 경로가 존재하지 않는다")

                for match in MAKE_COMMAND_RE.finditer(code):
                    tail = match.group(1)
                    tokens = tail.split()
                    index = 0
                    while index < len(tokens):
                        token = tokens[index].strip("'\"")
                        if token in MAKE_VALUE_OPTS:
                            index += 2
                            continue
                        if token.startswith("-"):
                            index += 1
                            continue
                        candidate = token.rstrip(".,;:)")
                        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", candidate):
                            break
                        if candidate not in make_targets:
                            add(
                                "make_target",
                                rel_file,
                                line_no,
                                candidate,
                                "Makefile 대상이 존재하지 않는다",
                            )
                        index += 1

                for compose_file, subcommand, services in _compose_refs(code):
                    known_services = compose_services.get(compose_file)
                    if known_services is None:
                        continue
                    for service in services:
                        if service not in known_services:
                            add(
                                "compose_service",
                                rel_file,
                                line_no,
                                service,
                                f"{compose_file} 의 {subcommand} 서비스가 존재하지 않는다",
                            )

                env_hits: set[str] = set()
                for match in ENV_EXTRACT_RE.finditer(code):
                    if not match.group(2).startswith("$"):
                        env_hits.add(match.group(1))
                env_hits.update(ENV_BRACE_RE.findall(code))
                env_hits.update(ENV_EXPORT_RE.findall(code))
                if ENV_CONTEXT_RE.search(line) or (env_doc and line.lstrip().startswith("|")):
                    for match in ENV_TOKEN_RE.finditer(code):
                        token = match.group(1)
                        if "_" in token or token in ("TZ", "CI", "LANG"):
                            env_hits.add(token)
                for name in sorted(env_hits):
                    if not _is_known_env(name, known_symbols):
                        add(
                            "env_var",
                            rel_file,
                            line_no,
                            name,
                            "환경변수 이름이 저장소 코드와 설정에 없다",
                        )

    unique_paths = {str(item["target"]) for item in findings if item["category"] == "path"}
    ignored_paths = _git_ignored_paths(root, unique_paths)
    if not ignored_paths:
        return findings
    return [
        item
        for item in findings
        if not (item["category"] == "path" and str(item["target"]).rstrip("/") in ignored_paths)
    ]


def _waiver_key(item: dict[str, object]) -> tuple[str, str, str]:
    return (str(item["category"]), str(item["file"]), str(item["target"]))


def _load_baseline(path: Path) -> set[tuple[str, str, str]]:
    if not path.is_file():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    waivers = data.get("waivers", [])
    if not isinstance(waivers, list):
        msg = f"기준 목록 형식이 잘못되었습니다: {path}"
        raise ValueError(msg)
    keys: set[tuple[str, str, str]] = set()
    for waiver in waivers:
        if not isinstance(waiver, dict):
            continue
        keys.add((str(waiver["category"]), str(waiver["file"]), str(waiver["target"])))
    return keys


def _write_baseline(path: Path, findings: list[dict[str, object]]) -> None:
    keys = sorted({_waiver_key(item) for item in findings})
    payload = {
        "version": 1,
        "generated_by": "scripts/validate_doc_reality.py",
        "waivers": [
            {"category": category, "file": file_name, "target": target}
            for category, file_name, target in keys
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _print_human(payload: dict[str, object]) -> None:
    stats = payload["stats"]
    assert isinstance(stats, dict)
    print(
        f"문서 실재성 검사: 문서 {stats['scanned_docs']}개, "
        f"어긋남 {stats['findings']}건, 신규 {stats['new_findings']}건, "
        f"기준 면제 {stats['baseline_waivers']}건"
    )
    new_findings = payload["new_findings"]
    assert isinstance(new_findings, list)
    for item in new_findings:
        print(
            f"  [{item['category']}] {item['file']}:{item['line']} {item['target']} - {item['detail']}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parents[1]),
        help="저장소 루트 경로",
    )
    parser.add_argument("--baseline", default=None, help="기준 목록 JSON 경로")
    parser.add_argument("--json", action="store_true", help="JSON 결과만 출력")
    parser.add_argument(
        "--write-baseline", action="store_true", help="현재 어긋남을 기준 목록으로 저장"
    )
    parser.add_argument("--quiet", action="store_true", help="사람용 요약 출력 생략")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"저장소 루트가 없습니다: {root}", file=sys.stderr)
        return 2
    baseline_path = (
        Path(args.baseline) if args.baseline else root / "config" / "doc_reality_baseline.json"
    )

    docs = _iter_docs(root)
    make_targets = _load_make_targets(root)
    compose_services = _load_compose_services(root)
    known_symbols = _load_known_symbols(root)
    findings = _scan_docs(root, docs, make_targets, compose_services, known_symbols)
    findings.sort(
        key=lambda item: (
            str(item["file"]),
            int(item["line"]),
            str(item["category"]),
            str(item["target"]),
        )
    )

    if args.write_baseline:
        _write_baseline(baseline_path, findings)
        payload = {
            "tool": "validate_doc_reality",
            "version": 1,
            "baseline_path": str(baseline_path),
            "written": len({_waiver_key(item) for item in findings}),
            "stats": {
                "scanned_docs": len(docs),
                "findings": len(findings),
                "new_findings": 0,
                "baseline_waivers": len({_waiver_key(item) for item in findings}),
                "stale_baseline": 0,
                "categories": _category_counts(findings),
            },
            "findings": findings,
            "new_findings": [],
            "stale_baseline": [],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif not args.quiet:
            print(f"기준 목록 저장: {baseline_path} ({payload['written']}건)")
        return 0

    try:
        baseline_keys = _load_baseline(baseline_path)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"기준 목록을 읽지 못했습니다: {exc}", file=sys.stderr)
        return 2

    new_findings = [item for item in findings if _waiver_key(item) not in baseline_keys]
    current_keys = {_waiver_key(item) for item in findings}
    stale_keys = sorted(baseline_keys - current_keys)
    stale = [
        {"category": category, "file": file_name, "target": target}
        for category, file_name, target in stale_keys
    ]
    payload = {
        "tool": "validate_doc_reality",
        "version": 1,
        "baseline_path": str(baseline_path),
        "stats": {
            "scanned_docs": len(docs),
            "findings": len(findings),
            "new_findings": len(new_findings),
            "baseline_waivers": len(baseline_keys),
            "stale_baseline": len(stale),
            "categories": _category_counts(findings),
        },
        "findings": findings,
        "new_findings": new_findings,
        "stale_baseline": stale,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif not args.quiet:
        _print_human(payload)
    return 1 if new_findings else 0


def _category_counts(findings: list[dict[str, object]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in findings:
        category = str(item["category"])
        counts[category] = counts.get(category, 0) + 1
    return dict(sorted(counts.items()))


if __name__ == "__main__":
    raise SystemExit(main())
