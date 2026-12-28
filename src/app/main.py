import asyncio
import logging
import sys
import time
import types
from collections.abc import Mapping, Sequence, Set
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any, TypedDict, Union, get_args, get_origin
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.responses import Response
from starlette.types import Scope

from src.app.api.ui import require_chatbot_ui_access
from src.app.api.ui import router as ui_router
from src.app.api.v1.accounts import router as accounts_router
from src.app.api.v1.automation import router as automation_router
from src.app.api.v1.bids import router as bids_router
from src.app.api.v1.chatbot import router as chatbot_router
from src.app.api.v1.copilot import router as copilot_router
from src.app.api.v1.documents import router as documents_router
from src.app.api.v1.evaluations import router as evaluations_router
from src.app.api.v1.health import _safe_failure_detail, warmup_state
from src.app.api.v1.health import router as health_router
from src.app.api.v1.predictions import router as predictions_router
from src.app.api.v1.reports import router as reports_router
from src.app.core.config import Settings, get_app_version, settings
from src.app.core.csp import ContentSecurityPolicyMiddleware
from src.app.core.logging_config import DEFAULT_DATE_FORMAT, DEFAULT_LOG_FORMAT, configure_logging
from src.app.core.origin_guard import (
    LOCAL_DEV_ORIGINS as LOCAL_DEV_ORIGINS,
)
from src.app.core.origin_guard import OriginGuardMiddleware, effective_cors_origins
from src.app.core.templating import STATIC_VERSION_QUERY

APP_DIR = Path(__file__).resolve().parent

configure_logging()
logger = logging.getLogger(__name__)

STATIC_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
STATIC_REVALIDATE_CACHE = "no-cache"

_VALIDATION_LOC_REDACTED = "<key>"
_VALIDATION_LOC_SOURCES = frozenset({"body", "query", "path", "header", "cookie"})
_VALIDATION_UNKNOWN_PATH = "<unknown>"


def _field_annotation(field: Any) -> Any:
    field_info = getattr(field, "field_info", None)
    annotation = getattr(field_info, "annotation", None) if field_info is not None else None
    if annotation is None:
        annotation = getattr(field, "annotation", None)
    if annotation is None:
        annotation = getattr(field, "type_", None)
    return annotation


def _model_fields_for_validation(model: type[BaseModel]) -> dict[str, list[Any]]:
    fields: dict[str, list[Any]] = {}
    for field_name, field in model.model_fields.items():
        annotation = getattr(field, "annotation", None)
        keys = {field_name}
        alias = getattr(field, "alias", None)
        if isinstance(alias, str):
            keys.add(alias)
        validation_alias = getattr(field, "validation_alias", None)
        if isinstance(validation_alias, str):
            keys.add(validation_alias)
        for choice in getattr(validation_alias, "choices", ()) or ():
            if isinstance(choice, str):
                keys.add(choice)
        for key in keys:
            fields.setdefault(key, []).append(annotation)
    return fields


def _add_named_field(fields: dict[str, list[Any]], field: Any, annotation: Any) -> None:
    for attr in ("name", "alias"):
        value = getattr(field, attr, None)
        if isinstance(value, str):
            fields.setdefault(value, []).append(annotation)


def _validation_roots_from_dependant(dependant: Any) -> dict[str, tuple[str, Any]]:
    by_source: dict[str, dict[str, list[Any]]] = {source: {} for source in _VALIDATION_LOC_SOURCES}
    body_params: list[tuple[Any, Any]] = []
    seen: set[int] = set()

    def walk(current: Any) -> None:
        if current is None or id(current) in seen:
            return
        seen.add(id(current))
        for attr, source in (
            ("path_params", "path"),
            ("query_params", "query"),
            ("header_params", "header"),
            ("cookie_params", "cookie"),
            ("body_params", "body"),
        ):
            for field in getattr(current, attr, None) or []:
                annotation = _field_annotation(field)
                if source == "body":
                    body_params.append((field, annotation))
                else:
                    _add_named_field(by_source[source], field, annotation)
        for dependency in getattr(current, "dependencies", None) or []:
            walk(getattr(dependency, "dependant", dependency))

    walk(dependant)
    roots: dict[str, tuple[str, Any]] = {}
    for source in ("query", "path", "header", "cookie"):
        roots[source] = ("fields", by_source[source])
    if len(body_params) == 1:
        field, annotation = body_params[0]
        field_info = getattr(field, "field_info", None)
        embedded = bool(getattr(field_info, "embed", False))
        if not embedded:
            roots["body"] = ("types", [annotation])
        else:
            single_body_fields: dict[str, list[Any]] = {}
            _add_named_field(single_body_fields, field, annotation)
            roots["body"] = ("fields", single_body_fields)
    elif body_params:
        multi_body_fields: dict[str, list[Any]] = {}
        for field, annotation in body_params:
            _add_named_field(multi_body_fields, field, annotation)
        roots["body"] = ("fields", multi_body_fields)
    else:
        roots["body"] = ("fields", {})
    return roots


def _build_validation_roots(request: Request) -> dict[str, tuple[str, Any]]:
    dependant = getattr(request.scope.get("route"), "dependant", None)
    if dependant is None:
        return {source: ("fields", {}) for source in _VALIDATION_LOC_SOURCES}
    return _validation_roots_from_dependant(dependant)


def _expand_validation_annotations(annotations: list[Any]) -> list[Any]:
    expanded: list[Any] = []
    stack = list(reversed(annotations))
    seen: set[int] = set()
    while stack:
        annotation = stack.pop()
        marker = id(annotation)
        if marker in seen:
            continue
        seen.add(marker)
        origin = get_origin(annotation)
        args = get_args(annotation)
        if origin is Annotated:
            if args:
                stack.append(args[0])
            continue
        if origin is Union or origin is types.UnionType:
            stack.extend(reversed(args))
            continue
        expanded.append(annotation)
    return expanded


def _is_mapping_annotation(annotation: Any) -> bool:
    origin = get_origin(annotation)
    candidate = origin if origin is not None else annotation
    return isinstance(candidate, type) and issubclass(candidate, Mapping)


def _is_sequence_annotation(annotation: Any) -> bool:
    origin = get_origin(annotation)
    candidate = origin if origin is not None else annotation
    if not isinstance(candidate, type):
        return False
    if issubclass(candidate, (str, bytes, bytearray, memoryview, Mapping)):
        return False
    return issubclass(candidate, (Sequence, Set))


def _sequence_element_annotations(annotation: Any) -> list[Any]:
    args = get_args(annotation)
    elements = [arg for arg in args if arg is not Ellipsis]
    if not elements:
        return [Any]
    return elements


def _advance_validation_node(
    node: tuple[str, Any], segment: Any
) -> tuple[bool, tuple[str, Any] | None]:
    kind, payload = node
    if kind == "fields":
        if isinstance(segment, str) and segment in payload:
            return True, ("types", list(payload[segment]))
        return False, None
    kept: list[Any] = []
    for annotation in _expand_validation_annotations(payload):
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            fields = _model_fields_for_validation(annotation)
            if isinstance(segment, str) and segment in fields:
                kept.extend(fields[segment])
            continue
        if _is_mapping_annotation(annotation):
            continue
        if (
            _is_sequence_annotation(annotation)
            and isinstance(segment, int)
            and not isinstance(segment, bool)
        ):
            kept.extend(_sequence_element_annotations(annotation))
    if kept:
        return True, ("types", kept)
    return False, None


def _sanitize_validation_error(error: Any, roots: dict[str, tuple[str, Any]]) -> dict[str, Any]:
    raw_loc = list(error.get("loc", []))
    loc: list[Any] = []
    discarded: list[str] = []
    if raw_loc:
        source = raw_loc[0]
        if isinstance(source, str) and source in _VALIDATION_LOC_SOURCES:
            loc.append(source)
            node: tuple[str, Any] | None = roots.get(source, ("fields", {}))
            index = 1
            while index < len(raw_loc):
                segment = raw_loc[index]
                kept, next_node = (
                    _advance_validation_node(node, segment) if node is not None else (False, None)
                )
                if kept and next_node is not None:
                    loc.append(segment)
                    node = next_node
                    index += 1
                    continue
                loc.append(_VALIDATION_LOC_REDACTED)
                discarded.extend(
                    value for value in raw_loc[index:] if isinstance(value, str) and value
                )
                break
        else:
            loc.append(_VALIDATION_LOC_REDACTED)
            discarded.extend(value for value in raw_loc[1:] if isinstance(value, str) and value)
    msg = str(error.get("msg") or "")
    for value in sorted(set(discarded), key=len, reverse=True):
        msg = msg.replace(value, _VALIDATION_LOC_REDACTED)
    return {"type": error.get("type"), "loc": loc, "msg": msg}


class VersionedStaticFiles(StaticFiles):
    """정적 파일 응답에 버전 쿼리 유무별 Cache-Control 을 답니다.

    템플릿의 url_for 가 붙인 ?v=<버전> 요청은 파일이 바뀌면 URL 이 바뀌므로
    장기 캐시가 안전합니다. 버전이 없는 요청은 브라우저 경험적 캐시로 옛
    파일이 남지 않도록 매번 재검증하게 합니다. 다른 경로의 헤더는 건드리지
    않습니다.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        query = parse_qs(scope.get("query_string", b"").decode("latin1"), keep_blank_values=True)
        response.headers["Cache-Control"] = (
            STATIC_IMMUTABLE_CACHE if STATIC_VERSION_QUERY in query else STATIC_REVALIDATE_CACHE
        )
        return response


async def _warm_llm_backend() -> None:
    """로컬 LLM 을 미리 올려 첫 질의가 모델 로드 비용을 내지 않게 합니다.

    2026-08-05 실측에서 콜드 첫 토큰 11.92초, 웜 0.61초였습니다. Phase 7 의
    SSE 첫 토큰 미달(P95 11.06초)은 프리필이 아니라 이 로드 시간이었습니다.

    기동을 막지 않도록 배경 태스크로 돌립니다. 예열이 늦어도 서비스는 정상이며,
    실패해도 첫 질의가 느려질 뿐입니다.
    """
    if not settings.LLM_WARMUP_ON_STARTUP:
        warmup_state.mark_llm_done(skipped=True)
        return
    from src.rag.llm import build_backend

    try:
        backend = await asyncio.to_thread(build_backend)
        if backend is None:
            logger.warning("LLM 백엔드가 없어 예열을 건너뜁니다.")
            warmup_state.mark_llm_done(success=False, error="no_backend")
            return
        success = await asyncio.to_thread(backend.warmup)
        warmup_state.mark_llm_done(success=bool(success))
    except Exception as exc:
        logger.warning("LLM 예열 실패: %s", exc)
        warmup_state.mark_llm_done(success=False, error=_safe_failure_detail(exc))


async def _warm_predictor() -> None:
    """예측 모델을 미리 올려 기동 직후 요청이 로드 비용을 내지 않게 합니다.

    2026-08-06 실측입니다. 기동 직후 100회에서 P95 164.1ms 로 목표 100ms 를
    넘겼으나, 같은 부하를 예열 뒤에 다시 주니 P95 16.4ms 였습니다. 꼬리 전부가
    첫 요청들이 문 모델 로드 비용이었습니다.

    LLM 예열과 같은 이유로 배경 태스크입니다. 실패해도 첫 요청이 지연 로드로 처리합니다.
    """
    import os

    if os.getenv("SKIP_MODEL_LOAD", "false").lower() == "true":
        logger.info("event=predictor_warmup, status=skipped, elapsed_ms=0.00")
        warmup_state.mark_predictor_done(skipped=True)
        return

    from src.ml.model_registry import ModelRegistry

    t_start = time.perf_counter()
    try:
        count = await asyncio.to_thread(ModelRegistry.load_all_models)
        elapsed_ms = max(0.0, (time.perf_counter() - t_start) * 1000.0)
        logger.info(
            "event=predictor_warmup, status=success, elapsed_ms=%.2f, models_loaded=%d",
            elapsed_ms,
            count if isinstance(count, int) else 0,
        )
        warmup_state.mark_predictor_done(success=True)
    # 예열은 부가 기능입니다. 실패해도 첫 요청이 지연 로드로 처리합니다.
    except Exception as exc:
        elapsed_ms = max(0.0, (time.perf_counter() - t_start) * 1000.0)
        logger.warning(
            "event=predictor_warmup, status=failed, elapsed_ms=%.2f, error=%s",
            elapsed_ms,
            exc,
        )
        warmup_state.mark_predictor_done(success=False, error=_safe_failure_detail(exc))


async def _warm_vector_search() -> None:
    """ChromaDB 컬렉션과 임베딩 경로를 미리 예열합니다.

    2026-09-01 컨테이너 실측입니다. 프로세스 첫
    `retrieve_semantic_context` 가 13,142ms 였고 이후 46~56ms 였습니다. 비용은
    HNSW 인덱스 적재(첫 질의 4.7초)와 Ollama 임베딩 첫 연결에 몰려 있으며,
    두 번째 요청부터는 사라집니다.

    `keep_alive` 는 Ollama 모델 상주만 보장합니다. ChromaDB 인덱스와 이 프로세스의
    연결·클라이언트 캐시는 그 대상이 아니므로 여기서 따로 예열합니다.

    LLM·예측기 예열과 같은 이유로 배경 태스크이며, 실패해도 첫 질의가 지연 로드로
    처리합니다. **결과에는 영향이 없습니다.** 같은 코드 경로를 한 번 더 부를 뿐입니다.
    """
    if not settings.CHATBOT_BACKGROUND_ENABLED or not settings.VECTOR_WARMUP_ON_STARTUP:
        warmup_state.mark_vector_done(skipped=True)
        return

    from src.rag.schemas import RetrievalPlan
    from src.rag.vector_store import retrieve_semantic_context

    t_start = time.perf_counter()
    try:
        plan = RetrievalPlan(semantic_query="예열", filters={})
        await asyncio.to_thread(retrieve_semantic_context, plan)
        elapsed_ms = max(0.0, (time.perf_counter() - t_start) * 1000.0)
        logger.info("event=vector_warmup, status=success, elapsed_ms=%.2f", elapsed_ms)
        warmup_state.mark_vector_done(success=True)
    # 예열은 부가 기능입니다. 실패해도 첫 질의가 지연 로드로 처리합니다.
    except Exception as exc:
        elapsed_ms = max(0.0, (time.perf_counter() - t_start) * 1000.0)
        logger.warning(
            "event=vector_warmup, status=failed, elapsed_ms=%.2f, error=%s",
            elapsed_ms,
            exc,
        )
        warmup_state.mark_vector_done(success=False, error=_safe_failure_detail(exc))


SEARCH_WARMUP_QUERY = "용역"


async def _warm_search_index() -> None:
    """Meilisearch 검색을 키워드로 미리 실행해 색인 첫 검색 비용을 흡수합니다.

    2026-11-29 Docker Desktop 재시작 직후 무부하 실측입니다. `bid_records` 의 맨 첫
    검색 1건이 1,454ms, 이후 처음 보는 검색어도 최대 357ms, 따뜻한 상태 중앙값은
    6.5ms 였습니다. 비용은 Meilisearch 가 인덱스·정렬 구조를 처음 메모리에 올리는
    데 있으며, 두 번째 요청부터는 사라집니다.

    같은 날 빈 검색어(query="")로 예열한 뒤 첫 키워드 검색 "정보화" 를 재보니
    1,368ms 로 예열 전(1,454ms)과 같았습니다. 빈 검색어 예열은 234ms 에 성공했지만
    키워드 질의의 토큰 처리 경로는 데우지 못했습니다. 그 뒤 다른 키워드 "청소" 는
    190ms 였으므로 비용은 특정 단어가 아니라 첫 키워드 검색 자체에 있습니다.

    그래서 예열도 빈 검색어가 아니라 실제 키워드(`SEARCH_WARMUP_QUERY`)로 부릅니다.
    낙찰 결과 목록(`list_results`)이 캐시 미스일 때 부르는 경로와 같은
    `MeiliSearchClient.search` 를, 같은 dataset·정렬 기본값으로 직접 부릅니다.
    정렬 값은 손으로 적지 않고 `bid_queries` 의 기본 정렬 키 상수와 정렬 함수로
    계산합니다. 그래야 목록 기본 정렬이 바뀌어도 예열이 어긋나지 않습니다.
    공고 목록(`list_announcements`)도 같은 `bid_records` 색인을 쓰므로
    `dataset="announcement"` 로 한 번 더 부릅니다. 결과는 버립니다.

    검색 캐시(`search_ids:v1:`)는 `bid_queries._search_index_page` 계층에만 있으므로
    이 직접 호출은 캐시를 읽지도 쓰지도 않습니다. 검색어·limit 도 실제 목록 질의와
    달라, 설령 같은 계층을 지나더라도 사용자 질의 키와 겹치지 않습니다.

    다른 예열과 같은 이유로 배경 태스크이며, 호출이 실패해도 기동을 막지 않습니다.
    """
    if not settings.MEILI_ENABLED or not settings.SEARCH_WARMUP_ON_STARTUP:
        warmup_state.mark_search_done(skipped=True)
        return

    # bid_queries 가 main 을 간접 import 하므로 순환 import 를 피해 함수 안에서 부릅니다.
    from src.app.services.bid_queries import (
        DEFAULT_BID_LIST_SORT,
        DEFAULT_RESULT_LIST_SORT,
        _announcement_search_sort,
        _result_search_sort,
    )
    from src.app.services.search_index import MeiliSearchClient

    # (dataset, 목록 기본 정렬) 쌍입니다. 두 목록 모두 같은 색인을 읽습니다.
    # 정렬은 목록이 실제로 쓰는 기본 키·함수에서 그대로 계산합니다.
    warmups = (
        ("result", _result_search_sort(DEFAULT_RESULT_LIST_SORT)),
        ("announcement", _announcement_search_sort(DEFAULT_BID_LIST_SORT)),
    )
    errors: list[str] = []
    for dataset, sort in warmups:
        t_start = time.perf_counter()
        try:
            await asyncio.to_thread(
                MeiliSearchClient().search,
                query=SEARCH_WARMUP_QUERY,
                dataset=dataset,
                category=None,
                region=None,
                sort=sort,
                offset=0,
                limit=1,
            )
            elapsed_ms = max(0.0, (time.perf_counter() - t_start) * 1000.0)
            logger.info(
                "event=search_warmup, status=success, dataset=%s, elapsed_ms=%.2f",
                dataset,
                elapsed_ms,
            )
        # 예열은 부가 기능입니다. 한 목록이 실패해도 다른 목록 예열은 계속합니다.
        except Exception as exc:
            elapsed_ms = max(0.0, (time.perf_counter() - t_start) * 1000.0)
            errors.append(f"{dataset}: {_safe_failure_detail(exc)}")
            logger.warning(
                "event=search_warmup, status=failed, dataset=%s, elapsed_ms=%.2f, error=%s",
                dataset,
                elapsed_ms,
                exc,
            )
    if errors:
        warmup_state.mark_search_done(success=False, error="; ".join(errors))
    else:
        warmup_state.mark_search_done(success=True)


# 구간 계측 로그를 내보내는 로거 이름이다. 새 계측 지점을 추가하면 여기에 넣어야
# 컨테이너 런타임에서 로그가 유실되지 않는다.
SEGMENT_LOGGER_NAMES = ("src.rag.engine", "src.app.services.dashboard")


def _enable_latency_segment_logging() -> None:
    """구간 계측 로그가 실제로 나가도록 로거를 준비합니다.

    계측은 `logger.info` 로 나가는데 컨테이너 런타임의 루트 로거는 WARNING 이고
    핸들러가 없을 수 있습니다. 플래그가 켜진 경우에만 해당 로거의 레벨과 자체 핸들러를
    보강하여 루트 핸들러 유무와 관계없이 로그 유실이 없도록 구성하고, 중복 출력을 막기 위해
    propagate를 비활성화합니다.
    """
    if not settings.LATENCY_SEGMENT_LOGGING:
        return
    for name in SEGMENT_LOGGER_NAMES:
        segment_logger = logging.getLogger(name)
        segment_logger.setLevel(logging.INFO)
        if not segment_logger.handlers:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(logging.Formatter(DEFAULT_LOG_FORMAT, datefmt=DEFAULT_DATE_FORMAT))
            segment_logger.addHandler(handler)
        segment_logger.propagate = False


def _enable_warmup_logging() -> None:
    """예열 로그가 실제로 나가도록 이 모듈 로거를 준비합니다.

    예열 결과는 `logger.info` 로 나가는데 컨테이너 런타임의 루트 로거는 WARNING
    이고 핸들러가 없을 수 있습니다. 그래서 2026-09-01 까지 `predictor_warmup` 과
    `llm_warmup` 로그가 한 줄도 남지 않았고, **예열이 성공했는지 실패했는지
    운영에서 알 수 없었습니다.** 실패해도 조용히 느려질 뿐이라 더 위험합니다.
    """
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
    if logging.getLogger().handlers:
        for h in list(logger.handlers):
            logger.removeHandler(h)
    elif not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(DEFAULT_LOG_FORMAT, datefmt=DEFAULT_DATE_FORMAT))
        logger.addHandler(handler)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging()
    _enable_warmup_logging()
    _enable_latency_segment_logging()
    warmup_state.start()
    tasks = [
        asyncio.create_task(_warm_llm_backend()),
        asyncio.create_task(_warm_predictor()),
        asyncio.create_task(_warm_vector_search()),
        asyncio.create_task(_warm_search_index()),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()


DOUBLE_SLASH_PREFIX = "/bids//"


class _CorsKwargs(TypedDict):
    allow_origins: list[str]
    allow_credentials: bool
    allow_methods: list[str]
    allow_headers: list[str]


def _docs_kwargs(app_settings: Settings) -> dict[str, str | None]:
    """production 에서 API 문서 표면을 닫습니다.

    docs_url 만 None 으로 두면 /openapi.json 이 남아 전체 스키마가 그대로
    노출됩니다. Swagger UI 는 그 문서를 읽어 화면을 그리는 것이므로 세 경로를
    함께 닫아야 실제로 가려집니다.
    """
    if not app_settings.docs_enabled:
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


def _cors_kwargs(app_settings: Settings) -> _CorsKwargs:
    """자격증명 허용 CORS 의 오리진 범위를 환경에 따라 좁힙니다.

    Starlette 은 allow_origins=["*"] 와 allow_credentials=True 가 함께 오면
    쿠키가 실린 요청에 대해 요청 Origin 을 그대로 반사하고
    Access-Control-Allow-Credentials: true 를 붙입니다. 사실상 임의 오리진
    허용이며, 지금 악용되지 않는 것은 세션 쿠키가 samesite=lax 여서 생긴
    우연한 방어입니다. production 에서는 명시 목록만 허용합니다.

    임의 오리진 허용은 development 전용입니다. staging 은 production 과 같이
    CORS_ALLOWED_ORIGINS 명시가 기동 시 필수이며, 여기서는 그 목록을 그대로
    씁니다.
    """
    origins = effective_cors_origins(app_settings)

    return {
        "allow_origins": origins,
        "allow_credentials": True,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
    }


async def collapse_bids_double_slash(request: Request, call_next):
    """원본 config/urls.py 의 re_path(r'^bids//(?P<remaining>.*)$') 대응입니다.

    화면 스크립트가 경로를 문자열로 이어붙이다 슬래시를 겹쳐 넣는 경우가 있어
    원본은 이를 리다이렉트로 교정했습니다. 없으면 같은 요청이 404 가 됩니다.
    슬래시가 셋 이상이어도 원본처럼 한 번에 하나씩 줄이며 수렴합니다.
    """
    path = request.url.path
    if path.startswith(DOUBLE_SLASH_PREFIX):
        target = "/bids/" + path[len(DOUBLE_SLASH_PREFIX) :]
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(target, status_code=302)
    return await call_next(request)


async def mark_prediction_dispatch(request: Request, call_next):
    """예측 sync 엔드포인트의 실행기 대기 기준 시각을 남깁니다.

    sync 라우트는 Starlette/AnyIO 실행기로 넘겨지므로 라우트 함수 안에서는
    요청이 실행기 토큰을 기다린 시간을 직접 알 수 없습니다. ASGI 요청 수신
    직전 시각을 scope 에 남기고 라우트 진입 시 차이를 별도 계측으로 기록해
    모델 구간과 실행기·요청 준비 구간을 분리합니다.
    """
    if request.url.path in {
        "/api/v1/predictions/predict",
        "/api/v1/predictions/predict-price",
    }:
        request.scope["prediction_dispatch_start_ns"] = time.perf_counter_ns()
    return await call_next(request)


class LimitRequestBodySizeMiddleware:
    """요청 본문 크기 상한을 검사하는 ASGI 미들웨어.

    요청 헤더의 Content-Length 또는 실제 수신된 본문 누적 크기가 설정된 상한을
    초과하면 413 (Payload Too Large) 상태 코드로 즉시 거부합니다.
    서버의 응답 스트림(SSE 등)은 일절 건드리지 않고 클라이언트가 보내는 요청 본문만 제한합니다.
    """

    def __init__(self, app, max_body_size: int | None = None):
        self.app = app
        self._max_body_size = max_body_size

    @property
    def max_body_size(self) -> int:
        if self._max_body_size is not None:
            return self._max_body_size
        return int(getattr(settings, "MAX_REQUEST_BODY_SIZE", 10 * 1024 * 1024))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self.max_body_size

        # 1. Content-Length 헤더 선행 검사 (대용량 메모리 적재 사전 차단)
        content_length = None
        for key, value in scope.get("headers", []):
            if key.lower() == b"content-length":
                with suppress(ValueError):
                    content_length = int(value.decode("latin1"))
                break

        if content_length is not None and content_length > limit:
            response = JSONResponse(
                status_code=413,
                content={"detail": "요청 본문 크기가 제한을 초과했습니다."},
            )
            await response(scope, receive, send)
            return

        # 2. 청크/스트리밍 수신 본문 누적 크기 검사
        received_bytes = 0

        async def wrapped_receive():
            nonlocal received_bytes
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received_bytes += len(body)
                if received_bytes > limit:
                    raise HTTPException(
                        status_code=413,
                        detail="요청 본문 크기가 제한을 초과했습니다.",
                    )
            return message

        try:
            await self.app(scope, wrapped_receive, send)
        except HTTPException as exc:
            if exc.status_code == 413:
                response = JSONResponse(
                    status_code=413,
                    content={"detail": exc.detail or "요청 본문 크기가 제한을 초과했습니다."},
                )
                await response(scope, receive, send)
            else:
                raise


def create_app(app_settings: Settings | None = None) -> FastAPI:
    """환경별 노출 정책을 적용한 앱을 만듭니다.

    팩토리로 둔 이유는 문서 노출과 CORS 범위가 ENVIRONMENT 에 좌우되기
    때문입니다. 모듈 수준 전역 하나만 두면 환경별 동작을 테스트할 때
    모듈을 다시 임포트해야 하고, 그러면 같은 세션의 다른 테스트가 잡은
    앱 객체와 어긋납니다.
    """
    explicit_settings = app_settings
    app_settings = app_settings or settings
    docs_kwargs = _docs_kwargs(app_settings)
    cors_kwargs = _cors_kwargs(app_settings)

    app = FastAPI(
        title="refac_bid_box API",
        description="Refactored Procurement Analytics, Hybrid RAG Chatbot, AI Prediction & MLOps Platform",
        version=get_app_version(),
        lifespan=lifespan,
        docs_url=docs_kwargs["docs_url"],
        redoc_url=docs_kwargs["redoc_url"],
        openapi_url=docs_kwargs["openapi_url"],
    )

    @app.exception_handler(RequestValidationError)
    async def sanitized_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """422 응답에서 입력 원문(input)·컨텍스트(ctx)·요청이 만든 이름을 제거합니다."""
        roots = _build_validation_roots(request)
        detail = [_sanitize_validation_error(error, roots) for error in exc.errors()]
        path_template = getattr(request.scope.get("route"), "path", None)
        if not isinstance(path_template, str) or not path_template:
            path_template = _VALIDATION_UNKNOWN_PATH
        logger.warning(
            "요청 검증 실패: method=%s path=%s errors=%s",
            request.method,
            path_template,
            [(item["type"], item["loc"]) for item in detail],
        )
        return JSONResponse(status_code=422, content={"detail": detail})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_kwargs["allow_origins"],
        allow_credentials=cors_kwargs["allow_credentials"],
        allow_methods=cors_kwargs["allow_methods"],
        allow_headers=cors_kwargs["allow_headers"],
    )
    app.add_middleware(
        LimitRequestBodySizeMiddleware,
        max_body_size=app_settings.MAX_REQUEST_BODY_SIZE,
    )
    app.add_middleware(OriginGuardMiddleware, app_settings=explicit_settings)
    app.add_middleware(ContentSecurityPolicyMiddleware)
    app.middleware("http")(collapse_bids_double_slash)
    app.middleware("http")(mark_prediction_dispatch)

    app.mount("/static", VersionedStaticFiles(directory=str(APP_DIR / "static")), name="static")

    app.include_router(health_router, prefix="/api/v1")
    app.include_router(bids_router, prefix="/api/v1")
    app.include_router(predictions_router, prefix="/api/v1")
    app.include_router(evaluations_router, prefix="/api/v1")
    # 챗봇 API 는 CHATBOT_UI_ENABLED 가 False 이면 관리자 외 접근을 404 로 숨깁니다.
    # 자동화 작업 제어(/api/v1/automation)는 별도 라우터이므로 영향받지 않습니다.
    app.include_router(
        chatbot_router,
        prefix="/api/v1",
        dependencies=[Depends(require_chatbot_ui_access)],
    )
    app.include_router(automation_router, prefix="/api/v1")
    app.include_router(accounts_router, prefix="/api/v1")
    app.include_router(copilot_router, prefix="/api/v1")
    app.include_router(documents_router, prefix="/api/v1")
    # 보고서 데이터 API 는 통합 Task 에서 OpenAPI 기준선과 함께 공개 범위를 확정합니다.
    app.include_router(reports_router, prefix="/api/v1", include_in_schema=False)

    # SSR 화면은 원본 Django 경로를 그대로 사용하므로 prefix 없이 마지막에 포함합니다.
    app.include_router(ui_router)

    # OpenTelemetry 계측 배선 (비활성화 상태에서는 비용 0)
    from src.app.core.db import engine
    from src.app.core.observability import setup_observability

    setup_observability(app=app, engine=engine)

    return app


app = create_app()
