"""컨테이너에 구워진 코드와 저장소 HEAD 해시 비교, 병합 체인 경고 연결을 고정합니다."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_container_code.py"
FIX_COMMANDS = [
    "docker compose build app worker",
    "docker compose up -d --no-deps app worker",
]


def _load_check_module() -> Any:
    assert SCRIPT_PATH.is_file(), f"{SCRIPT_PATH} 가 없습니다"
    spec = importlib.util.spec_from_file_location("check_container_code_under_test", SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git_blob(text: str) -> str:
    data = text.encode("utf-8")
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()  # noqa: S324 - git blob 해시 재현


def _base_sources() -> dict[str, str]:
    return {
        "pyproject.toml": "[project]\nname = 'bidbox'\n",
        "uv.lock": "version = 1\n",
        "Dockerfile": "FROM python:3.11\nCOPY . /app\n",
        "docker-compose.yml": "services:\n  app: {}\n  worker: {}\n",
        ".dockerignore": ".git/\n__pycache__/\ndocs/\n*.py[cod]\n",
        "scripts/report.py": "print('report')\n",
        "scripts/helper.py": "VALUE = 1\n",
        "src/app/main.py": "print('src')\n",
        "docs/guide.md": "guide\n",
    }


def _make_repo(tmp_path: Path, sources: dict[str, str]) -> tuple[Path, dict[str, str]]:
    repo = tmp_path / "repo"
    for rel, content in sources.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    head = {rel: _git_blob(content) for rel, content in sources.items()}
    return repo, head


def _baked_from_head(head: dict[str, str]) -> dict[str, str]:
    return {
        rel: blob
        for rel, blob in head.items()
        if not rel.startswith("src/") and not rel.startswith("docs/")
    }


class FakeRunner:
    def __init__(
        self,
        head: dict[str, str],
        containers: dict[str, dict[str, str]],
        *,
        docker_error: str | None = None,
        timeout_service: str | None = None,
        missing_docker: bool = False,
    ) -> None:
        self.head = head
        self.containers = containers
        self.docker_error = docker_error
        self.timeout_service = timeout_service
        self.missing_docker = missing_docker
        self.docker_calls: list[str] = []

    def __call__(
        self, argv: list[str], *, cwd: Path, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            records = "".join(
                f"100644 blob {blob}\t{path}\0" for path, blob in sorted(self.head.items())
            )
            return subprocess.CompletedProcess(argv, 0, records, "")
        if argv[0] == "docker":
            if self.missing_docker:
                raise FileNotFoundError("docker")
            service = str(argv[6])
            self.docker_calls.append(service)
            if service == self.timeout_service:
                raise subprocess.TimeoutExpired(argv, timeout)
            if self.docker_error:
                return subprocess.CompletedProcess(argv, 1, "", self.docker_error)
            payload = self.containers.get(service, {})
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload, ensure_ascii=False), "")
        raise AssertionError(f"예상하지 못한 명령: {argv!r}")


def _match_result() -> dict[str, Any]:
    return {
        "status": "match",
        "exit_code": 0,
        "summary": "app, worker 컨테이너의 구워진 코드가 저장소 HEAD 와 일치합니다.",
        "differences": [],
        "reference_differences": [],
        "reference_count": 0,
        "imported_by_src_mismatches": [],
        "unverifiable": [],
        "fix_commands": [],
    }


def _mismatch_result(path: str = "scripts/report.py") -> dict[str, Any]:
    difference = {
        "service": "worker",
        "path": path,
        "reason": "content_differs",
        "severity": "normal",
        "reference_only": False,
    }
    return {
        "status": "mismatch",
        "exit_code": 1,
        "summary": f"컨테이너 코드 불일치 1건: worker:{path}(content_differs)",
        "differences": [difference],
        "reference_differences": [],
        "reference_count": 0,
        "imported_by_src_mismatches": [],
        "unverifiable": [],
        "fix_commands": list(FIX_COMMANDS),
    }


def test_check_matches_when_both_containers_equal_head(tmp_path: Path) -> None:
    module = _load_check_module()
    sources = _base_sources()
    repo, head = _make_repo(tmp_path, sources)
    container = _baked_from_head(head)
    container["scripts/__pycache__/report.cpython-311.pyc"] = "ignored"
    runner = FakeRunner(head, {"app": dict(container), "worker": dict(container)})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "match"
    assert result["exit_code"] == 0
    assert result["differences"] == []
    assert runner.docker_calls == ["app", "worker"]


def test_check_reports_content_diff_and_one_stale_container(tmp_path: Path) -> None:
    module = _load_check_module()
    sources = _base_sources()
    repo, head = _make_repo(tmp_path, sources)
    baked = _baked_from_head(head)
    stale = dict(baked)
    stale["scripts/report.py"] = _git_blob("old report\n")
    runner = FakeRunner(head, {"app": dict(baked), "worker": stale})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "mismatch"
    assert result["exit_code"] == 1
    assert result["differences"] == [
        {
            "service": "worker",
            "path": "scripts/report.py",
            "reason": "content_differs",
            "severity": "normal",
            "reference_only": False,
        }
    ]
    assert result["fix_commands"] == FIX_COMMANDS
    assert "scripts/report.py" in result["summary"]
    output = "\n".join(module.format_output(result))
    assert "docker compose build app worker" in output
    assert "docker compose up -d --no-deps app worker" in output


def test_check_detects_added_and_deleted_scripts(tmp_path: Path) -> None:
    module = _load_check_module()
    sources = _base_sources()
    sources["scripts/new.py"] = "print('new')\n"
    repo, head = _make_repo(tmp_path, sources)
    baked = _baked_from_head(head)
    app_map = {path: blob for path, blob in baked.items() if path != "scripts/new.py"}
    worker_map = dict(baked)
    worker_map["scripts/removed.py"] = _git_blob("print('removed')\n")
    runner = FakeRunner(head, {"app": app_map, "worker": worker_map})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    found = {(item["service"], item["path"], item["reason"]) for item in result["differences"]}
    assert found == {
        ("app", "scripts/new.py", "missing_in_container"),
        ("worker", "scripts/removed.py", "extra_in_container"),
    }
    assert result["exit_code"] == 1


def test_check_marks_script_imported_by_src_as_critical(tmp_path: Path) -> None:
    module = _load_check_module()
    sources = _base_sources()
    sources["src/tasks/consumer.py"] = "from scripts import helper\nprint(helper.VALUE)\n"
    repo, head = _make_repo(tmp_path, sources)
    baked = _baked_from_head(head)
    app_map = dict(baked)
    app_map["scripts/helper.py"] = _git_blob("VALUE = 2\n")
    runner = FakeRunner(head, {"app": app_map, "worker": dict(baked)})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "mismatch"
    assert [item["path"] for item in result["imported_by_src_mismatches"]] == ["scripts/helper.py"]
    difference = result["differences"][0]
    assert difference["severity"] == "imported_by_src"
    output = "\n".join(module.format_output(result))
    assert "심각" in output
    assert "scripts/helper.py" in output


def test_check_ignores_reference_only_differences_for_exit_and_warning(tmp_path: Path) -> None:
    module = _load_check_module()
    from scripts import orca_merge_chain as chain

    sources = _base_sources()
    reference_paths = [
        "README.md",
        ".gitignore",
        ".ignore",
        ".env.example",
        "docker-compose.override.yml",
        "ops/launchd/job.plist",
        ".github/workflows/ci.yml",
    ]
    for rel in reference_paths:
        sources[rel] = f"reference {rel}\n"
    repo, head = _make_repo(tmp_path, sources)
    baked = _baked_from_head(head)
    stale = dict(baked)
    for rel in reference_paths:
        stale[rel] = _git_blob(f"changed {rel}\n")
    runner = FakeRunner(head, {"app": stale, "worker": dict(baked)})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "match"
    assert result["exit_code"] == 0
    assert result["differences"] == []
    assert result["reference_count"] == len(reference_paths)
    assert {item["path"] for item in result["reference_differences"]} == set(reference_paths)
    assert result["fix_commands"] == []
    assert "참고" in result["summary"]
    assert f"{len(reference_paths)}건" in result["summary"]
    output = "\n".join(module.format_output(result))
    assert "OK 일치" in output
    assert f"{len(reference_paths)}건" in output
    assert chain.container_code_warning_lines(result) == []


def test_check_orders_imported_modules_first_then_runtime_impact(
    tmp_path: Path,
) -> None:
    module = _load_check_module()
    from scripts import orca_merge_chain as chain

    sources = _base_sources()
    sources["src/tasks/consumer.py"] = "from scripts import reclass_batch\n"
    sources["scripts/reclass_batch.py"] = "VALUE = 1\n"
    sources["scripts/aaa_report.py"] = "print('aaa')\n"
    sources["config/setting.yml"] = "value: 1\n"
    sources[".gitignore"] = "cache/\n"
    for index in range(12):
        sources[f"scripts/zz_{index:02d}.py"] = f"VALUE = {index}\n"
    repo, head = _make_repo(tmp_path, sources)
    baked = _baked_from_head(head)
    stale = dict(baked)
    changed = ["scripts/reclass_batch.py", "scripts/aaa_report.py", "config/setting.yml"]
    changed.extend(f"scripts/zz_{index:02d}.py" for index in range(12))
    for rel in changed:
        stale[rel] = _git_blob(f"stale {rel}\n")
    stale[".gitignore"] = _git_blob("other cache/\n")
    stale["Dockerfile"] = _git_blob("stale Dockerfile\n")
    runner = FakeRunner(head, {"app": stale, "worker": dict(baked)})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    paths = [item["path"] for item in result["differences"]]
    assert paths[0] == "scripts/reclass_batch.py"
    assert paths[1] == "scripts/aaa_report.py"
    assert "Dockerfile" in paths
    assert ".gitignore" not in paths
    assert result["reference_count"] == 1
    assert "참고" in result["summary"]
    summary_sample = result["summary"].split(":", 1)[1]
    assert summary_sample.index("scripts/reclass_batch.py") < summary_sample.index(
        "scripts/aaa_report.py"
    )

    warning_lines = chain.container_code_warning_lines(result)
    difference_lines = [line for line in warning_lines if line.startswith("WARN 차이 ")]
    assert len(difference_lines) == 10
    assert difference_lines[0].startswith("WARN 차이 app scripts/reclass_batch.py")
    assert difference_lines[1].startswith("WARN 차이 app scripts/aaa_report.py")


def test_check_marks_importlib_import_module_target_as_critical(tmp_path: Path) -> None:
    module = _load_check_module()
    sources = _base_sources()
    sources["src/tasks/dynamic.py"] = (
        'import importlib\nmod = importlib.import_module("scripts.reclass_batch")\n'
    )
    sources["scripts/reclass_batch.py"] = "VALUE = 1\n"
    repo, head = _make_repo(tmp_path, sources)
    baked = _baked_from_head(head)
    app_map = dict(baked)
    app_map["scripts/reclass_batch.py"] = _git_blob("VALUE = 2\n")
    runner = FakeRunner(head, {"app": app_map, "worker": dict(baked)})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "mismatch"
    assert result["differences"][0]["path"] == "scripts/reclass_batch.py"
    assert result["differences"][0]["severity"] == "imported_by_src"
    assert [item["path"] for item in result["imported_by_src_mismatches"]] == [
        "scripts/reclass_batch.py"
    ]


def test_check_unverifiable_when_container_not_running(tmp_path: Path) -> None:
    module = _load_check_module()
    repo, head = _make_repo(tmp_path, _base_sources())
    runner = FakeRunner(
        head,
        {},
        docker_error='service "app" is not running',
    )

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "unverifiable"
    assert result["exit_code"] == 2
    assert result["differences"] == []
    assert any("app" in reason for reason in result["unverifiable"])
    assert "확인 불가" in "\n".join(module.format_output(result))


def test_check_unverifiable_on_timeout_and_missing_docker(tmp_path: Path) -> None:
    module = _load_check_module()
    repo, head = _make_repo(tmp_path, _base_sources())
    baked = _baked_from_head(head)
    timeout_runner = FakeRunner(
        head,
        {"app": dict(baked), "worker": dict(baked)},
        timeout_service="worker",
    )
    result = module.check_container_code(repo, runner=timeout_runner, timeout=5.0)
    assert result["status"] == "unverifiable"
    assert result["exit_code"] == 2
    assert any("worker" in reason for reason in result["unverifiable"])

    missing_runner = FakeRunner(head, {}, missing_docker=True)
    result = module.check_container_code(repo, runner=missing_runner, timeout=5.0)
    assert result["status"] == "unverifiable"
    assert result["exit_code"] == 2
    assert any("docker" in reason for reason in result["unverifiable"])


def test_check_unverifiable_without_compose_file(tmp_path: Path) -> None:
    module = _load_check_module()
    sources = _base_sources()
    repo, head = _make_repo(tmp_path, sources)
    (repo / "docker-compose.yml").unlink()
    runner = FakeRunner(head, {})

    result = module.check_container_code(repo, runner=runner, timeout=5.0)

    assert result["status"] == "unverifiable"
    assert result["exit_code"] == 2
    assert result["unverifiable"] == ["docker-compose.yml 파일이 저장소에 없습니다"]
    assert runner.docker_calls == []


def test_cli_exit_codes_and_output(monkeypatch, capsys, tmp_path: Path) -> None:
    module = _load_check_module()
    monkeypatch.setattr(module, "check_container_code", lambda *_a, **_k: _mismatch_result())

    code = module.main(["--repo", str(tmp_path), "--json"])
    captured = capsys.readouterr()

    assert code == 1
    parsed = json.loads(captured.out)
    assert parsed["status"] == "mismatch"
    assert parsed["fix_commands"] == FIX_COMMANDS

    code = module.main(["--repo", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 1
    assert "docker compose build app worker" in captured.out
    assert "docker compose up -d --no-deps app worker" in captured.out

    monkeypatch.setattr(module, "check_container_code", lambda *_a, **_k: _match_result())
    code = module.main(["--repo", str(tmp_path), "--json"])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["status"] == "match"


def test_merge_chain_main_warns_without_changing_success(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    from scripts import orca_merge_chain as chain

    calls: list[tuple[Path, float]] = []

    def fake_check(repo: Path, timeout: float = 30.0) -> dict[str, Any]:
        calls.append((repo, timeout))
        return _mismatch_result()

    monkeypatch.setattr(chain, "run_container_code_check", fake_check)
    payload: dict[str, Any] = {
        "ok": True,
        "merged": ["kwanbum217/branch-a"],
        "cleanup_pending": [],
        "remote_branch_cleanup": [],
    }
    monkeypatch.setattr(
        chain,
        "parse_arguments",
        lambda _argv=None: SimpleNamespace(repo=str(tmp_path), json=True),
    )
    monkeypatch.setattr(chain, "run_chain", lambda _args: payload)

    code = chain.main([])
    captured = capsys.readouterr()

    assert calls == [(tmp_path.resolve(), 30.0)]
    assert code == 0
    output = json.loads(captured.out)
    assert output["ok"] is True
    assert output["merged"] == ["kwanbum217/branch-a"]
    assert output["container_code_check"]["status"] == "mismatch"
    assert "WARN 컨테이너 코드 확인" in captured.err
    assert "WARN 해결 명령: docker compose build app worker" in captured.err


def test_merge_chain_check_failure_and_timeout_are_unverifiable(
    monkeypatch, tmp_path: Path
) -> None:
    from scripts import orca_merge_chain as chain

    def boom(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("checker broken")

    monkeypatch.setattr(chain, "run_container_code_check", boom)
    payload: dict[str, Any] = {"ok": True, "merged": ["branch-a"]}
    chain.attach_container_code_check(tmp_path, payload)
    check = payload["container_code_check"]
    assert check["status"] == "unverifiable"
    assert check["exit_code"] == 2
    assert payload["ok"] is True

    monkeypatch.setattr(chain, "CONTAINER_CODE_CHECK_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(chain, "run_container_code_check", lambda *_a, **_k: _match_result())
    ticks = iter([100.0, 101.5])
    monkeypatch.setattr(chain, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    slow_payload: dict[str, Any] = {"ok": True, "merged": ["branch-b"]}
    chain.attach_container_code_check(tmp_path, slow_payload)
    slow_check = slow_payload["container_code_check"]
    assert slow_check["status"] == "unverifiable"
    assert "확인 불가" in slow_check["summary"]
    assert "확인 제한 시간 0초를 넘겼습니다" in slow_check["summary"]


def test_auto_merge_completion_notification_includes_warning() -> None:
    from scripts import orca_auto_merge

    proc = subprocess.CompletedProcess(["merge"], 0, "", "")
    setattr(proc, "container_code_check", _mismatch_result())  # noqa: B010
    body = orca_auto_merge.merge_completion_body("kwanbum217/branch-a", "review-1", proc)

    assert body.startswith("브랜치 kwanbum217/branch-a 병합 완료")
    assert "\n컨테이너 코드 확인 경고:" in body
    assert "scripts/report.py" in body

    match_proc = subprocess.CompletedProcess(["merge"], 0, "", "")
    setattr(match_proc, "container_code_check", _match_result())  # noqa: B010
    match_body = orca_auto_merge.merge_completion_body("branch-b", "review-2", match_proc)
    assert "컨테이너 코드 확인 경고" not in match_body

    json_proc = subprocess.CompletedProcess(
        ["merge"],
        0,
        json.dumps({"container_code_check": _mismatch_result()}),
        "",
    )
    line = orca_auto_merge.container_code_warning_line(json_proc)
    assert line is not None
    assert "컨테이너 코드 확인 경고" in line
