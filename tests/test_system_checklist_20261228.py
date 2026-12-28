from __future__ import annotations

import copy
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml


def _start_server(handler_fn):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            handler_fn(self, "GET")

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            handler_fn(self, "POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _json_response(handler, status, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _text_response(handler, status, body, content_type="text/html; charset=utf-8"):
    raw = body.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def _clean_record(payload):
    record = Path(payload.get("record_path", ""))
    if record.exists():
        record.unlink()


def test_check_config_has_skill_rows_and_four_added_areas(tmp_path, capsys):
    from scripts import system_checklist as sc

    config = sc._read_yaml(sc.DEFAULT_CONFIG)
    assert sc.validate_config(config) == []
    items = config["items"]
    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids))
    areas = {item["area"] for item in items}
    assert {
        "적격심사 점수 계산",
        "로그인과 회원",
        "입찰 코파일럿",
        "매일 도는 기준 판정",
    } <= areas
    titles = {item["title"] for item in items}
    for expected in (
        "컨테이너 기동",
        "헬스",
        "레디니스",
        "서빙 모델 버전",
        "공고 목록 API",
        "분석 모델 카드 API",
        "투찰가 추천",
        "낙찰 결과 목록 API",
        "챗봇 화면",
        "fixture 형식·근거 실재성",
        "워커·스케줄 관측",
        "예측 API c10 P95",
        "DB 스키마·행 수",
        "모델·서빙 특징 호환",
    ):
        assert expected in titles
    for item in items:
        assert item["check"].strip()
        assert item["criteria"].strip()
        assert item["paths"]
        assert isinstance(item["slow"], bool)

    bad_duplicate = copy.deepcopy(items[0])
    empty_criteria = copy.deepcopy(items[1])
    empty_criteria["criteria"] = "   "
    bad_path = copy.deepcopy(items[2])
    bad_path["paths"] = ["src/does/not/exist.py"]
    bad_command = copy.deepcopy(next(i for i in items if i["kind"] == "command"))
    bad_command["command"] = ["python3", "scripts/does_not_exist.py"]
    errors = sc.validate_config(
        {"items": [items[0], bad_duplicate, empty_criteria, bad_path, bad_command]}
    )
    assert any("중복" in error for error in errors)
    assert any("criteria" in error for error in errors)
    assert any("paths" in error for error in errors)
    assert any("command 파일이 없습니다" in error for error in errors)

    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text(
        yaml.safe_dump({"items": [bad_path]}, allow_unicode=True),
        encoding="utf-8",
    )
    assert sc.main(["check", "--config", str(bad_config), "--json"]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False
    assert output["errors"]


def test_select_maps_changed_files_to_matching_area_and_unmapped(capsys):
    from scripts import system_checklist as sc

    items = sc._read_yaml(sc.DEFAULT_CONFIG)["items"]
    expectations = {
        "src/app/services/evaluation_scoring.py": {"적격심사 점수 계산"},
        "src/app/api/v1/predictions.py": {"공고 상세 분석"},
        "src/app/api/v1/accounts.py": {"로그인과 회원"},
        "src/app/api/v1/copilot.py": {"입찰 코파일럿"},
        "src/app/services/method_reclass_rules.py": {"매일 도는 기준 판정"},
    }
    for path, expected_areas in expectations.items():
        selected = sc._select_items(items, [path], stage="pre_merge")
        assert selected, path
        assert {item["area"] for item in selected} & expected_areas
        assert sc._unmapped_files(items, [path]) == []

    assert sc._unmapped_files(items, ["src/app/services/never_seen_module.py"]) == [
        "src/app/services/never_seen_module.py"
    ]
    assert sc._unmapped_files(items, ["docs/ops/readme.md"]) == []
    assert sc.main(["select", "--files", "src/app/services/never_seen_module.py", "--json"]) == 3
    selected_payload = json.loads(capsys.readouterr().out)
    assert selected_payload["unmapped"] == ["src/app/services/never_seen_module.py"]
    assert selected_payload["items"] == []


def test_run_pass_fail_and_server_down_record(tmp_path, monkeypatch, capsys):
    from scripts import system_checklist as sc

    state = {"health_body": "healthy"}

    def handler(req, method):
        if req.path == "/api/v1/health":
            if state["health_body"] == "empty":
                _text_response(req, 200, "", "application/json")
            elif state["health_body"] == "error":
                _text_response(req, 200, "Internal Server Error", "text/plain")
            else:
                _json_response(req, 200, {"status": "healthy"})
            return
        if req.path == "/api/v1/health/ready":
            _json_response(
                req,
                200,
                {
                    "checks": {
                        "mysql": {"ok": True},
                        "redis": {"ok": True},
                        "meilisearch": {"ok": True},
                        "model_registry": {"ok": True},
                        "chromadb": {"ok": True},
                    }
                },
            )
            return
        if req.path == "/api/v1/health/served-version":
            _json_response(req, 200, {"status": "ok", "models": [{"name": "servc"}]})
            return
        if req.path == "/api/v1/health/worker":
            _json_response(
                req,
                200,
                {
                    "worker": {"alive": True},
                    "queue": {"pending": 0},
                    "schedules": {
                        "nightly_schedule": {"success": True},
                        "weekly_retrain": {"success": True},
                        "drift_monitor": {"success": True},
                        "result_coverage_monitor": {"success": True},
                        "judge_daily": {"success": True},
                    },
                },
            )
            return
        _json_response(req, 404, {"detail": "not found"})

    server, base_url = _start_server(handler)
    created_records = []
    try:
        code = sc.main(
            [
                "run",
                "--stage",
                "pre_merge",
                "--files",
                "src/app/api/v1/health.py",
                "--base-url",
                base_url,
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        created_records.append(Path(payload["record_path"]))
        assert code == 0
        assert all(result["status"] == "pass" for result in payload["results"])
        assert payload["summary"] == {
            "pass": 4,
            "fail": 0,
            "undetermined": 0,
            "manual": 0,
            "unmapped": 0,
        }
        record = json.loads(created_records[-1].read_text(encoding="utf-8"))
        for key in ("timestamp", "stage", "commit", "worktree_status", "results", "duration_ms"):
            assert key in record
        assert record["stage"] == "pre_merge"
        assert created_records[-1].name.endswith("-pre_merge.json")

        state["health_body"] = "empty"
        code = sc.main(
            [
                "run",
                "--stage",
                "pre_merge",
                "--files",
                "src/app/api/v1/health.py",
                "--base-url",
                base_url,
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        created_records.append(Path(payload["record_path"]))
        assert code == 1
        health_result = next(r for r in payload["results"] if r["id"] == "base-002")
        assert health_result["status"] == "fail"
        assert "비어" in health_result["reason"]

        state["health_body"] = "error"
        code = sc.main(
            [
                "run",
                "--stage",
                "pre_merge",
                "--files",
                "src/app/api/v1/health.py",
                "--base-url",
                base_url,
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        created_records.append(Path(payload["record_path"]))
        assert code == 1
        health_result = next(r for r in payload["results"] if r["id"] == "base-002")
        assert health_result["status"] == "fail"
    finally:
        server.shutdown()
        server.server_close()

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    closed_port = sock.getsockname()[1]
    sock.close()
    code = sc.main(
        [
            "run",
            "--stage",
            "pre_merge",
            "--files",
            "src/app/api/v1/health.py",
            "--base-url",
            f"http://127.0.0.1:{closed_port}",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    created_records.append(Path(payload["record_path"]))
    assert code == 3
    assert payload["results"]
    assert all(result["status"] != "pass" for result in payload["results"])
    assert all(result["status"] == "undetermined" for result in payload["results"])
    code = sc.main(
        [
            "run",
            "--stage",
            "pre_merge",
            "--files",
            "src/app/api/v1/predictions.py",
            "--base-url",
            f"http://127.0.0.1:{closed_port}",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    created_records.append(Path(payload["record_path"]))
    assert code == 3
    assert all(result["status"] == "undetermined" for result in payload["results"])
    for record in created_records:
        if record.exists():
            record.unlink()


def test_auth_missing_is_undetermined_and_cookie_not_leaked(monkeypatch):
    from scripts import system_checklist as sc

    hits = {"count": 0, "cookie": None}

    def handler(req, method):
        hits["count"] += 1
        hits["cookie"] = req.headers.get("Cookie")
        _json_response(req, 200, {"id": 1, "username": "seed"})

    server, base_url = _start_server(handler)
    try:
        for name in sc.SESSION_ENV_NAMES:
            monkeypatch.delenv(name, raising=False)
        item = {
            "id": "account-test",
            "area": "로그인과 회원",
            "title": "내 정보 API",
            "kind": "http",
            "method": "GET",
            "url": "/api/v1/accounts/me",
            "auth": True,
            "accept_status": [200],
            "json_required_nonnull": ["id", "username"],
            "timeout": 2,
        }
        ctx = sc._RunContext(base_url, sc.PROJECT_ROOT)
        result = sc._run_http_item(item, ctx)
        assert result["status"] == "undetermined"
        assert "환경변수" in result["reason"]
        assert hits["count"] == 0

        cookie_value = "super-secret-session-cookie-value"
        monkeypatch.setenv("SYSTEM_CHECKLIST_SESSION_COOKIE", cookie_value)
        ctx = sc._RunContext(base_url, sc.PROJECT_ROOT)
        result = sc._run_http_item(item, ctx)
        assert result["status"] == "pass"
        assert hits["count"] >= 1
        assert hits["cookie"]
        assert cookie_value in hits["cookie"]
        assert cookie_value not in json.dumps(result, ensure_ascii=False)
    finally:
        server.shutdown()
        server.server_close()


def test_http_concurrency_is_capped_at_four():
    from scripts import system_checklist as sc

    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    def handler(req, method):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.15)
        with lock:
            active["now"] -= 1
        _json_response(req, 200, {"ok": True})

    server, base_url = _start_server(handler)
    try:
        items = [
            {
                "id": f"http-{index:03d}",
                "area": "성능",
                "title": f"동시 항목 {index}",
                "kind": "http",
                "method": "GET",
                "url": "/ping",
                "accept_status": [200],
                "timeout": 5,
            }
            for index in range(8)
        ]
        started = time.perf_counter()
        results = sc._run_items(items, base_url, root=sc.PROJECT_ROOT)
        elapsed = time.perf_counter() - started
        assert all(result["status"] == "pass" for result in results)
        assert 2 <= active["max"] <= 4
        assert elapsed < 0.9
    finally:
        server.shutdown()
        server.server_close()


def test_command_checks_timeout_failure_and_stdout():
    from scripts import system_checklist as sc

    ctx = sc._RunContext("http://127.0.0.1:1", sc.PROJECT_ROOT)
    timeout_item = {
        "id": "cmd-timeout",
        "area": "테스트",
        "title": "시간 초과",
        "kind": "command",
        "command": ["python3", "-c", "import time; time.sleep(3)"],
        "timeout": 0.2,
    }
    result = sc._run_command_item(timeout_item, ctx)
    assert result["status"] == "undetermined"
    assert "시간 초과" in result["reason"]

    fail_item = {
        "id": "cmd-fail",
        "area": "테스트",
        "title": "실패",
        "kind": "command",
        "command": ["python3", "-c", "import sys; print('차이 1건'); sys.exit(3)"],
        "timeout": 5,
    }
    result = sc._run_command_item(fail_item, ctx)
    assert result["status"] == "fail"
    assert "종료 코드 3" in result["reason"]

    pass_item = {
        "id": "cmd-pass",
        "area": "테스트",
        "title": "통과",
        "kind": "command",
        "command": ["python3", "-c", "print('[check] 차이 0건')"],
        "timeout": 5,
        "stdout_contains": ["차이 0건"],
    }
    result = sc._run_command_item(pass_item, ctx)
    assert result["status"] == "pass"

    wrong_output_item = {
        "id": "cmd-output",
        "area": "테스트",
        "title": "출력 불일치",
        "kind": "command",
        "command": ["python3", "-c", "print('[check] 차이 2건')"],
        "timeout": 5,
        "stdout_contains": ["차이 0건"],
    }
    result = sc._run_command_item(wrong_output_item, ctx)
    assert result["status"] == "fail"
    assert "차이 0건" in result["reason"]


def test_exit_code_priorities():
    from scripts import system_checklist as sc

    assert sc._exit_code([{"status": "pass"}], []) == 0
    assert sc._exit_code([{"status": "manual"}], []) == 3
    assert sc._exit_code([{"status": "undetermined"}], []) == 3
    assert sc._exit_code([{"status": "pass"}], ["src/app/unmapped.py"]) == 3
    assert sc._exit_code([{"status": "fail"}, {"status": "manual"}], []) == 1


def test_all_real_http_items_reach_fake_server_with_encoded_query(monkeypatch):
    from scripts import system_checklist as sc

    items = sc._read_yaml(sc.DEFAULT_CONFIG)["items"]
    http_items = [item for item in items if item["kind"] == "http"]
    seen_paths = []
    lock = threading.Lock()

    def handler(req, method):
        with lock:
            seen_paths.append(req.path)
        if req.path.startswith("/api/v1/bids/results"):
            _json_response(
                req,
                200,
                {"results": [{"id": 2, "bid_result_id": 2}]},
            )
            return
        if req.path.startswith("/api/v1/bids"):
            _json_response(
                req,
                200,
                {
                    "bids": [
                        {
                            "id": 1,
                            "bid_ntce_no": "R26BK01500001",
                            "bid_ntce_ord": "000",
                        }
                    ]
                },
            )
            return
        if req.path.startswith("/api/"):
            _json_response(req, 200, {"ok": True})
            return
        _text_response(req, 200, "<html><body>ok</body></html>")

    server, base_url = _start_server(handler)
    try:
        monkeypatch.setenv("SYSTEM_CHECKLIST_SESSION_COOKIE", "test-session-cookie")
        results = sc._run_items(http_items, base_url, root=sc.PROJECT_ROOT)
        assert len(results) == len(http_items)
        assert all(result.get("status") in {"pass", "fail", "undetermined"} for result in results)
        assert all(
            not str(result.get("reason", "")).startswith("항목 처리 예외") for result in results
        )
        assert len(seen_paths) >= len(http_items)
        assert any("%EC%9A%A9%EC%97%AD" in path for path in seen_paths)
    finally:
        server.shutdown()
        server.server_close()


def test_unexpected_item_exception_is_undetermined_and_record_written(monkeypatch, capsys):
    from scripts import system_checklist as sc

    def handler(req, method):
        if req.path == "/api/v1/health":
            _json_response(req, 200, {"status": "healthy"})
            return
        if req.path == "/api/v1/health/ready":
            _json_response(
                req,
                200,
                {
                    "checks": {
                        "mysql": {"ok": True},
                        "redis": {"ok": True},
                        "meilisearch": {"ok": True},
                        "model_registry": {"ok": True},
                        "chromadb": {"ok": True},
                    }
                },
            )
            return
        if req.path == "/api/v1/health/served-version":
            _json_response(req, 200, {"status": "ok", "models": [{"name": "servc"}]})
            return
        if req.path == "/api/v1/health/worker":
            _json_response(
                req,
                200,
                {
                    "worker": {"alive": True},
                    "queue": {"pending": 0},
                    "schedules": {
                        "nightly_schedule": {"success": True},
                        "weekly_retrain": {"success": True},
                        "drift_monitor": {"success": True},
                        "result_coverage_monitor": {"success": True},
                        "judge_daily": {"success": True},
                    },
                },
            )
            return
        _json_response(req, 404, {"detail": "not found"})

    real_http = sc._run_http_item

    def flaky_http(item, ctx):
        if item["id"] == "base-002":
            raise RuntimeError("boom")
        return real_http(item, ctx)

    server, base_url = _start_server(handler)
    created = []
    try:
        monkeypatch.setattr(sc, "_run_http_item", flaky_http)
        code = sc.main(
            [
                "run",
                "--stage",
                "pre_merge",
                "--files",
                "src/app/api/v1/health.py",
                "--base-url",
                base_url,
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        created.append(Path(payload["record_path"]))
        assert code == 3
        bad = next(result for result in payload["results"] if result["id"] == "base-002")
        assert bad["status"] == "undetermined"
        assert "항목 처리 예외" in bad["reason"]
        assert "RuntimeError" in bad["reason"]
        others = [result for result in payload["results"] if result["id"] != "base-002"]
        assert others
        assert all(result["status"] == "pass" for result in others)
        assert created[0].exists()
    finally:
        server.shutdown()
        server.server_close()
        for record in created:
            if record.exists():
                record.unlink()


def test_post_deploy_runs_without_scope_arguments(tmp_path, capsys):
    from scripts import system_checklist as sc

    config = {
        "items": [
            {
                "id": "post-001",
                "area": "테스트",
                "title": "배포 뒤 단독 점검",
                "stages": ["post_deploy", "weekly"],
                "paths": ["scripts/system_checklist.py"],
                "needs": ["server"],
                "kind": "http",
                "method": "GET",
                "url": "/ping",
                "auth": False,
                "accept_status": [200],
                "timeout": 2,
                "json_equals": {"ok": True},
                "check": "가짜 서버 핑",
                "criteria": "HTTP 200 과 ok true",
                "slow": False,
            }
        ]
    }
    config_path = tmp_path / "checklist.yaml"
    config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

    def handler(req, method):
        _json_response(req, 200, {"ok": True})

    server, base_url = _start_server(handler)
    created = []
    try:
        code = sc.main(
            [
                "run",
                "--stage",
                "post_deploy",
                "--config",
                str(config_path),
                "--base-url",
                base_url,
                "--json",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        created.append(Path(payload["record_path"]))
        assert code == 0
        assert [result["status"] for result in payload["results"]] == ["pass"]
    finally:
        server.shutdown()
        server.server_close()
        for record in created:
            if record.exists():
                record.unlink()


def test_quiet_guard_exit_code_is_undetermined_only_when_declared(tmp_path):
    import sys

    from scripts import system_checklist as sc

    base_item = {
        "id": "quiet-test",
        "area": "성능",
        "title": "조용한 호스트 측정",
        "stages": ["weekly"],
        "paths": ["config/system_checklist.yaml"],
        "needs": ["none"],
        "kind": "command",
        "command": [sys.executable, "-c", "import sys; print('busy'); sys.exit(3)"],
        "timeout": 30,
        "check": "가짜 측정",
        "criteria": "선언한 종료 코드는 보류",
        "slow": True,
    }
    ctx = sc._RunContext("http://127.0.0.1:9", sc.PROJECT_ROOT)

    declared = dict(base_item, undetermined_exit_codes=[3])
    result = sc._run_command_item(declared, ctx)
    assert result["status"] == "undetermined"
    assert result["exit_code"] == 3
    assert "측정 보류" in result["reason"]

    undeclared = dict(base_item)
    result = sc._run_command_item(undeclared, ctx)
    assert result["status"] == "fail"
    assert result["exit_code"] == 3
    assert "측정 보류" not in result["reason"]


def test_quiet_measurement_items_declare_exit_code_and_validate(tmp_path):
    import copy

    from scripts import system_checklist as sc

    _, items = sc._load_items(sc.DEFAULT_CONFIG)
    by_id = {item["id"]: item for item in items}
    for item_id in (
        "chat-002",
        "perf-001",
        "perf-002",
        "perf-003",
        "perf-004",
        "perf-005",
        "perf-007",
        "perf-009",
    ):
        assert by_id[item_id]["undetermined_exit_codes"] == [3], item_id
    assert "undetermined_exit_codes" not in by_id["judge-001"]

    bad = copy.deepcopy(by_id["perf-001"])
    bad["id"] = "bad-codes"
    bad["undetermined_exit_codes"] = [0]
    errors = sc.validate_config(
        {"items": [bad]},
        root=sc.PROJECT_ROOT,
    )
    assert any("undetermined_exit_codes" in error for error in errors)


def test_react_spa_items_cover_frontend_src_and_expected_elements(capsys):
    from scripts import system_checklist as sc

    items = sc._load_items(sc.DEFAULT_CONFIG)[1]
    selected = sc._select_items(items, ["frontend/src/App.tsx"])
    selected_ids = {item["id"] for item in selected}
    assert "copilot-003" not in selected_ids
    assert selected_ids, "frontend/src 파일이 어떤 항목에도 매핑되지 않았습니다."
    assert all(item["kind"] == "manual" for item in selected)
    copilot = next(item for item in items if item["id"] == "copilot-003")
    assert "frontend/src/**" not in copilot["paths"]

    text = " ".join(f"{item['check']} {item['criteria']}" for item in selected)
    for needle in (
        "FastAPI·DB:",
        "수집된 입찰 공고",
        "낙찰 결과",
        "평균 낙찰률",
        "공고 대비 낙찰 매칭",
        "공고명 또는 수요기관명 검색...",
        "AI 낙찰가 예측 시뮬레이터",
        "AI 최적 사투가 예측 시뮬레이터",
        "AI 최적 사투가 산출 결과",
        "하이브리드 RAG 챗봇 (SSE 실시간)",
        "하이브리드 RAG 챗봇 (Ollama gemma4:e4b + ChromaDB)",
        "정량점수가 1점 모자라면",
    ):
        assert needle in text, needle
    assert sc._unmapped_files(items, ["frontend/src/App.tsx"]) == []
    assert sc.main(["select", "--files", "frontend/src/App.tsx", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {item["area"] for item in payload["items"]} >= {"React SPA 화면"}


def test_ssr_templates_and_static_assets_are_mapped_and_counted():
    from scripts import system_checklist as sc

    items = sc._load_items(sc.DEFAULT_CONFIG)[1]
    files = [
        "src/app/templates/base.html",
        "src/app/templates/accounts/terms_content.html",
        "src/app/templates/accounts/held_licenses.html",
        "src/app/templates/accounts/business_identity.html",
        "src/app/templates/accounts/mypage_edit.html",
        "src/app/templates/bids/_attachments.html",
        "src/app/templates/bids/notice_report.html",
        "src/app/templates/bids/notice_report_blocked.html",
        "src/app/static/js/bid-list.js",
        "src/app/static/js/bid-quantile-curve.js",
        "src/app/static/js/chat.js",
        "src/app/static/js/copilot-chips.js",
        "src/app/static/js/copilot-events.js",
        "src/app/static/js/copilot-strategy.js",
        "src/app/static/js/copilot-tabs.js",
        "src/app/static/js/doc-autofill.js",
        "src/app/static/js/home-accuracy-chart.js",
        "src/app/static/js/mobile-nav.js",
        "src/app/static/js/result-detail.js",
        "src/app/static/css/tailwind.css",
        "src/app/static/images/favicon-32x32.png",
        "src/app/static/vendor/jquery/3.7.1/jquery.min.js",
    ]
    assert sc._unmapped_files(items, files) == []
    assert sc._unmapped_files([], files) == files
    assert sc._unmapped_files(items, ["src/app/templates/never_seen.html"]) == [
        "src/app/templates/never_seen.html"
    ]
    assert sc._unmapped_files(items, ["src/app/static/js/never_seen.js"]) == [
        "src/app/static/js/never_seen.js"
    ]
