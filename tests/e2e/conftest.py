"""tests/e2e/conftest.py

SSR 및 프론트엔드 브라우저 E2E 테스트용 공통 Fixture 및 설정.
- 동적 포트 할당 기반 Uvicorn 백그라운드 서버 구동 및 정상 종료 보장
- Headless Chromium 브라우저 바이너리 존재 여부에 따른 자동 skip 처리
- pytest-asyncio 와의 완벽한 융합을 위한 async_playwright 기반 Fixture
- G1 데이터 무손실 원칙 준수: 임시 SQLite 기반 완전 격리 DB 주입으로 개발/운영 DB 오염 원천 차단
- 세션 쿠키(bidbox_session) 직접 주입 Fixture 제공 (UI 로그인 반복 방지)
"""

from __future__ import annotations

import asyncio
import collections.abc
import concurrent.futures
import contextlib
import http.server
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from playwright.async_api import Browser, BrowserContext, Page, async_playwright
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from src.app.core.db import Base, get_db
from src.app.core.security import SESSION_COOKIE_NAME, create_session, make_password
from src.app.core.timeutil import utcnow
from src.app.main import app
from src.app.models.accounts import CustomUser
from src.app.models.basis_amounts import BidBasisAmount
from src.app.models.bid_restrictions import (
    BidAnnouncementLicenseLimit,
    BidAnnouncementParticipationRegion,
)
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.models.company_profiles import AccountQualificationFact
from src.app.models.copilot import AccountHeldLicense

_CHROMIUM_AVAILABLE: bool | None = None
_CHROMIUM_LAST_FAILURE: str | None = None

DEFAULT_BROWSER_PROBE_TIMEOUT_SECONDS = 30.0
BROWSER_PROBE_TIMEOUT_ENV_VAR = "E2E_BROWSER_PROBE_TIMEOUT"
_BROWSER_PROBE_ATTEMPTS = 2

_FAILURE_TIMEOUT = "timeout"
_FAILURE_FAILED = "failed"


def _resolve_probe_timeout() -> float:
    """환경변수 E2E_BROWSER_PROBE_TIMEOUT 으로 판정 제한 시간을 조정합니다.

    값이 없거나 양의 실수가 아니면 기본값을 사용합니다.
    """
    raw = os.environ.get(BROWSER_PROBE_TIMEOUT_ENV_VAR)
    if raw is None:
        return DEFAULT_BROWSER_PROBE_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_BROWSER_PROBE_TIMEOUT_SECONDS
    return value if value > 0 else DEFAULT_BROWSER_PROBE_TIMEOUT_SECONDS


def find_free_port() -> int:
    """사용 가능한 임의의 로컬 포트를 동적으로 찾아 반환합니다."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        return int(s.getsockname()[1])


def _probe_chromium() -> bool:
    """별도 스레드에서 Playwright Chromium 브라우저 런타임을 점검합니다."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
            return True
    except Exception:
        return False


def is_chromium_available() -> bool:
    """Playwright Chromium 브라우저 바이너리가 설치되어 실행 가능한지 확인합니다.

    부하 상황에서도 5초 같은 짧은 제한에 걸려 e2e 전체가 skip 되지 않도록
    기본 제한을 30초로 두고, 시간 초과나 판정 실패 시 한 번 재시도합니다.
    두 번 모두 실패할 때만 실패 결과를 캐시합니다.
    """
    global _CHROMIUM_AVAILABLE, _CHROMIUM_LAST_FAILURE
    if _CHROMIUM_AVAILABLE is not None:
        return _CHROMIUM_AVAILABLE

    timeout = _resolve_probe_timeout()
    last_failure: str | None = None
    for _ in range(_BROWSER_PROBE_ATTEMPTS):
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                fut = executor.submit(_probe_chromium)
                result = fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            last_failure = _FAILURE_TIMEOUT
            continue
        except Exception:
            last_failure = _FAILURE_FAILED
            continue
        if result:
            _CHROMIUM_AVAILABLE = True
            _CHROMIUM_LAST_FAILURE = None
            return True
        last_failure = _FAILURE_FAILED

    _CHROMIUM_AVAILABLE = False
    _CHROMIUM_LAST_FAILURE = last_failure
    return False


def _skip_reason() -> str:
    """마지막 판정 실패 원인에 따라 skip 사유를 구분해 반환합니다."""
    if _CHROMIUM_LAST_FAILURE == _FAILURE_TIMEOUT:
        return (
            "Playwright Chromium 가용성 판정이 제한 시간 안에 끝나지 않아 E2E 테스트를 건너뜁니다. "
            f"환경변수 {BROWSER_PROBE_TIMEOUT_ENV_VAR} 으로 판정 제한 시간을 늘릴 수 있습니다."
        )
    return (
        "Playwright Chromium 가용성 판정이 실패(브라우저 바이너리 미설치 등)하여 "
        "E2E 테스트를 건너뜁니다."
    )


def _is_mandatory_browser_journey(item: pytest.Item) -> bool:
    """브라우저 부재를 skip 으로 넘기면 안 되는 핵심 여정 시험인지 판별합니다."""
    path = getattr(item, "path", None) or getattr(item, "fspath", None)
    return path is not None and Path(str(path)).name == "test_core4_journey.py"


_E2E_DIR = Path(__file__).resolve().parent


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """tests/e2e 아래 모든 시험을 e2e 마커로 표시합니다.

    브라우저를 설치하지 않는 Test 행렬과 경고 예산 job 은 `-m "not e2e"` 로
    이 디렉터리를 제외하고, E2E 전용 job 은 `-m e2e` 로 계속 실행합니다.
    """
    for item in items:
        path = getattr(item, "path", None) or getattr(item, "fspath", None)
        if path is None:
            continue
        try:
            is_e2e = Path(str(path)).resolve().is_relative_to(_E2E_DIR)
        except OSError:
            is_e2e = False
        if is_e2e and item.get_closest_marker("e2e") is None:
            item.add_marker(pytest.mark.e2e)


def pytest_runtest_setup(item: pytest.Item) -> None:
    """테스트 실행 전 브라우저 바이너리 유무를 검사하여 없으면 즉시 실패 또는 skip 합니다.

    기존 E2E 시험은 바이너리가 없는 환경에서 skip 으로 처리하지만, 4개 업종 핵심
    여정 시험은 skip 을 통과로 보지 않으므로 실패로 처리합니다.
    """
    if (
        "e2e" in item.keywords or "page" in getattr(item, "fixturenames", [])
    ) and not is_chromium_available():
        reason = _skip_reason()
        if _is_mandatory_browser_journey(item):
            pytest.fail(reason, pytrace=False)
        pytest.skip(reason)


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[Any]
) -> collections.abc.Generator[None, None, None]:
    """테스트 단계별(setup, call) 실행 결과를 기록하여 실패 여부를 판정합니다."""
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)


def _sanitize_artifact_name(name: str) -> str:
    """테스트 케이스 명칭을 파일 시스템에 안전한 문자열로 정제합니다."""
    return re.sub(r"[^\w\-.]", "_", name)


def _is_test_failed(request: pytest.FixtureRequest) -> bool:
    """현재 테스트가 setup 또는 call 단계에서 실패했는지 판정합니다."""
    for when in ("setup", "call"):
        rep = getattr(request.node, f"rep_{when}", None)
        if rep is not None and rep.failed:
            return True
    return False


class E2EMockModelWrapper:
    """E2E 테스트 시 무거운 ML 가중치 로드 없이 UI 예측 인터랙션을 검증하기 위한 경량 Mock 어댑터입니다."""

    def __init__(self, name: str = "Quantum Leap V25 Pro") -> None:
        self.metadata = {
            "name": name,
            "required_features": [],
            "interval": {"target_coverage": 0.9},
        }

    def get_display_name(self) -> str:
        return str(self.metadata["name"])

    def get_features(self) -> list[str]:
        return []

    def get_serving_columns(self) -> list[str]:
        return []

    def get_category_levels(self) -> None:
        return None

    def run_preprocess(self, features_dict: dict[str, Any]) -> None:
        return None

    def predict(self, df: Any) -> float:
        return 0.8752

    def predict_interval(self, df: Any) -> tuple[float, float]:
        return (0.8500, 0.9000)


@pytest.fixture(scope="session")
def e2e_db_engine() -> collections.abc.Generator[Engine, None, None]:
    """E2E 테스트 전용 임시 SQLite 격리 DB 엔진을 생성하고 FastAPI 의존성에 주입합니다.

    G1 데이터 무손실 원칙을 보장하기 위해 개발 DB(MySQL procurement)를 완전히 배제하고
    파일 기반 임시 SQLite DB 에 모든 테이블 스키마를 초기화한 뒤 get_db 의존성을 교체합니다.
    테스트 세션 종료 시 의존성 오버라이드를 해제하고 임시 디렉터리를 정리합니다.
    """
    temp_dir = tempfile.mkdtemp(prefix="bidbox_e2e_db_")
    db_path = Path(temp_dir) / "e2e_isolated.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30.0},
    )

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # 모든 ORM 테이블 스키마 생성
    Base.metadata.create_all(bind=engine)

    isolated_session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db() -> collections.abc.Generator[Session, None, None]:
        db = isolated_session_factory()
        try:
            yield db
        finally:
            db.close()

    # FastAPI 의존성 오버라이드 등록 및 글로벌 SessionLocal 교체 (백그라운드 스레드 및 open_thread_session 지원)
    app.dependency_overrides[get_db] = override_get_db

    import src.app.core.db as core_db

    orig_session_local = core_db.SessionLocal
    orig_engine = core_db.engine
    core_db.SessionLocal = isolated_session_factory
    core_db.engine = engine

    try:
        yield engine
    finally:
        app.dependency_overrides.pop(get_db, None)
        core_db.SessionLocal = orig_session_local
        core_db.engine = orig_engine
        engine.dispose()
        shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture(autouse=True)
def _e2e_mock_prediction_models(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E2E 테스트 실행 시에만 한정하여 가중치 없는 경량 Mock 모델을 안전하게 주입합니다."""
    from src.ml.model_registry import ModelRegistry

    mock_wrapper = E2EMockModelWrapper("Quantum Leap V25 Pro")
    mock_models: dict[str, Any] = {
        "quantum_leap_v25_pro": mock_wrapper,
        "v25": mock_wrapper,
        "servc_institution_v1": mock_wrapper,
    }

    monkeypatch.setattr(ModelRegistry, "_sync_registry", classmethod(lambda cls, force=False: None))
    monkeypatch.setattr(
        ModelRegistry,
        "get_model",
        classmethod(lambda cls, model_id: mock_models.get(str(model_id), mock_wrapper)),
    )
    monkeypatch.setattr(ModelRegistry, "_models", mock_models)


@pytest.fixture(scope="session")
def e2e_session_factory(e2e_db_engine: Engine) -> sessionmaker[Session]:
    """격리 DB 에 연결된 SQLAlchemy SessionFactory 를 반환합니다."""
    return sessionmaker(autocommit=False, autoflush=False, bind=e2e_db_engine)


@pytest.fixture
def e2e_db_session(
    e2e_session_factory: sessionmaker[Session],
) -> collections.abc.Generator[Session, None, None]:
    """개별 테스트 함수에서 격리 DB 에 접근할 수 있는 세션을 제공합니다."""
    session = e2e_session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="session")
def live_server_url(e2e_db_engine: Engine) -> collections.abc.Generator[str, None, None]:
    """FastAPI 앱을 백그라운드 스레드에서 Uvicorn 서버로 구동하고 기본 URL을 반환합니다.

    e2e_db_engine 에 의존하여 서버 구동 전 반드시 격리 DB 의존성 오버라이드가
    완료되도록 보장합니다.
    """
    port = find_free_port()
    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config=config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}"

    # 서버 준비 대기 (최대 10초)
    deadline = time.time() + 10.0
    started = False
    while time.time() < deadline:
        if server.started:
            with contextlib.suppress(httpx.RequestError, httpx.HTTPStatusError):
                resp = httpx.get(f"{url}/accounts/login/", timeout=1.0)
                if resp.status_code == 200:
                    started = True
                    break
        time.sleep(0.05)

    if not started:
        server.should_exit = True
        thread.join(timeout=2.0)
        raise RuntimeError(f"FastAPI 백그라운드 서버가 포트 {port}에서 정상 기동되지 않았습니다.")

    try:
        yield url
    finally:
        # 서버 정상 종료 및 스레드 정리
        server.should_exit = True
        thread.join(timeout=5.0)


def _reset_user_qualification_state(session: Session, user_id: int) -> None:
    """공유 테스트 사용자의 자격·면허 행을 비웁니다.

    세션 범위 격리 SQLite 를 같은 xdist worker 의 여러 e2e 파일이 공유하므로,
    이전 시험이 남긴 자격·면허 행이 다음 시험의 선행 조건을 깨지 않게
    시험 시작과 종료 시점 모두에서 초기화합니다.
    """
    session.rollback()
    session.query(AccountHeldLicense).filter_by(user_id=user_id).delete(synchronize_session=False)
    session.query(AccountQualificationFact).filter_by(user_id=user_id).delete(
        synchronize_session=False
    )
    session.commit()


@pytest.fixture
def e2e_test_user(e2e_db_session: Session) -> dict[str, Any]:
    """격리 DB 에 테스트 사용자를 생성하고 정보를 반환합니다."""
    username = "e2e_test_user"
    user = e2e_db_session.query(CustomUser).filter_by(username=username).first()
    if user is None:
        user = CustomUser(
            username=username,
            password=make_password("e2e_test_password_1234"),
            email="e2e_test_user@example.com",
            nickname="E2E인증테스터",
            is_active=True,
            is_superuser=False,
            is_staff=False,
            date_joined=datetime.now(UTC),
        )
        e2e_db_session.add(user)
        e2e_db_session.commit()
        e2e_db_session.refresh(user)

    user_info = {
        "id": user.id,
        "username": user.username,
        "nickname": user.nickname,
        "email": user.email,
        "password": "e2e_test_password_1234",
    }
    user_id = user_info["id"]
    _reset_user_qualification_state(e2e_db_session, user_id)
    yield user_info
    _reset_user_qualification_state(e2e_db_session, user_id)


@pytest.fixture
def e2e_session_token(e2e_test_user: dict[str, Any]) -> str:
    """테스트 사용자에 대한 인증 세션 토큰을 create_session 으로 직접 발급합니다."""
    return create_session(user_id=e2e_test_user["id"], username=e2e_test_user["username"])


@pytest.fixture
async def browser() -> collections.abc.AsyncIterator[Browser]:
    """Headless Chromium 브라우저 인스턴스를 비동기로 생성하고 종료합니다."""
    async with async_playwright() as p:
        b = await p.chromium.launch(headless=True)
        try:
            yield b
        finally:
            await b.close()


@pytest.fixture
async def context(
    browser: Browser, request: pytest.FixtureRequest
) -> collections.abc.AsyncIterator[BrowserContext]:
    """새로운 비인증 브라우저 컨텍스트를 생성하고 실패 시 Playwright Trace 를 보존합니다."""
    ctx = await browser.new_context()
    await ctx.tracing.start(screenshots=True, snapshots=True, sources=True)
    try:
        yield ctx
    finally:
        if _is_test_failed(request):
            artifacts_dir = Path("test-results")
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            safe_name = _sanitize_artifact_name(request.node.name)
            trace_path = artifacts_dir / f"{safe_name}_trace.zip"
            with contextlib.suppress(Exception):
                await ctx.tracing.stop(path=str(trace_path))
        else:
            with contextlib.suppress(Exception):
                await ctx.tracing.stop()
        await ctx.close()


@pytest.fixture
async def page(
    context: BrowserContext, request: pytest.FixtureRequest
) -> collections.abc.AsyncIterator[Page]:
    """새로운 비인증 브라우저 페이지 인스턴스를 생성하고 실패 시 스크린샷을 저장합니다."""
    pg = await context.new_page()
    # 부하 시 기본 대기 한도(30초 탐색/5초 expect 혼재)로는 대기 종료 시점이
    # 들쭉날쭉해지므로 탐색 대기의 상한을 명시한다. 개별 단언의 expect 타임아웃은
    # 각 테스트에서 조건 대기 호출마다 명시한다.
    pg.set_default_timeout(15_000)
    pg.set_default_navigation_timeout(15_000)
    try:
        yield pg
    finally:
        if _is_test_failed(request):
            artifacts_dir = Path("test-results")
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            safe_name = _sanitize_artifact_name(request.node.name)
            screenshot_path = artifacts_dir / f"{safe_name}.png"
            with contextlib.suppress(Exception):
                await pg.screenshot(path=str(screenshot_path), full_page=True)
        await pg.close()


@pytest.fixture
async def authenticated_context(
    browser: Browser,
    live_server_url: str,
    e2e_session_token: str,
    request: pytest.FixtureRequest,
) -> collections.abc.AsyncIterator[BrowserContext]:
    """인증 세션 쿠키(bidbox_session)가 주입된 브라우저 컨텍스트를 생성하고 실패 시 Playwright Trace 를 보존합니다."""
    ctx = await browser.new_context()
    await ctx.tracing.start(screenshots=True, snapshots=True, sources=True)
    await ctx.add_cookies(
        [
            {
                "name": SESSION_COOKIE_NAME,
                "value": e2e_session_token,
                "url": live_server_url,
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ]
    )
    try:
        yield ctx
    finally:
        if _is_test_failed(request):
            artifacts_dir = Path("test-results")
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            safe_name = _sanitize_artifact_name(request.node.name)
            trace_path = artifacts_dir / f"{safe_name}_trace.zip"
            with contextlib.suppress(Exception):
                await ctx.tracing.stop(path=str(trace_path))
        else:
            with contextlib.suppress(Exception):
                await ctx.tracing.stop()
        await ctx.close()


@pytest.fixture
async def authenticated_page(
    authenticated_context: BrowserContext, request: pytest.FixtureRequest
) -> collections.abc.AsyncIterator[Page]:
    """인증 세션 쿠키가 적용된 브라우저 페이지 인스턴스를 생성하고 실패 시 스크린샷을 저장합니다."""
    pg = await authenticated_context.new_page()
    pg.set_default_timeout(15_000)
    pg.set_default_navigation_timeout(15_000)
    try:
        yield pg
    finally:
        if _is_test_failed(request):
            artifacts_dir = Path("test-results")
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            safe_name = _sanitize_artifact_name(request.node.name)
            screenshot_path = artifacts_dir / f"{safe_name}.png"
            with contextlib.suppress(Exception):
                await pg.screenshot(path=str(screenshot_path), full_page=True)
        await pg.close()


@pytest.fixture(autouse=True)
def _e2e_mock_rag_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """E2E 테스트 시 실제 외부 LLM(Ollama/Gemini)이나 ChromaDB 호출 없이 비동기 SSE 스트리밍을 검증하도록 Mock을 주입합니다."""
    from src.rag.engine import rag_engine

    async def mock_stream_tokens(
        query: str,
        db: Any = None,
        history: list[dict[str, Any]] | None = None,
        tool_context: dict[str, Any] | None = None,
    ) -> collections.abc.AsyncIterator[dict[str, Any]]:
        if "오류발생" in query or "simulate_stream_error" in query:
            yield {"type": "token", "text": "스트림 처리 시작 "}
            await asyncio.sleep(0.01)
            raise RuntimeError("시뮬레이션된 LLM 스트림 오류 발생")

        yield {
            "type": "docs",
            "docs": [
                {"title": "공공조달 계약사무처리기준", "content": "제12조 적격심사 세부배점표"}
            ],
        }
        await asyncio.sleep(0.02)

        tokens = [
            "조달청 ",
            "적격심사 ",
            "입찰가격 평점산식 ",
            "분석 결과입니다. ",
            "최적 투찰 전략을 제안합니다.",
        ]
        accumulated = ""
        for t in tokens:
            accumulated += t
            yield {"type": "token", "text": t}
            await asyncio.sleep(0.03)

        yield {
            "type": "done",
            "final_answer": accumulated,
            "trace_id": "e2e_trace_stream_001",
        }

    class MockProvenance:
        def __init__(self, trace_id: str = "e2e_trace_001") -> None:
            self.trace_id = trace_id

        def model_dump(self) -> dict[str, Any]:
            return {"trace_id": self.trace_id, "backend": "mock_e2e"}

    class MockAnswerBundle:
        def __init__(self, answer: str = "E2E 테스트용 단발 질의 응답입니다.") -> None:
            self.answer = answer
            self.provenance = MockProvenance()
            self.retrieved_docs = [{"title": "참조규정", "content": "내용"}]
            self.latency_ms = 25.0
            self.route_reason = "e2e_mock"
            self.citations = []
            self.segment_metrics = {}

    async def mock_get_answer(query: str, db: Any = None) -> MockAnswerBundle:
        return MockAnswerBundle(answer=f"'{query}'에 대한 E2E 모의 응답입니다.")

    def mock_get_answer_sync(
        query: str, db: Any = None, history: Any = None, tool_context: Any = None
    ) -> MockAnswerBundle:
        return MockAnswerBundle(answer=f"'{query}'에 대한 E2E 모의 동기 응답입니다.")

    monkeypatch.setattr(rag_engine, "stream_tokens", mock_stream_tokens)
    monkeypatch.setattr(rag_engine, "get_answer", mock_get_answer)
    monkeypatch.setattr(rag_engine, "get_answer_sync", mock_get_answer_sync)


class _SPAProxyHandler(http.server.SimpleHTTPRequestHandler):
    """React SPA 정적 파일 서빙 및 백엔드 API 요청(/api/*)을 live_server_url 로 중계하는 프록시 핸들러입니다."""

    def __init__(self, *args: Any, live_url: str, dist_dir: str, **kwargs: Any) -> None:
        self.live_url = live_url.rstrip("/")
        self.dist_dir = dist_dir
        super().__init__(*args, directory=dist_dir, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.startswith("/api/"):
            self._proxy_request("GET")
        else:
            file_path = Path(self.dist_dir) / self.path.lstrip("/").split("?")[0]
            if not file_path.exists() and not self.path.startswith("/assets/"):
                self.path = "/index.html"
            super().do_GET()

    def do_POST(self) -> None:
        if self.path.startswith("/api/"):
            self._proxy_request("POST")
        else:
            self.send_error(405)

    def _proxy_request(self, method: str) -> None:
        target_url = f"{self.live_url}{self.path}"
        headers = {
            k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length")
        }
        body: bytes | None = None
        if method == "POST":
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length > 0:
                body = self.rfile.read(content_length)

        req = urllib.request.Request(target_url, data=body, headers=headers, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=30.0) as resp:  # noqa: S310
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() not in ("transfer-encoding",):
                        self.send_header(k, v)
                self.end_headers()
                while chunk := resp.read(1024):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except urllib.error.HTTPError as e:
            self.send_response(e.code)
            for k, v in e.headers.items():
                if k.lower() not in ("transfer-encoding",):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(e.read())
        except Exception as exc:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(str(exc).encode())


DEFAULT_REACT_DIST_BUILD_TIMEOUT_SECONDS = 300.0
REACT_DIST_BUILD_TIMEOUT_ENV_VAR = "E2E_REACT_DIST_BUILD_TIMEOUT"
_DIST_BUILD_LOCK_POLL_SECONDS = 0.05
_DIST_BUILD_OUTPUT_TAIL_CHARS = 2000


class ReactDistBuildError(Exception):
    """React SPA dist 빌드 실패."""


class ReactDistBuildTimeout(Exception):
    """React SPA dist 빌드 잠금 획득 제한 시간 초과."""


def _resolve_react_dist_build_timeout(timeout_seconds: float | None) -> float:
    """호출 인자, 환경 변수, 기본값 순서로 빌드 제한 시간을 결정합니다."""
    if timeout_seconds is not None:
        return float(timeout_seconds)
    raw = os.environ.get(REACT_DIST_BUILD_TIMEOUT_ENV_VAR, "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return DEFAULT_REACT_DIST_BUILD_TIMEOUT_SECONDS


@contextlib.contextmanager
def _react_dist_build_lock(lock_path: Path, timeout_seconds: float):
    """하나의 프로세스만 dist 를 만들게 하는 비차단 파일 잠금(Windows/macOS/Linux 공통)."""

    def _acquire(handle: Any) -> bool:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(handle.fileno(), 0, os.SEEK_SET)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return False
            return True
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    last_report = 0.0
    handle: Any = None
    try:
        while True:
            try:
                handle = lock_path.open("a+", encoding="utf-8")
            except OSError:
                handle = None
            if handle is not None and _acquire(handle):
                break
            if handle is not None:
                handle.close()
                handle = None
            now = time.monotonic()
            if now >= deadline:
                raise ReactDistBuildTimeout(
                    "React SPA dist 빌드 잠금을 "
                    f"{timeout_seconds:g}초 안에 얻지 못했습니다. "
                    f"다른 프로세스가 이미 빌드 중이거나 잠금을 해제하지 않았습니다: {lock_path}"
                )
            if now - last_report >= 1.0:
                print(
                    f"[e2e] React SPA dist 빌드 잠금 대기 중: {lock_path} "
                    f"(남은 {max(0.0, deadline - now):.1f}초)",
                    flush=True,
                )
                last_report = now
            time.sleep(_DIST_BUILD_LOCK_POLL_SECONDS)
        yield
    finally:
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()


def _tail_build_output(text: str) -> str:
    """빌드 출력의 끝부분만 잘라내어 오류 메시지에 담습니다."""
    if len(text) <= _DIST_BUILD_OUTPUT_TAIL_CHARS:
        return text
    return "...\n" + text[-_DIST_BUILD_OUTPUT_TAIL_CHARS:]


def _publish_react_dist(staging_dir: Path, dist_dir: Path) -> None:
    """완성된 staging 디렉터리를 dist 로 한 번에 바꿔 끼웁니다.

    dist 가 이미 있으면(부분 빌드 잔여물이나 index.html 없는 상태 포함) 먼저
    제거한 뒤 교체하므로, 소비자는 언제나 완성된 dist 만 읽는다. staging 과 dist
    는 같은 부모 디렉터리 아래에 있으므로 os.replace 로 원자적으로 바꿔 끼운다.
    Windows 에서 다른 프로세스가 dist 파일을 열어 둔 상태면 제거가 일시 실패할
    수 있으므로 제한 시간 내 재시도한다.
    """

    if dist_dir.exists():
        deadline = time.monotonic() + 5.0
        while True:
            try:
                shutil.rmtree(dist_dir)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
    os.replace(staging_dir, dist_dir)


def ensure_react_dist(
    frontend_dir: Path | str,
    npm_bin: str | Path | None = None,
    *,
    timeout_seconds: float | None = None,
) -> Path:
    """React SPA dist 를 확보하고 dist 디렉터리 경로를 반환합니다.

    이미 dist/index.html 이 있으면 그대로 반환합니다. 없으면 파일 잠금으로 한
    프로세스만 빌드하고, 나머지는 완료를 기다린 뒤 같은 dist 를 씁니다. 빌드가
    실패하면 ReactDistBuildError 를 일으키고(건너뛰지 않음), 잠금 상한을 넘기면
    ReactDistBuildTimeout 를 일으킵니다.
    """
    frontend_dir = Path(frontend_dir)
    dist_dir = frontend_dir / "dist"

    if (dist_dir / "index.html").exists():
        return dist_dir

    resolved_npm = shutil.which(str(npm_bin)) if npm_bin else shutil.which("npm")
    if resolved_npm is None:
        raise ReactDistBuildError("npm 이 없어 React SPA 를 빌드할 수 없습니다.")
    if not (frontend_dir / "node_modules").exists():
        raise ReactDistBuildError(
            "frontend/node_modules 가 없어 React SPA 를 빌드할 수 없습니다. "
            "npm --prefix frontend ci 를 먼저 실행하십시오."
        )

    timeout = _resolve_react_dist_build_timeout(timeout_seconds)
    lock_path = frontend_dir / ".cache" / "react_dist_build.lock"

    # 기다리는 쪽이 만드는 쪽과 같은 시간만 기다리면, 빌드가 제한 시간 직전에
    # 성공해도 먼저 포기합니다. 교체 시간까지 넉넉히 두 배를 기다립니다.
    with _react_dist_build_lock(lock_path, timeout * 2):
        if (dist_dir / "index.html").exists():
            return dist_dir

        staging_dir = (
            frontend_dir
            / ".cache"
            / (f"react-dist-build-{os.getpid()}-{int(time.monotonic() * 1000)}")
        )
        try:
            staging_dir.mkdir(parents=True, exist_ok=True)
            build = subprocess.run(  # noqa: S603 - 고정 npm 인자 목록으로 React SPA 만 빌드합니다
                [
                    str(resolved_npm),
                    "run",
                    "build",
                    "--prefix",
                    str(frontend_dir),
                    "--",
                    "--outDir",
                    str(staging_dir),
                    "--emptyOutDir",
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            combined = (build.stdout or "") + (build.stderr or "")
            if build.returncode != 0 or not (staging_dir / "index.html").exists():
                raise ReactDistBuildError(
                    "React SPA dist 빌드가 실패했습니다."
                    f" (종료 코드 {build.returncode}). 출력 끝:\n{_tail_build_output(combined)}"
                )
            _publish_react_dist(staging_dir, dist_dir)
        except ReactDistBuildError:
            raise
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or ""
            stderr = exc.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            combined = stdout + stderr
            raise ReactDistBuildError(
                f"React SPA dist 빌드가 제한 시간({timeout:g}초)을 넘겼습니다. 출력 끝:\n"
                f"{_tail_build_output(combined)}"
            ) from exc
        except OSError as exc:
            raise ReactDistBuildError(
                f"React SPA dist 빌드 도중 입출력 오류가 발생했습니다: {exc}"
            ) from exc
        finally:
            with contextlib.suppress(OSError):
                shutil.rmtree(staging_dir, ignore_errors=True)

    return dist_dir


@pytest.fixture(scope="session")
def react_spa_url(live_server_url: str) -> collections.abc.Generator[str, None, None]:
    """React SPA(frontend/dist)를 빌드 및 서빙하고 백엔드 API를 live_server_url로 프록시합니다."""
    frontend_dir = Path(__file__).parent.parent.parent / "frontend"
    dist_dir = frontend_dir / "dist"

    if not (dist_dir / "index.html").exists():
        npm_bin = shutil.which("npm")
        if npm_bin is None:
            pytest.skip("npm 이 없어 React SPA 를 빌드할 수 없습니다.")
        if not (frontend_dir / "node_modules").exists():
            pytest.skip(
                "frontend/node_modules 가 없어 React SPA 를 빌드할 수 없습니다. "
                "npm --prefix frontend ci 를 먼저 실행하십시오."
            )
        try:
            dist_dir = ensure_react_dist(frontend_dir, npm_bin=npm_bin)
        except (ReactDistBuildError, ReactDistBuildTimeout) as exc:
            pytest.fail(str(exc), pytrace=False)

    spa_port = find_free_port()

    class CustomHandler(_SPAProxyHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, live_url=live_server_url, dist_dir=str(dist_dir), **kwargs)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", spa_port), CustomHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{spa_port}"
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def e2e_seeded_bids(e2e_db_session: Session) -> list[BidAnnouncement]:
    """React SPA 및 SSR E2E 테스트용 공고 및 낙찰 데이터를 격리 DB에 시딩합니다."""
    from datetime import timedelta

    from src.app.core.timeutil import utcnow
    from src.app.models.bids import BidAnnouncement

    now = utcnow()
    announcements: list[BidAnnouncement] = []

    bids_data = [
        (
            "20260901-SPA-THNG-01",
            "00",
            "고성능 AI 분석 서버 및 스토리지 구매",
            "한국지능정보사회진흥원",
            "조달청",
            "Thng",
            500_000_000,
            495_000_000,
            1,
        ),
        (
            "20260901-SPA-SERVC-01",
            "00",
            "차세대 공공조달 빅데이터 AI 플랫폼 고도화 용역",
            "조달청 정보기획과",
            "조달청",
            "Servc",
            850_000_000,
            840_000_000,
            2,
        ),
        (
            "20260901-SPA-CNST-01",
            "00",
            "스마트 데이터센터 전력 설비 보강 공사",
            "한국전력공사",
            "한국전력공사",
            "Cnstwk",
            1_200_000_000,
            1_180_000_000,
            3,
        ),
    ]

    for no, ord_val, nm, dminstt, ntce_instt, cat, presmpt, base, day_offset in bids_data:
        item = (
            e2e_db_session.query(BidAnnouncement)
            .filter_by(bid_ntce_no=no, bid_ntce_ord=ord_val)
            .first()
        )
        if not item:
            item = BidAnnouncement(
                bid_ntce_no=no,
                bid_ntce_ord=ord_val,
                bid_ntce_nm=nm,
                dminstt_nm=dminstt,
                ntce_instt_nm=ntce_instt,
                category=cat,
                presmpt_prce=presmpt,
                base_amount=base,
                bid_ntce_dt=now - timedelta(days=day_offset),
                bid_clse_dt=now + timedelta(days=5),
                openg_dt=now + timedelta(days=5, hours=1),
                collected_at=now,
            )
            e2e_db_session.add(item)
        announcements.append(item)

    r1 = (
        e2e_db_session.query(BidResult)
        .filter_by(bid_ntce_no="20260901-SPA-THNG-01", bid_ntce_ord="00")
        .first()
    )
    if not r1:
        r1 = BidResult(
            bid_ntce_no="20260901-SPA-THNG-01",
            bid_ntce_ord="00",
            bid_ntce_nm="고성능 AI 분석 서버 및 스토리지 구매",
            dminstt_nm="한국지능정보사회진흥원",
            category="Thng",
            sucsf_bid_amt=435_000_000,
            sucsf_bid_rate=87.88,
            bidwinnr_nm="(주)에이아이인프라",
            rl_openg_dt=now - timedelta(days=10),
            collected_at=now,
        )
        e2e_db_session.add(r1)

    e2e_db_session.commit()
    for item in announcements:
        e2e_db_session.refresh(item)

    return announcements


@pytest.fixture
def restore_e2e_bid_rows(e2e_db_session: Session) -> collections.abc.Generator[None, None, None]:
    """시험이 새로 넣은 공고·낙찰·기초금액·제한 행을 시험 종료 시 지웁니다.

    격리 DB 가 세션 범위라, 남은 공고가 뒤이어 도는 화면 시험의 첫 페이지를 채웁니다.
    """
    models = (
        BidAnnouncementLicenseLimit,
        BidAnnouncementParticipationRegion,
        BidBasisAmount,
        BidResult,
        BidAnnouncement,
    )
    prior_ids = {model: {row.id for row in e2e_db_session.query(model.id)} for model in models}
    yield
    e2e_db_session.rollback()
    for model in models:
        e2e_db_session.query(model).filter(model.id.not_in(prior_ids[model])).delete(
            synchronize_session=False
        )
    e2e_db_session.commit()


@pytest.fixture(autouse=True)
def _restore_bid_rows_for_db_tests(request: pytest.FixtureRequest) -> None:
    """DB 를 쓰는 화면 시험은 파일에 표시가 없어도 넣은 행을 지웁니다."""
    if {"e2e_db_session", "live_server_url"} & set(request.fixturenames):
        request.getfixturevalue("restore_e2e_bid_rows")


CORE4_JOURNEY_INDUSTRIES: tuple[tuple[str, str, str], ...] = (
    ("dispatch", "근로자파견사업", "1172"),
    ("security", "경비업", "1164"),
    ("sanitation", "건물위생관리업", "1162"),
    ("job_placement", "직업소개사업", "5603"),
)


def _snapshot_rows(session: Session, model: Any, *criteria: Any) -> list[dict[str, Any]]:
    """모델 행을 컬럼 이름 기준의 순수 사전 목록으로 복사합니다."""
    query = session.query(model)
    for criterion in criteria:
        query = query.filter(criterion)
    return [
        {column.name: getattr(row, column.name) for column in model.__table__.columns}
        for row in query.all()
    ]


@contextlib.contextmanager
def core4_journey_seed(
    session: Session, user_id: int
) -> collections.abc.Iterator[dict[str, BidAnnouncement]]:
    """4개 업종 핵심 여정 시험용 공고와 회원 자격 원자료를 시드하고 종료 시 복구합니다.

    업종마다 공고 1건씩, 면허제한 행은 해당 업종 코드 하나만 둔다. 회원은 4개 업종
    면허를 모두 보유로 신고해 적격심사 판정이 '면허·지역 충족'으로 계산되게 한다.
    종료 시 시드가 건드린 공고·면허제한·참가지역·회원 보유 면허·정량 원자료를
    시드 이전 스냅샷으로 되돌려 다른 E2E 시험에 남지 않게 한다.
    """
    now = utcnow()
    bid_ntce_nos = [f"E2E-CORE4-{code}" for _key, _label, code in CORE4_JOURNEY_INDUSTRIES]
    prior_bids = _snapshot_rows(
        session, BidAnnouncement, BidAnnouncement.bid_ntce_no.in_(bid_ntce_nos)
    )
    prior_limits = _snapshot_rows(
        session,
        BidAnnouncementLicenseLimit,
        BidAnnouncementLicenseLimit.bid_ntce_no.in_(bid_ntce_nos),
    )
    prior_regions = _snapshot_rows(
        session,
        BidAnnouncementParticipationRegion,
        BidAnnouncementParticipationRegion.bid_ntce_no.in_(bid_ntce_nos),
    )
    prior_licenses = _snapshot_rows(
        session, AccountHeldLicense, AccountHeldLicense.user_id == user_id
    )
    prior_facts = _snapshot_rows(
        session, AccountQualificationFact, AccountQualificationFact.user_id == user_id
    )
    scratch_bids: dict[str, BidAnnouncement] = {}

    try:
        for key, label, code in CORE4_JOURNEY_INDUSTRIES:
            bid_ntce_no = f"E2E-CORE4-{code}"
            session.query(BidAnnouncementLicenseLimit).filter_by(
                bid_ntce_no=bid_ntce_no, bid_ntce_ord="00"
            ).delete()
            session.query(BidAnnouncementParticipationRegion).filter_by(
                bid_ntce_no=bid_ntce_no, bid_ntce_ord="00"
            ).delete()
            existing = (
                session.query(BidAnnouncement)
                .filter_by(bid_ntce_no=bid_ntce_no, bid_ntce_ord="00")
                .first()
            )
            if existing is not None:
                session.delete(existing)
            session.commit()

            bid = BidAnnouncement(
                bid_ntce_no=bid_ntce_no,
                bid_ntce_ord="00",
                bid_ntce_nm=f"E2E 4개 업종 여정 {label} 시험 공고",
                dminstt_nm="테스트 수요기관",
                ntce_instt_nm="테스트 공고기관",
                category="Servc",
                presmpt_prce=400_000_000,
                base_amount=400_000_000,
                bid_ntce_dt=now,
                bid_clse_dt=now + timedelta(days=7),
                openg_dt=now + timedelta(days=7, hours=1),
                collected_at=now,
                raw_data={
                    "prearngPrceDcsnMthdNm": "복수예가",
                    "sucsfbidMthdNm": "시설분야용역 적격심사 추정가격 5억원 미만",
                    "sucsfbidLwltRate": "89.995",
                    "srvceDivNm": "일반용역",
                    "totPrdprcNum": "12",
                    "drwtPrdprcNum": "3",
                },
            )
            session.add(bid)
            session.commit()
            session.refresh(bid)
            session.add(
                BidAnnouncementLicenseLimit(
                    bid_ntce_no=bid_ntce_no,
                    bid_ntce_ord="00",
                    lmt_grp_no="1",
                    lmt_sno="1",
                    lcns_lmt_nm=f"{label}/{code}",
                    collected_at=now,
                )
            )
            scratch_bids[key] = bid

        session.query(AccountHeldLicense).filter_by(user_id=user_id).delete()
        for _key, label, code in CORE4_JOURNEY_INDUSTRIES:
            session.add(AccountHeldLicense(user_id=user_id, license_code=code, license_name=label))

        facts = session.query(AccountQualificationFact).filter_by(user_id=user_id).first()
        if facts is None:
            facts = AccountQualificationFact(user_id=user_id)
            session.add(facts)
        facts.credit_grade = "BBB+"
        session.commit()

        bids = dict(scratch_bids)
        for bid in bids.values():
            session.refresh(bid)

        yield bids
    finally:
        session.rollback()
        session.query(BidAnnouncementLicenseLimit).filter(
            BidAnnouncementLicenseLimit.bid_ntce_no.in_(bid_ntce_nos)
        ).delete(synchronize_session=False)
        session.query(BidAnnouncementParticipationRegion).filter(
            BidAnnouncementParticipationRegion.bid_ntce_no.in_(bid_ntce_nos)
        ).delete(synchronize_session=False)
        session.query(BidAnnouncement).filter(BidAnnouncement.bid_ntce_no.in_(bid_ntce_nos)).delete(
            synchronize_session=False
        )
        session.query(AccountHeldLicense).filter_by(user_id=user_id).delete(
            synchronize_session=False
        )
        session.query(AccountQualificationFact).filter_by(user_id=user_id).delete(
            synchronize_session=False
        )
        session.commit()
        session.expunge_all()

        session.add_all(BidAnnouncement(**row) for row in prior_bids)
        session.add_all(BidAnnouncementLicenseLimit(**row) for row in prior_limits)
        session.add_all(BidAnnouncementParticipationRegion(**row) for row in prior_regions)
        session.add_all(AccountHeldLicense(**row) for row in prior_licenses)
        session.add_all(AccountQualificationFact(**row) for row in prior_facts)
        session.commit()


@pytest.fixture
def core4_journey_bids(
    e2e_db_session: Session, e2e_test_user: dict[str, Any]
) -> collections.abc.Generator[dict[str, BidAnnouncement], None, None]:
    """4개 업종 핵심 여정 시험용 공고와 회원 자격 원자료를 시드하고 종료 시 복구합니다."""
    with core4_journey_seed(e2e_db_session, e2e_test_user["id"]) as bids:
        yield bids
