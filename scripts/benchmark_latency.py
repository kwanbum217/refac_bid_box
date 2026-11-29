"""
scripts/benchmark_latency.py

Phase 7 레이턴시 벤치마크.

측정 대상은 네 가지입니다.

| 구간 | 목표 | 근거 |
| --- | --- | --- |
| SSE 첫 토큰 | P95 3초 이내 | REFACTORING_DESIGN.md:651 (legacy 경로 전환 완료) |
| SSE 전체 응답 | P95 20초 이내 | REFACTORING_DESIGN.md:651 |
| 낙찰가 예측 API | P95 100ms 이내 | 싱글톤 모델 로드 효과 확인 |
| 단발 질의 API | 참고값 | 스트리밍 대비 비교용 |

**실제로 기동 중인 서버에 HTTP 로 붙습니다.** TestClient 는 ASGI 를 인프로세스로
호출해 네트워크와 이벤트 루프 경합을 건너뛰므로 체감 레이턴시를 재지 못합니다.

실행:
    make benchmark
    python scripts/benchmark_latency.py --base-url http://127.0.0.1:8000
"""

import argparse
import concurrent.futures
import math
import os
import statistics
import subprocess  # nosec B404 - 내부 벤치마크 명령 실행용으로만 subprocess 를 가져옵니다
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx  # noqa: E402

from scripts._strict_json import (  # noqa: E402
    dump_strict_json,
    sanitize_nan_to_none,
)
from scripts.benchmark_provenance import (  # noqa: E402
    PERF_CONFIG_ALLOWLIST,
    PROVENANCE_IDENTITY_KEYS,
    BuildProvenanceError,
    _parse_container_command,
    _parse_effective_workers,
    _parse_env_vars,
    _parse_port_bindings,
    _parse_source_mount,
    calculate_cpu_utilization_from_ticks,
    compute_host_load_stats,
    measure_cpu_utilization,
    measure_macos_cpu_utilization,
    parse_proc_stat,
    read_proc_stat_ticks,
    verify_provenance_consistency,
)
from scripts.benchmark_provenance import (  # noqa: E402
    HostLoadMonitor as _ProvenanceHostLoadMonitor,
)
from scripts.benchmark_provenance import (  # noqa: E402
    collect_host_load_samples as _provenance_collect_host_load_samples,
)
from scripts.benchmark_provenance import (  # noqa: E402
    host_load_metadata as _provenance_host_load_metadata,
)
from scripts.benchmark_provenance import (  # noqa: E402
    reproducibility_metadata as _provenance_reproducibility_metadata,
)
from scripts.benchmark_provenance import (  # noqa: E402
    runtime_config_snapshot as _provenance_runtime_config_snapshot,
)
from scripts.benchmark_provenance import (  # noqa: E402
    single_host_load_sample as _default_single_host_load_sample,
)
from scripts.measurement_quiet_guard import (  # noqa: E402
    add_quiet_host_args,
    require_quiet_host,
)

DEFAULT_DB_CONTAINER = "refac_bid_box-db-1"


def query_db_buffer_pool_pages_data(
    container: str = DEFAULT_DB_CONTAINER,
    command_runner: Any = None,
) -> dict[str, Any]:
    """대상 DB 컨테이너의 InnoDB 버퍼풀 적재 페이지 수(Innodb_buffer_pool_pages_data)를 조회합니다.

    실패 시 예외를 던지지 않고 pages_data=None 및 failure reason(error)을 반환합니다.
    """
    runner = command_runner or _command_output
    cmd = [
        "docker",
        "exec",
        container,
        "sh",
        "-c",
        'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -N -B -e "SHOW GLOBAL STATUS LIKE \'Innodb_buffer_pool_pages_data\'"',
    ]
    try:
        raw = runner(cmd)
    except Exception as exc:
        return {
            "container": container,
            "pages_data": None,
            "innodb_buffer_pool_pages_data": None,
            "error": f"명령 실행 예외 발생: {type(exc).__name__}",
        }

    if raw is None or not isinstance(raw, str):
        return {
            "container": container,
            "pages_data": None,
            "innodb_buffer_pool_pages_data": None,
            "error": "명령 실행 결과가 문자열이 아닙니다.",
        }

    stripped = raw.strip()
    if not stripped:
        return {
            "container": container,
            "pages_data": None,
            "innodb_buffer_pool_pages_data": None,
            "error": "명령 실행 결과가 비어 있습니다.",
        }

    if stripped == "unknown":
        return {
            "container": container,
            "pages_data": None,
            "innodb_buffer_pool_pages_data": None,
            "error": "명령 실행 실패 (unknown 반환)",
        }

    for line in stripped.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].lower() == "innodb_buffer_pool_pages_data":
            try:
                val = int(parts[1])
                return {
                    "container": container,
                    "pages_data": val,
                    "innodb_buffer_pool_pages_data": val,
                    "error": None,
                }
            except ValueError:
                return {
                    "container": container,
                    "pages_data": None,
                    "innodb_buffer_pool_pages_data": None,
                    "error": f"정수로 변환할 수 없는 값: {parts[1]}",
                }

    return {
        "container": container,
        "pages_data": None,
        "innodb_buffer_pool_pages_data": None,
        "error": "출력에서 Innodb_buffer_pool_pages_data 항목을 찾을 수 없습니다.",
    }


__all__ = [
    "CHAT_QUERIES",
    "DEFAULT_DB_CONTAINER",
    "FIRST_TOKEN_TARGET_MS",
    "PERF_CONFIG_ALLOWLIST",
    "PREDICT_TARGET_MS",
    "PROVENANCE_IDENTITY_KEYS",
    "TOTAL_TARGET_MS",
    "BuildProvenanceError",
    "HostLoadMonitor",
    "Samples",
    "_command_output",
    "_parse_container_command",
    "_parse_effective_workers",
    "_parse_env_vars",
    "_parse_port_bindings",
    "_parse_source_mount",
    "benchmark_dashboard_stats",
    "benchmark_predict",
    "benchmark_predict_keepalive",
    "benchmark_query",
    "benchmark_sse_canonical",
    "build_evidence",
    "calculate_cpu_utilization_from_ticks",
    "collect_host_load_samples",
    "compute_host_load_stats",
    "dump_strict_json",
    "host_load_metadata",
    "main",
    "measure_cpu_utilization",
    "measure_macos_cpu_utilization",
    "parse_proc_stat",
    "read_proc_stat_ticks",
    "reproducibility_metadata",
    "runtime_config_snapshot",
    "sanitize_nan_to_none",
    "single_host_load_sample",
    "verify_provenance_consistency",
]


def _command_output(command: list[str], allow_empty: bool = False) -> str:
    try:
        out = subprocess.check_output(  # nosec B603 - 호출부가 넘긴 고정 인자 목록으로 shell 없이 실행합니다
            command,
            cwd=PROJECT_ROOT,
            text=True,
        ).strip()
        if not out:
            if allow_empty or (len(command) >= 2 and command[-2:] == ["status", "--porcelain"]):
                return ""
            return "unknown"
        return out
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def single_host_load_sample(
    os_module: Any = None,
    platform_name: str | None = None,
    proc_stat_path: str = "/proc/stat",
    command_runner: Any = None,
    cpu_util_sampler: Any = None,
) -> dict[str, object]:
    target_os = os_module if os_module is not None else os
    return _default_single_host_load_sample(
        os_module=target_os,
        platform_name=platform_name,
        proc_stat_path=proc_stat_path,
        command_runner=command_runner,
        cpu_util_sampler=cpu_util_sampler,
    )


def runtime_config_snapshot(
    container_id: str,
    command_runner: Any = None,
) -> dict[str, Any]:
    cmd_fn = command_runner if command_runner is not None else _command_output
    return _provenance_runtime_config_snapshot(container_id, command_runner=cmd_fn)


def reproducibility_metadata(
    service_name: str = "app",
    strict: bool = True,
    base_url: str | None = None,
    target_container: str | None = None,
    command_runner: Any = None,
) -> dict[str, object]:
    cmd_fn = command_runner if command_runner is not None else _command_output
    return _provenance_reproducibility_metadata(
        service_name=service_name,
        strict=strict,
        base_url=base_url,
        target_container=target_container,
        command_runner=cmd_fn,
    )


def collect_host_load_samples(
    count: int = 3,
    interval_seconds: float = 5.0,
    sampler: Any = None,
) -> list[dict[str, object]]:
    sample_fn = sampler if sampler is not None else single_host_load_sample
    return _provenance_collect_host_load_samples(
        count=count,
        interval_seconds=interval_seconds,
        sampler=sample_fn,
    )


def host_load_metadata(
    samples: list[dict[str, object]] | None = None,
    min_samples: int = 3,
    interval_seconds: float = 5.0,
    sampler: Any = None,
) -> dict[str, object]:
    sample_fn = sampler if sampler is not None else single_host_load_sample
    return _provenance_host_load_metadata(
        samples=samples,
        min_samples=min_samples,
        interval_seconds=interval_seconds,
        sampler=sample_fn,
    )


class HostLoadMonitor(_ProvenanceHostLoadMonitor):
    def __init__(
        self,
        interval_seconds: float = 5.0,
        min_samples: int = 3,
        sampler: Any = None,
    ) -> None:
        sample_fn = sampler if sampler is not None else single_host_load_sample
        super().__init__(
            interval_seconds=interval_seconds,
            min_samples=min_samples,
            sampler=sample_fn,
        )


# 캐시 적중으로 측정치가 왜곡되지 않도록 질의를 매번 바꿉니다.
CHAT_QUERIES = [
    "적격심사 기준이 어떻게 되나요",
    "2025년 물품 낙찰 평균 낙찰률 알려줘",
    "공사 부문 최근 낙찰 동향 알려줘",
    "수요기관별 낙찰 금액 상위는 어디야",
    "용역 계약 방법에는 어떤 것이 있나요",
]

FIRST_TOKEN_TARGET_MS = 3_000.0
TOTAL_TARGET_MS = 20_000.0
PREDICT_TARGET_MS = 100.0


def _fmt(milliseconds: float) -> str:
    """1초 미만은 밀리초로 표시합니다. 예측 API 는 자릿수가 크게 달라서입니다."""
    if milliseconds < 1000:
        return f"{milliseconds:.1f}ms"
    return f"{milliseconds / 1000:.2f}s"


@dataclass
class Samples:
    """레이턴시 표본. 값은 모두 밀리초입니다."""

    label: str
    values: list[float] = field(default_factory=list)
    errors: int = 0
    # 어떤 질의가 느린지 봐야 대응이 가능하므로 (질의, 소요시간) 을 함께 남깁니다.
    tagged: list[tuple[str, float]] = field(default_factory=list)

    def add(self, milliseconds: float, tag: str = "") -> None:
        self.values.append(milliseconds)
        if tag:
            self.tagged.append((tag, milliseconds))

    def slowest(self, count: int = 3) -> list[tuple[str, float]]:
        return sorted(self.tagged, key=lambda item: -item[1])[:count]

    def percentile(self, q: float) -> float:
        if not self.values:
            return float("nan")
        ordered = sorted(self.values)
        position = (len(ordered) - 1) * (q / 100.0)
        lower = int(position)
        upper = min(lower + 1, len(ordered) - 1)
        weight = position - lower
        return ordered[lower] * (1 - weight) + ordered[upper] * weight

    def report(self, target_ms: float | None = None) -> bool:
        if not self.values:
            print(f"  {self.label}: 표본 없음 (오류 {self.errors}건)")
            return False
        p50 = self.percentile(50)
        p95 = self.percentile(95)
        p99 = self.percentile(99)
        line = (
            f"  {self.label}: n={len(self.values)} "
            f"P50={_fmt(p50)} P95={_fmt(p95)} P99={_fmt(p99)} "
            f"평균={_fmt(statistics.fmean(self.values))}"
        )
        if self.errors:
            line += f" (오류 {self.errors}건)"
        print(line)
        if target_ms is None:
            return True
        passed = p95 <= target_ms and self.errors == 0
        print(f"      목표 P95 {_fmt(target_ms)} -> {'달성' if passed else '미달'}")
        return passed

    def as_dict(self) -> dict:
        p50 = self.percentile(50)
        p95 = self.percentile(95)
        p99 = self.percentile(99)
        return {
            "label": self.label,
            "values_ms": self.values,
            "errors": self.errors,
            "p50_ms": None if math.isnan(p50) else p50,
            "p95_ms": None if math.isnan(p95) else p95,
            "p99_ms": None if math.isnan(p99) else p99,
            "tagged": self.tagged,
        }


def _query_for_round(index: int) -> str:
    base = CHAT_QUERIES[index % len(CHAT_QUERIES)]
    return f"{base} (성능 측정 표본 {index + 1})"


def _session_cookies(session_cookie: str | None) -> dict[str, str] | None:
    cookie_value = (
        session_cookie if session_cookie is not None else os.getenv("BENCHMARK_SESSION_COOKIE")
    )
    if not cookie_value:
        return None
    if cookie_value.startswith("bidbox_session="):
        cookie_value = cookie_value.split("=", 1)[1]
    return {"bidbox_session": cookie_value}


def benchmark_sse_canonical(
    base_url: str,
    rounds: int,
    session_cookie: str | None = None,
) -> tuple[Samples, Samples, Samples]:
    """정본 SSE 스트림에서 first_stage_ms, first_token_ms, final_ms를 측정합니다.

    기존 legacy GET /api/v1/chatbot/stream은 제거되었고,
    canonical POST /api/v1/chatbot/chat/stream으로 전환되었습니다.
    """
    first_stage = Samples("정본 SSE 첫 stage (first_stage_ms)")
    first_token = Samples("정본 SSE 첫 token (first_token_ms)")
    final = Samples("정본 SSE 완료 (final_ms)")

    with httpx.Client(
        base_url=base_url,
        timeout=180.0,
        cookies=_session_cookies(session_cookie),
    ) as client:
        for i in range(rounds):
            query = _query_for_round(i)
            start = time.perf_counter()
            seen_stage = False
            seen_token = False
            try:
                with client.stream(
                    "POST", "/api/v1/chatbot/chat/stream", json={"message": query}
                ) as r:
                    if r.status_code != 200:
                        first_stage.errors += 1
                        first_token.errors += 1
                        final.errors += 1
                        continue
                    current_event = None
                    for line in r.iter_lines():
                        if not line:
                            continue
                        if line.startswith("event:"):
                            current_event = line[6:].strip()
                        elif line.startswith("data:"):
                            if not seen_stage and current_event == "stage":
                                first_stage.add((time.perf_counter() - start) * 1000.0, query)
                                seen_stage = True
                            if not seen_token and current_event == "token":
                                first_token.add((time.perf_counter() - start) * 1000.0, query)
                                seen_token = True
                            if current_event == "final":
                                final.add((time.perf_counter() - start) * 1000.0, query)
            except httpx.HTTPError:
                first_stage.errors += 1
                first_token.errors += 1
                final.errors += 1
            print(f"    정본 스트리밍 {i + 1}/{rounds} 완료", end="\r", flush=True)
    print(" " * 40, end="\r")
    return first_stage, first_token, final


def benchmark_predict(
    base_url: str,
    rounds: int,
    concurrency: int,
    session_cookie: str | None = None,
) -> Samples:
    samples = Samples("낙찰가 예측 API")
    cookies = _session_cookies(session_cookie)

    def request(index: int) -> tuple[bool, float]:
        payload = {
            "presumed_price": 500_000_000 + index,
            "base_price": 495_000_000 + index,
            "category_code": "Thng",
        }
        start = time.perf_counter()
        kwargs: dict[str, Any] = {"json": payload, "timeout": 60.0}
        if cookies:
            kwargs["cookies"] = cookies
        response = httpx.post(
            f"{base_url}/api/v1/predictions/predict",
            **kwargs,
        )
        if response.status_code == 429 and not cookies:
            raise RuntimeError("익명 쿼터로 차단됨, --session-cookie 필요")
        return response.status_code == 200, (time.perf_counter() - start) * 1000.0

    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
        # 모델 로드와 첫 배치를 데우되, 이 요청은 측정 표본에 넣지 않습니다.
        warmup_futures = [executor.submit(request, -1 - index) for index in range(concurrency)]
        for future in concurrent.futures.as_completed(warmup_futures):
            with suppress(httpx.HTTPError):
                future.result()
        futures = [executor.submit(request, index) for index in range(rounds)]
        for future in concurrent.futures.as_completed(futures):
            try:
                succeeded, elapsed = future.result()
            except httpx.HTTPError:
                samples.errors += 1
                continue
            if succeeded:
                samples.add(elapsed)
            else:
                samples.errors += 1
    return samples


def benchmark_predict_keepalive(
    base_url: str,
    rounds: int,
    concurrency: int,
    session_cookie: str | None = None,
) -> Samples:
    samples = Samples("낙찰가 예측 API (연결 재사용, 보조)")
    cookies = _session_cookies(session_cookie)

    def request(client: httpx.Client, index: int) -> tuple[bool, float]:
        payload = {
            "presumed_price": 500_000_000 + index,
            "base_price": 495_000_000 + index,
            "category_code": "Thng",
        }
        start = time.perf_counter()
        response = client.post("/api/v1/predictions/predict", json=payload)
        if response.status_code == 429 and not cookies:
            raise RuntimeError("익명 쿼터로 차단됨, --session-cookie 필요")
        return response.status_code == 200, (time.perf_counter() - start) * 1000.0

    def worker(indexes: list[int]) -> list[float | None]:
        results: list[float | None] = []
        with httpx.Client(
            base_url=base_url,
            cookies=cookies,
            timeout=60.0,
        ) as client:
            # 모델 로드와 첫 배치를 데우되, 이 요청은 측정 표본에 넣지 않습니다.
            with suppress(httpx.HTTPError):
                request(client, -1)
            for index in indexes:
                try:
                    succeeded, elapsed = request(client, index)
                except httpx.HTTPError:
                    results.append(None)
                    continue
                results.append(elapsed if succeeded else None)
        return results

    buckets = [list(range(offset, rounds, concurrency)) for offset in range(concurrency)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(worker, bucket) for bucket in buckets]
        for future in concurrent.futures.as_completed(futures):
            for elapsed in future.result():
                if elapsed is None:
                    samples.errors += 1
                else:
                    samples.add(elapsed)
    return samples


def benchmark_dashboard_stats(
    base_url: str,
    rounds: int = 10,
    warmup_rounds: int = 1,
) -> tuple[Samples, Samples]:
    """GET /api/v1/bids/stats 의 웜 및 콜드(웜업) API 레이턴시를 측정합니다."""
    cold_samples = Samples("대시보드 통계 API (콜드 / 웜업)")
    warm_samples = Samples("대시보드 통계 API (웜)")

    with httpx.Client(base_url=base_url, timeout=120.0) as client:
        # 웜업 요청 (콜드 측정)
        for i in range(warmup_rounds):
            start = time.perf_counter()
            try:
                r = client.get("/api/v1/bids/stats")
                elapsed = (time.perf_counter() - start) * 1000.0
                if r.status_code == 200:
                    cold_samples.add(elapsed, f"warmup_{i + 1}")
                else:
                    cold_samples.errors += 1
            except httpx.HTTPError:
                cold_samples.errors += 1

        # 웜 측정
        for i in range(rounds):
            start = time.perf_counter()
            try:
                r = client.get("/api/v1/bids/stats")
                elapsed = (time.perf_counter() - start) * 1000.0
                if r.status_code == 200:
                    warm_samples.add(elapsed, f"round_{i + 1}")
                else:
                    warm_samples.errors += 1
            except httpx.HTTPError:
                warm_samples.errors += 1
            print(f"    대시보드 통계 API 웜 {i + 1}/{rounds} 완료", end="\r", flush=True)
    print(" " * 40, end="\r")
    return cold_samples, warm_samples


def build_evidence(
    base_url: str,
    predict_rounds: int,
    predict_concurrency: int,
    first_stage: Samples | None = None,
    first_token: Samples | None = None,
    final: Samples | None = None,
    predict: Samples | None = None,
    query: Samples | None = None,
    predict_keepalive: Samples | None = None,
    host_load: dict[str, object] | None = None,
    strict_provenance: bool = True,
    service_name: str = "app",
    target_container: str | None = None,
    meta: dict[str, object] | None = None,
    start_meta: dict[str, object] | None = None,
    end_meta: dict[str, object] | None = None,
    dashboard_stats: Samples | None = None,
    dashboard_stats_cold: Samples | None = None,
    target: str = "phase7",
    target_db_container: str | None = None,
) -> dict[str, object]:
    if start_meta is None and end_meta is None:
        if meta is None:
            meta = reproducibility_metadata(
                service_name=service_name,
                strict=strict_provenance,
                base_url=base_url,
                target_container=target_container,
            )
        start_meta = meta
        end_meta = meta
    elif start_meta is not None and end_meta is None:
        end_meta = start_meta
    elif start_meta is None and end_meta is not None:
        start_meta = end_meta

    if start_meta is None or end_meta is None:
        raise RuntimeError("provenance metadata must be resolved before building evidence")

    provenance_consistent = verify_provenance_consistency(
        start_meta, end_meta, strict=strict_provenance
    )

    base_meta = dict(start_meta)
    if meta is not None:
        base_meta.update(meta)

    # DB 버퍼풀 정보 확보
    start_bp = start_meta.get("db_buffer_pool")
    end_bp = end_meta.get("db_buffer_pool")
    if end_bp is None and target_db_container is not None:
        end_bp = query_db_buffer_pool_pages_data(container=target_db_container)
        end_meta["db_buffer_pool"] = end_bp
        end_meta["innodb_buffer_pool_pages_data"] = end_bp.get("pages_data")
    if start_bp is None and end_bp is not None:
        start_meta["db_buffer_pool"] = end_bp
        start_meta["innodb_buffer_pool_pages_data"] = end_bp.get("pages_data")

    buffer_pool_pages = end_meta.get("innodb_buffer_pool_pages_data") or start_meta.get(
        "innodb_buffer_pool_pages_data"
    )
    bp_data = end_meta.get("db_buffer_pool") or start_meta.get("db_buffer_pool")

    evidence_meta = {
        **base_meta,
        "start_provenance": start_meta,
        "end_provenance": end_meta,
        "provenance_consistent": provenance_consistent,
        "host_load": host_load if host_load is not None else host_load_metadata(),
        "innodb_buffer_pool_pages_data": buffer_pool_pages,
        "db_buffer_pool": bp_data,
    }

    evidence_samples: dict[str, Any] = {}
    if first_stage is not None:
        evidence_samples["first_stage_new"] = first_stage.as_dict()
    if first_token is not None:
        evidence_samples["first_token_new"] = first_token.as_dict()
    if final is not None:
        evidence_samples["final_new"] = final.as_dict()
    if predict is not None:
        evidence_samples["predict"] = predict.as_dict()
    if predict_keepalive is not None:
        evidence_samples["predict_keepalive"] = predict_keepalive.as_dict()
    if query is not None:
        evidence_samples["query"] = query.as_dict()
    if dashboard_stats is not None:
        evidence_samples["dashboard_stats"] = dashboard_stats.as_dict()
        evidence_samples["dashboard_stats_warm"] = dashboard_stats.as_dict()
    if dashboard_stats_cold is not None:
        evidence_samples["dashboard_stats_cold"] = dashboard_stats_cold.as_dict()

    evidence: dict[str, Any] = {
        "meta": evidence_meta,
        "provenance": {
            "start": start_meta,
            "end": end_meta,
            "innodb_buffer_pool_pages_data": buffer_pool_pages,
            "db_buffer_pool": bp_data,
        },
        "target": target,
        "base_url": base_url,
        "samples": evidence_samples,
    }

    if predict_rounds:
        evidence["predict_rounds"] = predict_rounds
        evidence["predict_concurrency"] = predict_concurrency
        evidence["predict_warmup_requests"] = predict_concurrency

    if dashboard_stats is not None:
        p50 = dashboard_stats.percentile(50)
        p95 = dashboard_stats.percentile(95)
        p99 = dashboard_stats.percentile(99)
        mean_val = statistics.fmean(dashboard_stats.values) if dashboard_stats.values else None
        evidence["canonical_warm"] = {
            "endpoint": "/api/v1/bids/stats",
            "p50_ms": None if math.isnan(p50) else p50,
            "p95_ms": None if math.isnan(p95) else p95,
            "p99_ms": None if math.isnan(p99) else p99,
            "mean_ms": mean_val,
            "representative_ms": None if math.isnan(p50) else p50,
            "rounds": len(dashboard_stats.values),
            "errors": dashboard_stats.errors,
        }
        baseline_ms = 31_970.0
        ratio = p50 / baseline_ms if not math.isnan(p50) else None
        evidence["verdict"] = {
            "baseline_pre_cutover_ms": baseline_ms,
            "measured_warm_representative_ms": None if math.isnan(p50) else p50,
            "measured_warm_p95_ms": None if math.isnan(p95) else p95,
            "latency_reduction_ratio": ratio,
            "conclusion": (
                "전환 전 31.97초 대비 실측 웜 레이턴시가 수 밀리초 수준으로 대폭 단축됨"
                if not math.isnan(p50) and p50 < 1000
                else (
                    "전환 효과 달성 (6초 안팎)"
                    if not math.isnan(p50) and p50 <= 7000
                    else "병목이 집계가 아니라는 결론"
                )
            ),
        }

    return sanitize_nan_to_none(evidence)


def benchmark_query(
    base_url: str,
    rounds: int,
    session_cookie: str | None = None,
) -> Samples:
    samples = Samples("단발 질의 API (비스트리밍)")
    with httpx.Client(
        base_url=base_url,
        timeout=180.0,
        cookies=_session_cookies(session_cookie),
    ) as client:
        for i in range(rounds):
            start = time.perf_counter()
            query = _query_for_round(i)
            r = client.post(
                "/api/v1/chatbot/query",
                json={"query": query, "stream": False},
            )
            elapsed = (time.perf_counter() - start) * 1000.0
            if r.status_code == 200:
                samples.add(elapsed, query)
            else:
                samples.errors += 1
            print(f"    단발 질의 {i + 1}/{rounds} 완료", end="\r", flush=True)
    print(" " * 40, end="\r")
    return samples


def main() -> int:
    parser = argparse.ArgumentParser(description="레이턴시 벤치마크")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--target-service", default="app", help="대상 도커 컴포즈 서비스명 (기본: app)"
    )
    parser.add_argument(
        "--target-container",
        default=None,
        help="명시적 대상 도커 컨테이너 이름 또는 ID (기본: None)",
    )
    parser.add_argument(
        "--target-db-container",
        default=None,
        help="대상 DB 도커 컨테이너 이름 또는 ID (기본: None)",
    )
    parser.add_argument(
        "--target",
        choices=["all", "phase7", "dashboard"],
        default="phase7",
        help="측정 대상 (기본: phase7, dashboard: 대시보드 통계 API, all: 전체)",
    )
    parser.add_argument("--sse-rounds", type=int, default=20)
    parser.add_argument("--query-rounds", type=int, default=10)
    parser.add_argument("--predict-rounds", type=int, default=100)
    parser.add_argument("--predict-concurrency", type=int, default=10)
    parser.add_argument(
        "--no-predict-keepalive",
        action="store_true",
        default=False,
        help="연결 재사용 보조 측정을 건너뜁니다 (게이트 판정에는 쓰이지 않습니다)",
    )
    parser.add_argument(
        "--dashboard-rounds",
        type=int,
        default=10,
        help="대시보드 통계 API 웜 측정 횟수 (기본: 10)",
    )
    parser.add_argument(
        "--dashboard-warmup-rounds",
        type=int,
        default=1,
        help="대시보드 통계 API 웜업(콜드) 횟수 (기본: 1)",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--session-cookie",
        default=os.getenv("BENCHMARK_SESSION_COOKIE"),
        help="인증 요청을 위한 세션 쿠키 값 (bidbox_session)",
    )
    parser.add_argument(
        "--allow-unknown-provenance",
        action="store_true",
        default=False,
        help="Docker provenance 조회 실패 시에도 측정을 강제 진행합니다 (기본: 거부)",
    )
    add_quiet_host_args(parser)
    args = parser.parse_args()

    quiet_host_check = require_quiet_host(
        wait_seconds=args.wait_quiet,
        allow_concurrent=args.allow_concurrent_load,
    )

    print("=" * 62)
    print("refac_bid_box 레이턴시 벤치마크")
    print(f"대상 서버: {args.base_url}")
    print(f"대상 모드: {args.target}")
    print("=" * 62)

    if not args.target_db_container:
        args.target_db_container = DEFAULT_DB_CONTAINER

    try:
        httpx.get(f"{args.base_url}/api/v1/health", timeout=5.0).raise_for_status()
    except httpx.HTTPError as exc:
        print(f"서버에 접속하지 못했습니다: {exc}")
        print("먼저 서버를 띄우십시오: uvicorn src.app.main:app --port 8000")
        return 2

    strict_provenance = not args.allow_unknown_provenance
    try:
        start_meta = reproducibility_metadata(
            service_name=args.target_service,
            strict=strict_provenance,
            base_url=args.base_url,
            target_container=args.target_container,
        )
    except BuildProvenanceError as exc:
        print(f"빌드 provenance 검증 실패 (시작 시점): {exc}")
        print(
            "--allow-unknown-provenance 옵션으로 강제할 수 있으나 정본 evidence로 인정되지 않습니다."
        )
        return 2

    # DB 버퍼풀 시작 지점 수집
    start_bp = query_db_buffer_pool_pages_data(container=args.target_db_container)
    start_meta["db_buffer_pool"] = start_bp
    start_meta["innodb_buffer_pool_pages_data"] = start_bp.get("pages_data")
    start_meta["db_buffer_pool_error"] = start_bp.get("error")

    load_monitor = HostLoadMonitor(interval_seconds=5.0, min_samples=3).start()

    predict = None
    predict_keepalive = None
    first_stage = None
    new_first_token = None
    final = None
    query = None
    dashboard_cold = None
    dashboard_warm = None

    if args.target in ("phase7", "all"):
        print(f"\n[1/3] 낙찰가 예측 API ({args.predict_rounds}회)")
        predict = benchmark_predict(
            args.base_url,
            args.predict_rounds,
            args.predict_concurrency,
            session_cookie=args.session_cookie,
        )

        if not args.no_predict_keepalive:
            print("    연결 재사용 보조 측정")
            predict_keepalive = benchmark_predict_keepalive(
                args.base_url,
                args.predict_rounds,
                args.predict_concurrency,
                session_cookie=args.session_cookie,
            )

        print(f"\n[2/3] 정본 SSE 스트리밍 ({args.sse_rounds}회)")
        first_stage, new_first_token, final = benchmark_sse_canonical(
            args.base_url, args.sse_rounds, session_cookie=args.session_cookie
        )

        print(f"\n[3/3] 단발 질의 API ({args.query_rounds}회)")
        query = benchmark_query(
            args.base_url, args.query_rounds, session_cookie=args.session_cookie
        )

    if args.target in ("dashboard", "all"):
        print(
            f"\n대시보드 통계 API GET /api/v1/bids/stats "
            f"(웜 {args.dashboard_rounds}회, 웜업 {args.dashboard_warmup_rounds}회)"
        )
        dashboard_cold, dashboard_warm = benchmark_dashboard_stats(
            args.base_url,
            rounds=args.dashboard_rounds,
            warmup_rounds=args.dashboard_warmup_rounds,
        )

    host_load = load_monitor.stop()

    try:
        end_meta = reproducibility_metadata(
            service_name=args.target_service,
            strict=strict_provenance,
            base_url=args.base_url,
            target_container=args.target_container,
        )
        verify_provenance_consistency(start_meta, end_meta, strict=strict_provenance)
    except BuildProvenanceError as exc:
        print(f"빌드 provenance 검증 실패 (종료 시점 / 교체 감지): {exc}")
        return 2

    # DB 버퍼풀 종료 지점 수집
    end_bp = query_db_buffer_pool_pages_data(container=args.target_db_container)
    end_meta["db_buffer_pool"] = end_bp
    end_meta["innodb_buffer_pool_pages_data"] = end_bp.get("pages_data")
    end_meta["db_buffer_pool_error"] = end_bp.get("error")

    print("\n" + "-" * 62)
    print("결과")
    results = []

    if args.target in ("phase7", "all"):
        if new_first_token is not None:
            results.append(new_first_token.report(FIRST_TOKEN_TARGET_MS))
        if final is not None:
            results.append(final.report(TOTAL_TARGET_MS))
        if first_stage is not None:
            first_stage.report()
        if predict is not None:
            results.append(predict.report(PREDICT_TARGET_MS))
        if predict_keepalive is not None:
            predict_keepalive.report()
        if query is not None:
            query.report()

    if args.target in ("dashboard", "all") and dashboard_warm is not None:
        if dashboard_cold is not None:
            dashboard_cold.report()
        dashboard_passed = dashboard_warm.report()
        results.append(dashboard_passed)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        evidence = build_evidence(
            args.base_url,
            args.predict_rounds if args.target in ("phase7", "all") else 0,
            args.predict_concurrency if args.target in ("phase7", "all") else 0,
            first_stage,
            new_first_token,
            final,
            predict,
            query,
            predict_keepalive=predict_keepalive,
            host_load=host_load,
            strict_provenance=strict_provenance,
            service_name=args.target_service,
            target_container=args.target_container,
            start_meta=start_meta,
            end_meta=end_meta,
            dashboard_stats=dashboard_warm,
            dashboard_stats_cold=dashboard_cold,
            target=args.target,
            target_db_container=args.target_db_container,
        )
        evidence["host_quiet_check"] = quiet_host_check
        args.output.write_text(
            dump_strict_json(evidence),
            encoding="utf-8",
        )
        print(f"  원시 측정치 저장: {args.output}")

    if final is not None and final.tagged:
        print("\n  질의별 최장 소요 (SSE 전체)")
        for tag, ms in final.slowest(5):
            print(f"      {_fmt(ms):>8s}  {tag}")

    print("-" * 62)
    if all(results):
        print("레이턴시 측정 완료 (전부 성공)")
        return 0
    print("레이턴시 측정 중 오류 또는 미달 항목이 있습니다")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
