"""
tests/conftest.py

공통 pytest fixture.
 - SKIP_MODEL_LOAD 로 무거운 joblib 로드를 건너뜁니다.
 - isolated_db fixture 로 SQLite 인메모리 DB 를 사용해 쓰기 테스트를 격리합니다.
 - 임베딩은 ChromaDB 내장 함수로 고정합니다. 운영 기본값(Ollama bge-m3)을
   그대로 쓰면 테스트가 로컬 Ollama 에 의존해 CI 에서 깨집니다. 임베딩 배선
   자체는 tests/test_rag_embeddings.py 가 따로 검증합니다.
 - MLOps 웹훅은 빈 값으로 강제합니다. 2026-08-06 에 .env 로 실제 Slack URL 이
   들어오자 재학습 실패/빈 데이터셋 테스트가 운영 채널로 경고를 실제 발신했습니다.
   notifier 의 발신 조건이 URL 존재 여부 하나뿐이므로 여기서 끊습니다.
 - _fast_password fixture 가 PBKDF2 반복 횟수를 1회로 줄입니다.
   Windows CI 에서 pbkdf2_sha256 600,000회 반복이 테스트당 ~4.6초를 균일하게
   소비합니다. macOS 는 OpenSSL 하드웨어 가속으로 47ms 이지만 Windows CPython 은
   약 2,300ms 이며, 회원가입(make_password 1회) 과 로그인(check_password 내부
   make_password 1회) 에서 각 1회씩 호출되므로 합계 ~4.6초가 20개 이상의 테스트에서
   균일하게 나타납니다. 이 fixture 는 암호학적 강도를 검증하지 않는 테스트가
   password hashing 비용을 부담하지 않도록 make_password 와 check_password 를
   1회 반복 버전으로 대체합니다. 운영 코드에는 영향을 주지 않습니다.
 - _fast_fail_local_services fixture 가 로컬 Redis·Ollama 연결을 즉시 실패시킵니다.
   Windows 는 닫힌 localhost 포트 연결이 4.33초 뒤에 실패해 로그인 테스트마다 그만큼 기다렸습니다.
"""

import hashlib
import os
import re
import shutil
import sys
import tempfile
import threading
import uuid
from typing import Any

os.environ.setdefault("SKIP_MODEL_LOAD", "true")
os.environ.setdefault("EMBEDDING_PROVIDER", "default")
# Windows 자식 파이썬의 한글 JSON 출력이 cp1252 로 깨지지 않도록 UTF-8 을 강제합니다.
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("SECRET_KEY", "test-only-secret-key-at-least-32-characters")
# setdefault 가 아니라 대입입니다. 셸에 export 된 값이 있어도 막아야 합니다.
os.environ["MLOPS_WEBHOOK_URL"] = ""
# 로컬 .env 의 운영 설정이 시험 기본값을 바꾸지 않도록 CI 와 같은 값으로 고정합니다.
os.environ["CHATBOT_UI_ENABLED"] = "true"
os.environ["BIZNO_ENCRYPTION_KEY"] = ""
os.environ["COPILOT_PDF_FONT_PATH"] = ""
os.environ["NTS_BIZ_STATUS_SERVICE_KEY"] = ""
# 시험 세션 전체와 백그라운드 스레드·자식 프로세스가 운영·저장소 루트 chroma_db 를
# 열지 않도록 conftest 로드 시점부터 환경변수를 임시 경로로 고정합니다.
_SESSION_CHROMA_ROOT = tempfile.mkdtemp(prefix="bidbox_pytest_chroma_")
os.environ["CHROMA_DB_PATH"] = os.path.join(_SESSION_CHROMA_ROOT, "chroma_db")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts.full_suite_slot import FullSuiteSlotTimeout, acquire_for_pytest
from src.app.core.db import Base, get_db
from src.app.main import app  # 모든 모델이 Base.metadata 에 등록되도록 import
from tests import local_db_guard


@pytest.fixture(autouse=True)
def _track_local_db_guard_markers(request):
    previous = local_db_guard.active_markers
    local_db_guard.active_markers = frozenset(marker.name for marker in request.node.iter_markers())
    try:
        yield
    finally:
        local_db_guard.active_markers = previous


_MIN_PARALLEL_TEST_FILES = 4
_DEFAULT_PARALLEL_WORKER_CAP = 4
_PARALLEL_WORKERS_ENV = "PYTEST_XDIST_WORKERS"


def _count_test_files_upto(directory: str, limit: int) -> int:
    count = 0
    for _root, _dirs, files in os.walk(directory):
        for name in files:
            if name.startswith("test_") and name.endswith(".py"):
                count += 1
                if count >= limit:
                    return count
    return count


def _default_parallel_targets_enough(config: pytest.Config) -> bool:
    args = [str(arg) for arg in (getattr(config, "args", None) or [])]
    if not args:
        return _count_test_files_upto(".", _MIN_PARALLEL_TEST_FILES) >= _MIN_PARALLEL_TEST_FILES
    count = 0
    for arg in args:
        path_part = arg.split("::", 1)[0]
        if os.path.isdir(path_part):
            count += _count_test_files_upto(path_part, _MIN_PARALLEL_TEST_FILES)
        elif os.path.isfile(path_part):
            count += 1
        if count >= _MIN_PARALLEL_TEST_FILES:
            return True
    return False


def _configured_parallel_worker_cap() -> int:
    raw = os.environ.get(_PARALLEL_WORKERS_ENV, "").strip()
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = 0
        if parsed > 0:
            return parsed
    return _DEFAULT_PARALLEL_WORKER_CAP


def _auto_num_workers(config: pytest.Config) -> int:
    cap = _configured_parallel_worker_cap()
    hook = getattr(config, "hook", None)
    if hook is not None:
        try:
            workers = int(hook.pytest_xdist_auto_num_workers(config=config))
        except (AttributeError, TypeError, ValueError):
            workers = 0
        if workers > 0:
            return max(1, min(workers, cap))
    return max(1, min(os.cpu_count() or 1, cap))


def _acquire_full_suite_slot(config: pytest.Config) -> None:
    """전량 시험은 같은 git 공통 디렉터리의 다른 워크트리와 한 번에 하나만 실행합니다.

    단위 시험이 가짜 config 로 pytest_configure 를 직접 부를 때는 실제 저장소 잠금을
    잡지 않도록 실제 pytest Config 인스턴스만 대상으로 합니다.
    """
    if not isinstance(config, pytest.Config):
        return
    if getattr(config, "_full_suite_slot", None) is not None:
        return
    try:
        handle = acquire_for_pytest(config)
    except FullSuiteSlotTimeout as exc:
        print(f"[full_suite_slot] {exc}", file=sys.stderr, flush=True)
        raise pytest.UsageError(str(exc)) from exc
    if handle is not None:
        config._full_suite_slot = handle


_SUITE_SHUFFLE_SEED_ENV = "PYTEST_SUITE_SHUFFLE_SEED"


def _resolve_suite_shuffle_seed(config: pytest.Config) -> int | None:
    """파일 순서를 섞을 씨앗을 환경변수에서 읽고, 무작위 요청이면 구체값을 전파합니다."""
    raw = os.environ.get(_SUITE_SHUFFLE_SEED_ENV, "").strip()
    if not raw:
        config._suite_shuffle_seed = None
        return None
    if raw.lower() == "random":
        seed = int.from_bytes(os.urandom(4), "big")
        os.environ[_SUITE_SHUFFLE_SEED_ENV] = str(seed)
    else:
        try:
            seed = int(raw)
        except ValueError as exc:
            raise pytest.UsageError(
                f"{_SUITE_SHUFFLE_SEED_ENV} 는 정수 또는 random 이어야 합니다: {raw!r}"
            ) from exc
    config._suite_shuffle_seed = seed
    if isinstance(config, pytest.Config) and not hasattr(config, "workerinput"):
        print(f"suite_shuffle_seed={seed}", file=sys.stderr, flush=True)
    return seed


def pytest_configure(config: pytest.Config) -> None:
    """전량 시험은 xdist 기본 병렬로, 작은 실행은 직렬로 돌리고 분배는 파일 단위로 고정합니다.

    정본 전량 시험 명령(`uv run pytest tests/ -q -m "not data_assets"`)의 문자열을 바꾸지
    않기 위해 -n 이 명시되지 않았고 수집 대상 테스트 파일이 충분할 때만 xdist auto 기본값을
    켭니다. 단일 파일 실행은 worker 기동 비용을 물지 않도록 직렬로 남깁니다.

    `tests/test_mysql_concurrency.py` 는 전량 시험에 포함되는 mysql_integration 모듈이며
    모듈 픽스처가 고정 `concurrency_test` 스키마를 DROP/CREATE 합니다. 기본 `load`,
    `loadscope`, `loadgroup` 분배로 한 파일의 항목이 여러 worker 로 나뉘면 worker 별
    모듈 픽스처가 같은 스키마를 경쟁적으로 초기화하고 삭제합니다. 그래서 xdist 병렬
    실행에서는 사용자가 고른 분배 방식과 무관하게 파일 단위 분배(`loadfile`)를 강제합니다.
    """
    _resolve_suite_shuffle_seed(config)
    _acquire_full_suite_slot(config)
    numprocesses = getattr(config.option, "numprocesses", None)
    if (
        numprocesses is None
        and hasattr(config.option, "numprocesses")
        and not hasattr(config, "workerinput")
        and _default_parallel_targets_enough(config)
    ):
        workers = _auto_num_workers(config)
        config.option.numprocesses = workers
        config.option.tx = ["popen"] * workers
        config.option.dist = "loadfile"
        return
    if not numprocesses or numprocesses in {"0", 0}:
        return
    config.option.dist = "loadfile"


def pytest_report_header(config: pytest.Config) -> list[str]:
    seed = getattr(config, "_suite_shuffle_seed", None)
    if seed is None:
        return []
    return [f"suite_shuffle_seed={seed}"]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """환경변수 씨앗이 있을 때만 파일 순서를 섞고 파일 내부 순서는 유지합니다."""
    seed = getattr(config, "_suite_shuffle_seed", None)
    if seed is None or not items:
        return
    file_order = list(dict.fromkeys(str(item.path) for item in items))
    file_order.sort(key=lambda path: hashlib.sha256(f"{seed}:{path}".encode()).digest())
    positions = {path: index for index, path in enumerate(file_order)}
    items.sort(key=lambda item: positions[str(item.path)])


def pytest_unconfigure(config: pytest.Config) -> None:
    """전량 시험 슬롯 잠금을 풀고 격리 ChromaDB 임시 디렉터리를 정리합니다."""
    handle = getattr(config, "_full_suite_slot", None)
    if handle is not None:
        try:
            handle.release()
        finally:
            config._full_suite_slot = None
    shutil.rmtree(_SESSION_CHROMA_ROOT, ignore_errors=True)


# 테스트 전용 결정적 임베딩 차원. chromadb 는 모든 벡터 길이만 같으면 됩니다.
TEST_EMBEDDING_DIMENSION = 32


class DeterministicTestEmbeddingFunction:
    """테스트 전용 결정적 가짜 임베딩 함수.

    chromadb 의 기본 임베딩 함수(ONNXMiniLM_L6_V2)는 첫 호출에 all-MiniLM-L6-v2
    ONNX 모델을 인터넷에서 내려받아 압축을 풀고 ONNX 런타임으로 추론합니다.
    그러면 테스트가 네트워크와 로컬 캐시(~/.cache/chroma)에 의존해, 캐시가 없는
    CI 에서만 다운로드가 일어나고 tar.extractall DeprecationWarning 이 발생했습니다
    (2026-09-22 경고 예산 잡 1 warning 의 출처).

    문자열 SHA-256 해시를 고정 차원 float 벡터로 펼칩니다. 같은 입력에는 항상 같은
    벡터를 주고 네트워크, 파일 다운로드, ONNX 런타임을 쓰지 않습니다. 의미적
    유사도는 없으므로 검색 순위나 거리 값을 단언하는 테스트에는 쓸 수 없습니다
    (현재 그런 테스트는 없습니다).

    chromadb 의 EmbeddingFunction 규약(__call__(self, input) 이 문서 수만큼의 벡터를
    돌려줌)을 그대로 따르므로 운영 경로와 같은 자리에 끼워 넣을 수 있습니다.
    """

    def __init__(self, dimension: int = TEST_EMBEDDING_DIMENSION) -> None:
        self.dimension = dimension

    def __call__(self, input: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in input]

    def _vector(self, text: str) -> list[float]:
        values: list[float] = []
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        while len(values) < self.dimension:
            values.extend(byte / 255.0 for byte in digest)
            if len(values) < self.dimension:
                digest = hashlib.sha256(digest).digest()
        return values[: self.dimension]


_TEST_EMBEDDING_FUNCTION = DeterministicTestEmbeddingFunction()


@pytest.fixture
def deterministic_embedding_function():
    """테스트 전역에서 쓰는 결정적 가짜 임베딩 함수 인스턴스."""
    return _TEST_EMBEDDING_FUNCTION


@pytest.fixture(autouse=True)
def _deterministic_test_embedding(monkeypatch):
    """테스트 중 chromadb 기본 ONNX 임베딩 대신 결정적 가짜를 쓰게 합니다.

    conftest 는 EMBEDDING_PROVIDER 를 default 로 두므로
    src.rag.embeddings.get_embedding_function() 이 None 을 돌려주고, get_collection 은
    embedding_function 을 넘기지 않습니다. 그 자리에서 chromadb 가 기본값으로 끼워
    넣는 ONNXMiniLM_L6_V2 를 이 fixture 가 가짜로 바꿔 끼웁니다.

    get_embedding_function 자체는 건드리지 않습니다. tests/test_rag_embeddings.py 가
    운영 분기(default -> None, ollama 어댑터 선택)를 그대로 검증해야 하므로, 검색
    함수 대신 컬렉션을 여는 chromadb 클라이언트 메서드에서 기본값만 대체합니다.
    클라이언트가 embedding_function 을 명시로 받으면 그대로 둡니다.

    운영 코드는 바뀌지 않으며 이 프로세스의 테스트 실행에만 적용됩니다.
    """
    import functools

    from chromadb.api.client import Client

    def force_deterministic(original):
        @functools.wraps(original)
        def wrapper(self, *args, **kwargs):
            if kwargs.get("embedding_function") is None:
                kwargs["embedding_function"] = _TEST_EMBEDDING_FUNCTION
            return original(self, *args, **kwargs)

        return wrapper

    classes = [Client]
    try:
        from chromadb.api.async_client import AsyncClient
    except ImportError:
        pass
    else:
        classes.append(AsyncClient)

    for cls in classes:
        for name in ("get_collection", "get_or_create_collection", "create_collection"):
            original = getattr(cls, name, None)
            if original is None:
                continue
            monkeypatch.setattr(cls, name, force_deterministic(original))


@pytest.fixture(autouse=True)
def _isolate_process_cache(monkeypatch):
    """모든 테스트가 로컬 Redis 대신 테스트마다 비워지는 메모리 캐시를 쓰게 합니다.

    RAG 캐시 키는 SQL 문자열 해시라 DB 가 달라도 같습니다. 로컬에 Redis 가 떠 있으면
    테스트가 넣은 값을 다음 실행의 테스트와 개발용 앱이 1시간 동안 받아 갑니다
    (2026-09-13 기관명 해석 캐시로 test_rag_engine 두 건이 로컬에서만 실패했고, 전량 실행이
    rag:* 키 116개를 남겼습니다). 특정 캐시 상태가 필요한 테스트는 이 뒤에 다시 덮어씁니다.
    """
    from src.app.core.cache import cache

    monkeypatch.setattr(cache._conn, "_client", None)
    monkeypatch.setattr(cache._conn, "_next_attempt_at", float("inf"))
    monkeypatch.setattr(cache, "_local", {})


@pytest.fixture(autouse=True)
def _isolate_chroma_db_path(tmp_path, monkeypatch):
    """모든 테스트가 운영·저장소 루트 chroma_db 대신 테스트별 임시 경로를 쓰게 합니다.

    2026-12-21 빌더 워크트리 전량 시험 뒤 워크트리 루트에 chroma_db/chroma.sqlite3 가
    새로 생겨 병합 체인 정리가 멈췄습니다. 주 저장소에서 같은 경로를 쓰는 시험은
    운영 벡터DB(bidding_kb, chroma_db/chroma.sqlite3 1.5GB)를 열어 쓸 수 있어
    G1 데이터 무손실 위험이 있습니다. 테스트가 실제 클라이언트를 열어도 임시
    디렉터리에만 쓰도록 settings.CHROMA_DB_PATH 를 테스트마다 돌립니다.
    """
    from src.app.core.config import settings
    from src.rag import chroma_client

    isolated_path = str(tmp_path / "chroma_db")
    # 자식 프로세스(워커·스크립트)도 운영 경로 대신 격리 경로를 보게 합니다.
    monkeypatch.setenv("CHROMA_DB_PATH", isolated_path)
    monkeypatch.setattr(settings, "CHROMA_DB_PATH", isolated_path)
    chroma_client.reset_chroma_client()
    yield
    chroma_client.reset_chroma_client()


@pytest.fixture(autouse=True)
def _isolate_schedule_run_log_db(monkeypatch):
    """스케줄 실행 이력 기록이 운영 MySQL 대신 테스트마다 새 SQLite 로 가게 합니다.

    src/tasks/worker.py 의 `_record_schedule_run` 은 모듈 전역 `SessionLocal` 로 행을
    INSERT 합니다. 이 경로는 FastAPI 의존성 주입을 거치지 않아 `isolated_db` 로도 막히지
    않습니다. 그래서 2026-11-11 에 호스트에서 돈 pytest 실행이 운영 `schedule_run_log`
    에 시험 행을 남겼습니다(2026-11-13 확정: 963행 중 960행이 호스트 워커 ID, 컨테이너
    워커가 남긴 진짜 행은 3행). `ScheduleRunLog` 테이블 하나만 가진 인메모리 SQLite 로
    기본을 격리합니다. 기록 내용을 직접 검증하는 테스트는 이 뒤에 다시 덮어씁니다.
    """
    from src.app.models.schedule_run_log import ScheduleRunLog
    from src.tasks import worker

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine, tables=[ScheduleRunLog.__table__])
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine, expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    yield factory
    engine.dispose()


@pytest.fixture(autouse=True)
def _isolate_promotion_audit_log(tmp_path):
    """승격 감사 로그가 테스트마다 임시 디렉터리로 가게 합니다.

    승격을 부르는 테스트가 audit_log_path 를 넘기지 않으면 src.ml.promotion 의
    기본 경로로 append 되고, 그 기본값이 운영 로그(data/promotion_audit.log)입니다.
    2026-09-21 확인 결과 이 파일 9,245줄 중 9,244줄이 테스트의 test_model 기록이었고,
    마지막 기록 시각이 전량 테스트 실행 시각과 일치했습니다. 테스트가 운영 승격
    이력을 오염시키지 않도록 기본 경로를 임시 디렉터리로 돌립니다.

    scripts/promote_model 은 임포트 시점에 `from src.ml.promotion import AUDIT_LOG_PATH`
    로 값을 **복사**해 argparse 기본값(str)으로 굳혀 둡니다. 원본만 바꾸면 CLI 경로는
    여전히 운영 로그로 가므로 두 이름을 함께 바꿉니다.

    전용 MonkeyPatch 인스턴스를 씁니다. pytest 의 monkeypatch fixture 는 함수 스코프
    동안 공유되어, 테스트가 자기 monkeypatch.undo() 를 부르면(test_promotion_gate 의
    재승격 킬 시뮬레이션이 그렇습니다) 이 격리 패치까지 함께 풀려 운영 로그로 샙니다.

    운영 코드의 기본 경로와 동작은 바꾸지 않습니다. teardown 에서 원래 값으로 복구됩니다.
    """
    from scripts import promote_model
    from src.ml import promotion

    isolated = tmp_path / "promotion_audit.log"
    patcher = pytest.MonkeyPatch()
    patcher.setattr(promotion, "AUDIT_LOG_PATH", isolated)
    patcher.setattr(promote_model, "AUDIT_LOG_PATH", isolated)
    yield
    patcher.undo()


@pytest.fixture(autouse=True)
def _isolate_catboost_train_dir(tmp_path):
    """CatBoost 기본 train_dir(catboost_info)이 저장소 루트에 생기지 않게 막습니다.

    CatBoostRegressor 는 allow_writing_files 기본값이 True 라 fit 할 때 현재 작업
    디렉터리에 catboost_info/ 를 만듭니다. 전량 시험이 워크트리 루트에서 돌면 그
    디렉터리가 ignored 파일로 남아 orca_merge_chain cleanup 이 매번 멈쳤습니다
    (2026-12-21 첫 실사용). 운영 코드(src/ml)의 모델 파라미터는 바꾸지 않고 시험
    프로세스의 생성자 기본값만 임시 디렉터리로 돌립니다.

    테스트가 monkeypatch.undo() 를 불러도 이 격리는 풀리지 않도록 전용
    MonkeyPatch 인스턴스를 씁니다.
    """
    try:
        import catboost
    except ImportError:
        yield
        return
    train_dir = tmp_path / "catboost_info"
    original_init = catboost.CatBoostRegressor.__init__

    def init_without_repo_writes(self, *args, **kwargs):
        kwargs.setdefault("allow_writing_files", False)
        kwargs.setdefault("train_dir", str(train_dir))
        original_init(self, *args, **kwargs)

    patcher = pytest.MonkeyPatch()
    patcher.setattr(catboost.CatBoostRegressor, "__init__", init_without_repo_writes)
    try:
        yield
    finally:
        patcher.undo()


@pytest.fixture(autouse=True)
def _isolate_verification_records(tmp_path_factory):
    """검증 기록이 시험 중 실제 저장소 .cache/verification_records 대신 임시 폴더로 가게 합니다.

    2026-12-23 전량 시험에서 게이트 3 시험이 Path(".") 실제 저장소를 대상으로 mocked
    통과 결과를 서명 기록으로 남긴 사고를 막습니다. 운영 게이트 실행에는
    PYTEST_CURRENT_TEST 가 없어 이 지정 수단이 무시되므로 운영 재사용 조건은 바꾸지
    않습니다. 테스트가 monkeypatch.undo() 를 불러도 격리가 풀리지 않도록 전용
    MonkeyPatch 인스턴스를 씁니다. 자식 프로세스에도 환경변수로 상속됩니다.

    2026-12-23 반려: 기록 폴더를 시험의 tmp_path 안에 두면 tmp_path 가 비어 있어야
    한다는 다른 시험이 실패했습니다. tmp_path 밖에 시험마다 별도 폴더를 만듭니다.
    """
    from pathlib import Path

    project_root = Path(__file__).resolve().parent.parent
    records_dir = tmp_path_factory.mktemp("verification_records")
    patcher = pytest.MonkeyPatch()
    patcher.setenv("ORCA_TEST_VERIFICATION_RECORDS_DIR", str(records_dir))
    patcher.setenv("ORCA_TEST_VERIFICATION_RECORDS_REPO", str(project_root))
    try:
        yield
    finally:
        patcher.undo()


@pytest.fixture(autouse=True)
def _stub_restriction_collection(monkeypatch):
    """collect_bids 가 부르는 면허제한정보·참가가능지역 수집을 기본으로 0건 가짜로 바꿉니다.

    공고·낙찰 수집만 가짜로 바꾼 기존 테스트가 이 두 호출로 실제 조달청 API 에 나갑니다.
    로컬은 .env 인증키로 성공해 통과하고 키가 없는 CI 에서만 실패했습니다(2026-09-14).
    이 호출을 검증하는 테스트는 이 뒤에 다시 덮어씁니다.
    """
    from unittest.mock import AsyncMock

    from src.app.services import collector_service

    monkeypatch.setattr(collector_service, "stream_bid_license_limits", AsyncMock(return_value=0))
    monkeypatch.setattr(
        collector_service, "stream_bid_participation_regions", AsyncMock(return_value=0)
    )


_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@pytest.fixture(autouse=True)
def _fast_fail_local_services(monkeypatch):
    """로컬 Redis·Ollama 연결 시도를 기다리지 않고 즉시 실패시킵니다.

    Windows 는 닫힌 localhost 포트 연결이 약 2초씩 두 주소(::1, 127.0.0.1)로 재시도되어 4.33초 뒤에
    실패합니다. Linux·macOS 는 즉시 실패합니다. 세션 저장소·로그인 제한 등의 RedisConnection 은 5초
    백오프로 다시 붙으려 하는데, Windows 에서는 테스트가 느려 백오프가 거의 매번 지나므로 로그인하는
    테스트마다 4.33초를 기다렸습니다. 2026-09-13 CI(Run 34760809083)에서 Windows pytest 가 7분 52초로
    Ubuntu 2분 24초의 세 배였고, 느린 테스트 상위 25개 중 19개가 4.33초였습니다. 로컬에서 같은 지연을
    흉내 내면 전량 테스트가 90초에서 240초로 늘고 느린 테스트 목록이 CI 와 일치했습니다.
    (0d3ea959 의 PBKDF2 가속 뒤에도 남아 있던 균일 지연입니다.)

    Ollama 도 같아서 챗봇 질의 테스트가 Windows 에서 4~8초였습니다. Ollama 는 설정의 포트 하나만 막고
    MySQL 통합 테스트나 E2E 서버 포트는 건드리지 않습니다.

    CI 매트릭스에는 Redis·Ollama 가 없어 연결은 원래 실패합니다. 실패를 즉시 내는 것만 바꾸므로 동작은
    같습니다. 실제 Redis 에 붙는 테스트는 없고, 재연결 동작 테스트는 redis 모듈 대역을 씁니다.
    """
    import socket
    from urllib.parse import urlparse

    import redis.asyncio.connection
    import redis.connection

    from src.app.core.config import settings

    def refuse(connection) -> bool:
        return str(getattr(connection, "host", "")) in _LOCAL_HOSTS

    sync_connect = redis.connection.AbstractConnection.connect
    async_connect = redis.asyncio.connection.AbstractConnection.connect

    def fast_sync_connect(self, *args, **kwargs):
        if refuse(self):
            raise redis.exceptions.ConnectionError("테스트는 로컬 Redis 에 연결하지 않습니다")
        return sync_connect(self, *args, **kwargs)

    async def fast_async_connect(self, *args, **kwargs):
        if refuse(self):
            raise redis.exceptions.ConnectionError("테스트는 로컬 Redis 에 연결하지 않습니다")
        return await async_connect(self, *args, **kwargs)

    monkeypatch.setattr(redis.connection.AbstractConnection, "connect", fast_sync_connect)
    monkeypatch.setattr(redis.asyncio.connection.AbstractConnection, "connect", fast_async_connect)

    ollama_port = urlparse(settings.OLLAMA_BASE_URL).port
    create_connection = socket.create_connection

    def fast_create_connection(address, *args, **kwargs):
        host, port = address[0], address[1]
        if str(host) in _LOCAL_HOSTS and port == ollama_port:
            raise ConnectionRefusedError("테스트는 로컬 Ollama 에 연결하지 않습니다")
        return create_connection(address, *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", fast_create_connection)


@pytest.fixture(autouse=True)
def _isolate_report_llm_backend(monkeypatch):
    """보고서 시험이 설정에 따라 실제 외부 LLM 백엔드를 만들지 않게 한다.

    운영 보고서 경로는 `_report_llm_backend()` 로 백엔드를 캐시한 뒤 요약을
    생성한다. 개발 환경에 Ollama나 Gemini 설정이 있으면 성공 경로 시험까지
    실제 백엔드에 접근할 수 있으므로, 시험에서는 기본값을 `None` 으로 고정한다.
    LLM 요약을 명시적으로 검증하는 시험은 이 fixture 위에서 가짜 백엔드를
    주입할 수 있다.
    """
    from src.app.api import ui

    def no_backend():
        return None

    no_backend.cache_clear = lambda: None
    monkeypatch.setattr(ui, "_report_llm_backend", no_backend)


@pytest.fixture
def relaxed_extraction_timeout(monkeypatch):
    """실제 추출 스레드를 도는 문서 추출 시험에 제한 시간 여유를 줍니다.

    라우터는 추출을 스레드로 넘기고 운영 예산 10초를 넘으면 422 로 끝냅니다
    (src/app/api/v1/documents.py:44, documents.py:210-213). 그 10초는 운영 요청
    예산이지 시험의 불변 조건이 아닙니다. 모델 파일이 없는 경로도 OCR 엔진을
    만들기 전에 rapidocr 패키지를 import 하며(ocr.py:90), 이 import 는 벽시계
    2초 중 CPU 0.3초로 I/O 대기가 대부분입니다. 전량 시험이 디스크를 함께 쓰는
    상황에서는 같은 import 가 10초를 넘겨 시험이 부하에 흔들렸습니다. 제한 시간만
    시험 안에서 넓히고 단정과 운영 동작은 그대로 둡니다. 제한 시간 동작 자체는
    EXTRACTION_TIMEOUT_SECONDS 를 직접 낮추는 시험이 따로 검증합니다.
    """
    from src.app.api.v1 import documents

    monkeypatch.setattr(documents, "EXTRACTION_TIMEOUT_SECONDS", 60.0)


@pytest.fixture
def isolated_db(monkeypatch):
    """SQLite 인메모리 DB 세션. accounts 등 DB 쓰기 테스트를 격리합니다."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    session = session_factory()

    def override_get_db():
        try:
            yield session
        finally:
            session.close()

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    from src.app.core import security as security_module

    monkeypatch.setattr(security_module, "SessionLocal", session_factory)
    try:
        yield session
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        session.close()
        Base.metadata.drop_all(engine)


@pytest.fixture
def client(isolated_db):
    """isolated_db 위에서 동작하는 TestClient."""
    return TestClient(app)


@pytest.fixture(autouse=True)
def _fast_password(monkeypatch):
    """PBKDF2 반복 횟수를 1회로 줄여 Windows CI 테스트 지연을 제거합니다.

    근거: src/app/core/security.py 의 DEFAULT_ITERATIONS = 600_000 은
    Windows CPython 에서 make_password 호출당 ~2,300ms 를 소비합니다.
    _login() 헬퍼가 signup(make_password 1회) + login(check_password 내부에서
    make_password 1회) 순으로 2회 호출하므로 테스트당 합계 ~4,600ms 가 나타납니다.
    이 지연이 20건 이상의 테스트에서 균일하게 관찰된 CI run 33502305295 의
    4.59~4.63초 구간과 일치합니다.

    make_password 와 check_password 를 사용하는 모듈 두 곳을 모두 패치합니다:
      - src.app.api.v1.accounts: REST API 회원가입/로그인
      - src.app.api.ui: SSR 로그인 페이지

    운영 경로(src.app.core.security)는 패치하지 않아 실제 보안 강도를 유지합니다.
    """
    import base64
    import hashlib
    import hmac
    import secrets

    _ALGORITHM = "pbkdf2_sha256"
    _TEST_ITERATIONS = 1

    def _fast_make_password(
        raw_password: str, salt: str | None = None, iterations: int = _TEST_ITERATIONS
    ) -> str:
        salt = salt or secrets.token_hex(6)
        digest = hashlib.pbkdf2_hmac(
            "sha256", raw_password.encode(), salt.encode(), _TEST_ITERATIONS
        )
        encoded = base64.b64encode(digest).decode().strip()
        return f"{_ALGORITHM}${_TEST_ITERATIONS}${salt}${encoded}"

    def _fast_check_password(raw_password: str, encoded: str) -> bool:
        """저장된 해시의 반복 횟수를 그대로 따라 검증합니다.

        **반복 횟수를 1 로 고정하면 안 됩니다.** 테스트가
        `security.make_password`(600,000회)로 계정을 만들어 두고 이 함수로
        검증하는 경로가 있어(SSR 로그인 10건), 고정하면 전부 401 이 됩니다.
        저장된 값에 적힌 반복 횟수를 쓰면 빠른 해시와 원본 해시를 모두 검증합니다.
        """
        if not encoded or "$" not in encoded:
            return False
        try:
            algorithm, iterations, salt, _hash = encoded.split("$", 3)
        except ValueError:
            return False
        if algorithm != _ALGORITHM:
            return False
        try:
            stored_iterations = int(iterations)
            digest = hashlib.pbkdf2_hmac(
                "sha256", raw_password.encode(), salt.encode(), stored_iterations
            )
        except (TypeError, ValueError):
            return False
        candidate = (
            f"{_ALGORITHM}${stored_iterations}${salt}${base64.b64encode(digest).decode().strip()}"
        )
        return hmac.compare_digest(candidate, encoded)

    import src.app.api.ui as _ui_mod
    import src.app.api.v1.accounts as _accounts_mod

    monkeypatch.setattr(_accounts_mod, "make_password", _fast_make_password)
    monkeypatch.setattr(_accounts_mod, "check_password", _fast_check_password)
    monkeypatch.setattr(_ui_mod, "check_password", _fast_check_password)

    # 테스트 5개 파일이 fixture 안에서 security.make_password 를 직접 불러 계정을
    # 만듭니다. 위 모듈 패치는 API 경로만 덮으므로 그 fixture setup 이 그대로
    # 600,000회를 돌았습니다. Windows CI 에서 setup 하나가 4.26초였습니다
    # (2026-09-01 CI run 33506224151).
    #
    # 원본 모듈의 함수를 빠른 버전으로 바꾸되 **저장 형식(알고리즘$반복수$솔트$해시)은
    # 그대로 유지**합니다. 검증 함수가 저장된 반복 횟수를 따라가므로 두 방식으로 만든
    # 해시가 섞여도 정상 동작합니다.
    import sys

    import src.app.core.security as _security_mod

    _original_make_password = _security_mod.make_password
    monkeypatch.setattr(_security_mod, "make_password", _fast_make_password)

    # `from ... import make_password` 로 가져간 이름은 **가져간 모듈의 네임스페이스에
    # 따로 존재**합니다. 원본 모듈만 패치하면 그 이름은 그대로 600,000회를 돕니다.
    # 2026-09-01 CI 에서 원본 패치 후에도 test_home_list_parity 등의 setup 이 4.30초로
    # 남은 것이 이 때문입니다.
    #
    # 이미 임포트된 테스트 모듈을 훑어 같은 함수를 참조하는 이름만 바꿉니다. 이름이
    # 같아도 다른 함수를 가리키면 건드리지 않습니다.
    for module in list(sys.modules.values()):
        if module is None or not getattr(module, "__name__", "").startswith("tests"):
            continue
        if getattr(module, "make_password", None) is _original_make_password:
            monkeypatch.setattr(module, "make_password", _fast_make_password)


@pytest.fixture(autouse=True)
def _disable_orca_auto_approve(monkeypatch):
    """테스트가 실제 권한 자동 승인 감시기 및 런처 분리 프로세스를 띄우지 않게 막습니다."""
    monkeypatch.setenv("ORCA_DISABLE_AUTO_APPROVE", "1")

    import subprocess
    from pathlib import Path
    from unittest.mock import MagicMock

    import scripts.orca_worker_launch_common as _launch_common

    orig_spawn = _launch_common.spawn_permission_setup
    _SENTINEL = object()

    def safe_spawn(
        launcher_script: str | Path,
        terminal: str,
        model: str,
        *,
        log_path: Path = Path(".orca/permission_setup.log"),
        popen=_SENTINEL,
    ):
        if popen is _SENTINEL or popen is subprocess.Popen:
            mock_proc = MagicMock()
            mock_proc.pid = 99999
            return mock_proc
        return orig_spawn(launcher_script, terminal, model, log_path=log_path, popen=popen)

    monkeypatch.setattr(_launch_common, "spawn_permission_setup", safe_spawn)
    if (
        hasattr(_launch_common.schedule_permission_setup, "__kwdefaults__")
        and _launch_common.schedule_permission_setup.__kwdefaults__
    ):
        monkeypatch.setitem(
            _launch_common.schedule_permission_setup.__kwdefaults__, "spawn_fn", safe_spawn
        )


class _InMemoryRateLimitPipeline:
    def __init__(self, outer: "InMemoryRedis") -> None:
        self.outer = outer
        self.ops: list[tuple[str, tuple]] = []

    def incr(self, key: str, amount: int = 1) -> "_InMemoryRateLimitPipeline":
        self.ops.append(("incr", (key, amount)))
        return self

    def expire(self, key: str, time: int) -> "_InMemoryRateLimitPipeline":
        self.ops.append(("expire", (key, time)))
        return self

    def execute(self) -> list[int]:
        results: list[int] = []
        for op, args in self.ops:
            if op == "incr":
                key, amount = args
                results.append(self.outer.incr(key, amount))
            elif op == "expire":
                key, ttl = args
                self.outer.expire(key, ttl)
                results.append(1)
        self.ops.clear()
        return results


class InMemoryRedis:
    """세션 명령과 제한기 Lua 스크립트를 따르는 공용 인메모리 Redis 대역."""

    def __init__(
        self,
        store: dict[str, str] | None = None,
        ttls: dict[str, int] | None = None,
        now_fn=None,
        default: str | None = None,
    ) -> None:
        self.store: dict[str, str] = dict(store or {})
        self.zsets: dict[str, dict[str, float]] = {}
        self.default = default
        self.now_fn = now_fn
        self.ttls: dict[str, int] = (
            {} if now_fn is not None else {key: int(value) for key, value in (ttls or {}).items()}
        )
        self.deadlines: dict[str, float] = {}
        if now_fn is not None:
            for key, value in (ttls or {}).items():
                self.deadlines[key] = float(now_fn()) + float(value)
        self.before_set: Any = None
        self.before_eval: Any = None
        self._lock = threading.RLock()

    def _now(self) -> float:
        return float(self.now_fn()) if self.now_fn is not None else 0.0

    def _expired(self, key: str) -> bool:
        if self.now_fn is None:
            return False
        deadline = self.deadlines.get(key)
        return deadline is not None and deadline <= self._now()

    def _purge_if_expired(self, key: str) -> bool:
        if self._expired(key):
            self.delete(key)
            return True
        return False

    def get(self, key: str) -> str | None:
        if self._purge_if_expired(key):
            return None
        if key in self.store:
            return self.store[key]
        return self.default

    def exists(self, key: str) -> int:
        if self._purge_if_expired(key):
            return 0
        if key in self.store or key in self.zsets:
            return 1
        return 1 if self.default is not None else 0

    def ttl(self, key: str) -> int:
        if self._purge_if_expired(key):
            return -2
        if key not in self.store and key not in self.zsets:
            return -2 if self.default is None else -1
        if self.now_fn is not None:
            deadline = self.deadlines.get(key)
            if deadline is None:
                return -1
            return int(deadline - self._now())
        return int(self.ttls.get(key, -1))

    def zadd(self, key: str, score: float, member: str) -> int:
        self._purge_if_expired(key)
        zset = self.zsets.setdefault(key, {})
        zset[str(member)] = float(score)
        return 1

    def zcard(self, key: str) -> int:
        self._purge_if_expired(key)
        return len(self.zsets.get(key, {}))

    def zscore(self, key: str, member: str) -> float | None:
        self._purge_if_expired(key)
        zset = self.zsets.get(key)
        if zset is None:
            return None
        return zset.get(str(member))

    def zrem(self, key: str, *members: str) -> int:
        self._purge_if_expired(key)
        zset = self.zsets.get(key)
        if zset is None:
            return 0
        removed = 0
        for member in members:
            if str(member) in zset:
                del zset[str(member)]
                removed += 1
        if not zset:
            self.zsets.pop(key, None)
            self.ttls.pop(key, None)
            self.deadlines.pop(key, None)
        return removed

    def zremrangebyscore(self, key: str, min_score: float, max_score: float) -> int:
        self._purge_if_expired(key)
        zset = self.zsets.get(key)
        if zset is None:
            return 0
        doomed = [
            member
            for member, score in zset.items()
            if (min_score == float("-inf") or score >= min_score) and score <= max_score
        ]
        for member in doomed:
            del zset[member]
        if not zset:
            self.zsets.pop(key, None)
            self.ttls.pop(key, None)
            self.deadlines.pop(key, None)
        return len(doomed)

    def set(
        self,
        key: str,
        value: Any,
        ex: int | None = None,
        nx: bool = False,
        xx: bool = False,
        keepttl: bool = False,
    ) -> bool:
        if self.before_set is not None:
            self.before_set(key)
        if self._purge_if_expired(key):
            pass
        if xx and key not in self.store:
            return False
        if nx and key in self.store:
            return False
        self.zsets.pop(key, None)
        self.store[key] = str(value)
        if ex is not None:
            if self.now_fn is not None:
                self.deadlines[key] = self._now() + int(ex)
            else:
                self.ttls[key] = int(ex)
        elif not keepttl:
            self.ttls.pop(key, None)
            self.deadlines.pop(key, None)
        return True

    def setex(self, key: str, time: int, value: Any) -> bool:
        self.zsets.pop(key, None)
        self.store[key] = str(value)
        if self.now_fn is not None:
            self.deadlines[key] = self._now() + int(time)
        else:
            self.ttls[key] = int(time)
        return True

    def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            removed_store = self.store.pop(key, None) is not None
            removed_zset = self.zsets.pop(key, None) is not None
            if removed_store or removed_zset:
                deleted += 1
            self.ttls.pop(key, None)
            self.deadlines.pop(key, None)
        return deleted

    def incr(self, key: str, amount: int = 1) -> int:
        self._purge_if_expired(key)
        current = int(self.store.get(key, "0"))
        new_value = current + amount
        self.store[key] = str(new_value)
        return new_value

    def decr(self, key: str, amount: int = 1) -> int:
        return self.incr(key, -amount)

    def expire(self, key: str, time: int) -> bool:
        if self._purge_if_expired(key):
            return False
        if key not in self.store and key not in self.zsets:
            return False
        if self.now_fn is not None:
            self.deadlines[key] = self._now() + int(time)
        else:
            self.ttls[key] = int(time)
        return True

    def pipeline(self) -> _InMemoryRateLimitPipeline:
        return _InMemoryRateLimitPipeline(self)

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        if self.before_eval is not None:
            self.before_eval(script, numkeys)
        keys = [str(key) for key in keys_and_args[:numkeys]]
        args = [str(arg) for arg in keys_and_args[numkeys:]]
        with self._lock:
            return self._eval_locked(script, numkeys, keys, args)

    def _eval_locked(self, script: str, numkeys: int, keys: list[str], args: list[str]) -> Any:
        from src.app.core import security

        quota_script = getattr(security, "_QUOTA_ACQUIRE_SCRIPT", None)
        failure_script = getattr(security, "_LOGIN_FAILURE_SCRIPT", None)
        success_script = getattr(security, "_LOGIN_SUCCESS_SCRIPT", None)
        if "ZCARD" in script and "ZADD" in script:
            attempt_id = args[0]
            window = int(args[1])
            limits = [int(arg) for arg in args[2:]]
            axes = numkeys // 2
            for axis in range(axes):
                zkey = keys[axis * 2]
                count = self.zcard(zkey)
                if count >= limits[axis]:
                    return [0, axis + 1, count]
            result = [1]
            for axis in range(axes):
                zkey = keys[axis * 2]
                seqkey = keys[axis * 2 + 1]
                count = self.zcard(zkey)
                score = self.incr(seqkey)
                self.zadd(zkey, score, attempt_id)
                if count == 0 or self.ttl(zkey) < 0:
                    self.expire(zkey, window)
                    self.expire(seqkey, window)
                else:
                    z_ttl = self.ttl(zkey)
                    seq_ttl = self.ttl(seqkey)
                    if seq_ttl < 0 or (z_ttl >= 0 and seq_ttl < z_ttl):
                        self.expire(seqkey, z_ttl)
                result.append(score)
            return result
        if "ZSCORE" in script and "ZADD" in script:
            attempt_id = args[0]
            window = int(args[1])
            for index in range(0, len(keys), 2):
                zkey = keys[index]
                seqkey = keys[index + 1]
                if self.zscore(zkey, attempt_id) is not None:
                    self.expire(zkey, window)
                    self.expire(seqkey, window)
                else:
                    score = self.incr(seqkey)
                    self.zadd(zkey, score, attempt_id)
                    self.expire(zkey, window)
                    self.expire(seqkey, window)
            return 1
        if "ZREMRANGEBYSCORE" in script:
            attempt_id = args[0]
            account_index = int(args[1])
            account_score = int(args[2])
            for index, zkey in enumerate(keys, start=1):
                if index == account_index and account_score >= 0:
                    if self.zscore(zkey, attempt_id) is not None:
                        self.zremrangebyscore(zkey, float("-inf"), account_score)
                else:
                    self.zrem(zkey, attempt_id)
            return 1
        if quota_script is not None and script == quota_script:
            limits = [int(arg) for arg in args[:numkeys]]
            window = int(args[numkeys])
            for index, (key, limit) in enumerate(zip(keys, limits, strict=True), start=1):
                current = int(self.get(key) or "0")
                if current >= limit:
                    return [0, index, current]
            result = [1]
            for key in keys:
                updated = self.incr(key)
                if updated == 1 or self.ttl(key) < 0:
                    self.expire(key, window)
                result.append(updated)
            return result
        if failure_script is not None and script == failure_script:
            window = int(args[0])
            for key in keys:
                if self.exists(key) == 1:
                    self.expire(key, window)
                else:
                    self.store[key] = "1"
                    if self.now_fn is not None:
                        self.deadlines[key] = self._now() + window
                    else:
                        self.ttls[key] = window
            return 1
        if success_script is not None and script == success_script:
            account_index = int(args[0])
            account_subtract = int(args[1])
            for index, key in enumerate(keys, start=1):
                current = int(self.get(key) or "0")
                if index == account_index:
                    if account_subtract < 0 or current <= account_subtract:
                        self.delete(key)
                    else:
                        self.decr(key, account_subtract)
                elif current <= 1:
                    self.delete(key)
                else:
                    self.decr(key, 1)
            return 1
        if "redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])" in script:
            key = keys[0]
            generation = int(args[0])
            ttl = int(args[1])
            raw = self.get(key)
            if raw is not None:
                try:
                    if int(raw) >= generation:
                        return int(raw)
                except ValueError:
                    pass
            self.set(key, str(generation), ex=ttl)
            return generation
        if "redis.call('SETEX', KEYS[1]" in script:
            key = keys[0]
            generation = int(args[0])
            ttl = int(args[1])
            raw = self.get(key)
            if raw is not None:
                try:
                    if int(raw) >= generation:
                        return 1
                except ValueError:
                    pass
            self.setex(key, ttl, str(generation))
            return 1
        raise NotImplementedError("공용 인메모리 Redis 대역이 모르는 Lua 스크립트입니다.")


class StubRedisConnection:
    """RedisConnection 계약(client/invalidate)을 만족하는 공용 시험 대역."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.invalidations: list[BaseException] = []

    def client(self) -> Any:
        return self._client

    def invalidate(self, exc: BaseException | None = None) -> None:
        if exc is not None:
            self.invalidations.append(exc)


class FailingRedis(InMemoryRedis):
    """모든 eval 호출을 Redis 장애로 실패시키는 공용 대역."""

    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any:
        raise RuntimeError("redis 장애 대역")


def _empty_process_rows() -> list[dict[str, object]]:
    """시험용 호스트 프로세스 목록 대역. 부하가 없는 호스트와 같게 봅니다."""
    return []


@pytest.fixture(autouse=True)
def _isolate_quiet_host_guard(request, monkeypatch):
    """측정 스크립트 공용 무부하 검사기를 호스트 상태에서 떼어냅니다.

    검사기는 측정을 시작하기 전에 실제 ps(Windows 는 powershell) 목록을 읽어
    다른 pytest·mypy·vitest 프로세스가 있으면 SystemExit(3) 으로 거부합니다.
    시험은 측정 본체만 확인하므로, 다른 워크트리가 pytest 를 돌리는 동안
    benchmark_*/measure_* 의 main 을 부르는 시험이 호스트 사정으로 깨졌습니다.
    여기서 프로세스 목록 수집 함수를 빈 목록으로 바꿔 시험을 호스트에서
    분리합니다. 검사기 자체의 판정 규칙은 그대로라, 부하 목록을 인자로 주는
    시험(tests/test_measurement_quiet_guard_20261129.py)은 영향을 받지 않습니다.

    실제 ps 를 확인해야 하는 시험은 real_quiet_guard 마커로 엽니다.
    """
    if request.node.get_closest_marker("real_quiet_guard") is not None:
        return

    import scripts.measurement_quiet_guard as guard

    monkeypatch.setattr(guard, "_collect_process_rows", _empty_process_rows)


@pytest.fixture(autouse=True)
def _reset_login_rate_limit(monkeypatch):
    """로그인 시도 제한 상태를 인메모리 대역으로 격리합니다.

    실제 Redis 에 scan/delete 를 실행하지 않고, 테스트마다 격리된 인메모리
    client 대역을 login_rate_limiter._conn.client 에 주입하여 테스트 간 누적 간섭을
    차단하고 불필요한 네트워크 지연을 방지합니다.
    테스트가 자체적으로 mock_redis_for_rate_limit 이나 client=None 으로 재패치할 수 있으며,
    teardown 시 monkeypatch 가 원래 상태로 복구합니다.
    """
    from src.app.core.security import login_rate_limiter

    fake_client = InMemoryRedis()
    monkeypatch.setattr(login_rate_limiter._conn, "client", lambda: fake_client)
    return fake_client


# MySQL 고유 결함(UNION 콜레이션, 방언 함수)을 실제 MySQL 8 에서 시험하는
# `mysql_real` 표지용 공용 픽스처. 운영 스키마(`procurement`)는 건드리지 않고
# `test_mysql_real_*` 전용 스키마를 만들어 시험이 끝나면 DROP 합니다.
MYSQL_REAL_SCHEMA_PREFIX = "test_mysql_real_"
_MYSQL_REAL_SCHEMA_NAME_RE = re.compile(rf"^{MYSQL_REAL_SCHEMA_PREFIX}[0-9a-f]{{12}}$")
_MYSQL_REAL_FORBIDDEN_SCHEMAS = frozenset({"procurement", "mysql", "information_schema"})
# 운영 테이블 정의를 ORM 모델에서 그대로 복제한다. 외래키 참조 대상이 먼저 오도록 정렬했습니다.
MYSQL_REAL_TABLES = (
    "accounts_customuser",
    "bid_attachment_files",
    "account_bid_preferences",
    "account_held_licenses",
    "bid_risk_findings",
    "bid_announcement_license_limits",
    "bid_announcement_participation_regions",
    "notice_method_reclassifications",
)


def _local_mysql_settings_url() -> URL | None:
    """MYSQL_TEST_URL 이 없을 때 로컬 MySQL 설정을 전용 스키마 서버 URL 로 씁니다.

    운영 스키마 이름(procurement 등)으로는 접속하지 않도록 `mysql` 스키마로 바꾸고,
    원격 호스트를 가리키는 운영 접속 정보는 쓰지 않습니다. SQLite URL 은 돌려주지
    않으므로 mysql_real 시험이 SQLite 로 대신 돌지 않습니다.
    """
    try:
        from src.app.core.config import settings
    except Exception:
        return None
    raw = getattr(settings, "DATABASE_URL", "") or ""
    if not raw:
        return None
    try:
        url = make_url(raw)
    except Exception:
        return None
    if url.get_backend_name() != "mysql":
        return None
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    return url.set(database="mysql")


def _mysql_real_server_url() -> URL:
    raw = os.getenv("MYSQL_TEST_URL")
    if raw:
        url = make_url(raw)
    else:
        local_url = _local_mysql_settings_url()
        if local_url is None:
            pytest.skip(
                "MYSQL_TEST_URL 이 없고 로컬 MySQL DATABASE_URL 도 없어 "
                "mysql_real 테스트를 건너뜁니다."
            )
        url = local_url
    if url.get_backend_name() != "mysql":
        pytest.skip("MySQL 접속 URL 이 MySQL 방언이 아니어서 mysql_real 테스트를 건너뜁니다.")
    return url


def _unique_mysql_real_schema_name() -> str:
    name = f"{MYSQL_REAL_SCHEMA_PREFIX}{uuid.uuid4().hex[:12]}"
    if name in _MYSQL_REAL_FORBIDDEN_SCHEMAS or not _MYSQL_REAL_SCHEMA_NAME_RE.fullmatch(name):
        raise RuntimeError(f"mysql_real 전용 스키마 이름이 형식과 다릅니다: {name}")
    return name


def _drop_mysql_real_schema(engine: Engine, schema_name: str) -> None:
    """전용 접두 스키마만 DROP 합니다. 운영 스키마 보호용 가드."""
    if schema_name in _MYSQL_REAL_FORBIDDEN_SCHEMAS or not _MYSQL_REAL_SCHEMA_NAME_RE.fullmatch(
        schema_name
    ):
        raise RuntimeError(f"mysql_real 전용 스키마가 아니면 DROP 할 수 없습니다: {schema_name}")
    with engine.begin() as connection:
        connection.execute(text(f"DROP DATABASE IF EXISTS `{schema_name}`"))


@pytest.fixture(scope="session")
def mysql_real_server_engine() -> Engine:
    """MYSQL_TEST_URL 이 가리키는 MySQL 서버 연결. 없으면 명시적 사유로 skip 합니다."""
    url = _mysql_real_server_url()
    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"MySQL 인스턴스에 접속할 수 없어 mysql_real 테스트를 건너뜁니다: {exc}")
    if engine.dialect.name != "mysql":
        engine.dispose()
        pytest.skip("연결된 방언이 MySQL 이 아니어서 mysql_real 테스트를 건너뜁니다.")
    yield engine
    engine.dispose()


@pytest.fixture
def mysql_real_schema_engine(mysql_real_server_engine: Engine) -> Engine:
    """운영 테이블 정의를 복제한 `test_mysql_real_*` 전용 스키마 엔진을 만듭니다."""
    schema_name = _unique_mysql_real_schema_name()
    with mysql_real_server_engine.begin() as connection:
        connection.execute(
            text(
                f"CREATE DATABASE `{schema_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        )
    schema_engine = create_engine(
        mysql_real_server_engine.url.set(database=schema_name),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )
    try:
        for table_name in MYSQL_REAL_TABLES:
            Base.metadata.tables[table_name].create(schema_engine, checkfirst=False)
        yield schema_engine
    finally:
        schema_engine.dispose()
        _drop_mysql_real_schema(mysql_real_server_engine, schema_name)
