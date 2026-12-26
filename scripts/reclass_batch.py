#!/usr/bin/env python3
"""비적격심사 코드 용역 공고 첨부를 판정해 JSONL 로 쌓는 배치 실행기.

나라장터 공고 첨부(공고문·과업지시서 등)를 내려받아 텍스트를 추출하고,
`src.app.services.method_reclass_rules.judge_notice_texts` 로 정량평가
(적격심사) 안내 여부를 판정합니다. 결과는 공고당 한 줄 JSONL 로 남기며
DB 에는 쓰지 않습니다.

운영 원칙:
- 나라장터 요청은 간격 1.05초 이상, 동시 요청 1개, 실패 재시도 1회입니다.
- 원본 첨부는 작업 디렉터리에 받고 추출 직후 지웁니다.
- 같은 파일 해시는 다시 내려받지 않고 추출 결과를 재사용합니다.
- `--out` 에 이미 있는 (공고번호, 차수, rule_version) 은 건너뜁니다.
- SIGINT 는 현재 공고를 마친 뒤 종료합니다.

사용법:
    uv run python scripts/reclass_batch.py --codes 낙030022 --limit 5
    uv run python scripts/reclass_batch.py --codes 낙030022 --dry-run
    uv run python scripts/reclass_batch.py --codes 낙030022 --rejudge
    uv run python scripts/reclass_batch.py --notices f162.json --refetch --dry-run
    uv run python scripts/reclass_batch.py --notices f162.json --refetch \
        --max-files 20 --include-other-orders --out refetch.jsonl
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import bindparam  # noqa: E402
from sqlalchemy import text as sql_text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from scripts.text_store import (  # noqa: E402,F401 - 옛 호출부 호환용 재수출을 포함한다.
    CACHE_UNIT_FIELDS,
    DEFAULT_TEXT_STORE,
    SOURCE_EXTRACT,
    TextCache,
    TextStore,
    cache_unit_pair,
    cache_unit_pairs,
    directory_bytes,
    extractor_version,
    resolve_text_store_root,
)
from src.app.services.attachments.extract import (  # noqa: E402
    AttachmentExtractionError,
    extract_text,
)
from src.app.services.bid_queries import BID_INDUSTRY_CODES  # noqa: E402
from src.app.services.method_reclass_rules import (  # noqa: E402
    RULE_VERSION,
    VERDICT_QUALIFICATION,
    VERDICT_UNDETERMINED,
    ReclassVerdict,
    TextSegment,
    judge_notice_texts,
)
from src.rag.industry_terms import title_has_industry_work  # noqa: E402

DEFAULT_CODES = "낙030022"
DEFAULT_SINCE = "2025-01-01"
DEFAULT_PAGE_SIZE = 500
# R-19 조사(2026-12-03)에서 선택 상한 4를 넘는 첨부 때문에 침묵 부분 추출
# 509건, 오류 부분 추출 384건이 남았다. Q-18 실사례 15건(첨부 65개)을 다시
# 받아 재보니 4개를 넘는 첨부가 텍스트를 더한 공고는 6건이었지만 판정 신호를
# 더한 공고는 0건이었다. 신호 회복 근거가 없어 기본값은 4로 유지하고, 원문
# 인용이 목적이면 `--max-files 8` 을 권장한다. 첨부 1개당 내려받기 0.88초와
# 추출 0.34초가 들어 4개를 더 받으면 공고당 약 4.9초가 늘어난다.
DEFAULT_MAX_FILES = 4
DEFAULT_MAX_DISK_GB = 5.0
DEFAULT_THROTTLE_SECONDS = 1.05
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 1
DEFAULT_MAX_FILE_BYTES = 50 * 1024 * 1024
DEFAULT_WORK_DIR = ".cache/reclass_batch/files"
# 주 저장소 공유 텍스트 저장소(scripts/text_store.py). 상대 경로는 주 저장소
# 루트 기준으로 풀리므로 워크트리에서 실행해도 같은 저장소를 쓴다.
DEFAULT_TEXT_CACHE = DEFAULT_TEXT_STORE
DEFAULT_OUT_DIR = ".cache/reclass_batch"
SECONDS_PER_NOTICE_ESTIMATE = 2.31
# R-25 5절 비용 산정: 파일당 스로틀 1.05초와 내려받기 0.88초를 더한 값입니다.
SECONDS_PER_FILE_ESTIMATE = 1.93

# 대상 업종(파견·경비·위생관리·유료직업소개·시설관리) 적격심사 모집단 정의. 일일 판정
# 고리와 신선도 리포트가 같은 정의를 읽도록 정본 코드(업종 코드·제목 라벨)를
# 그대로 부릅니다. 정의를 바꾸려면 `.orca/evidence/core4_prev/coverage.py` 와
# `docs/analysis/core4_textgap_20261215.md` 2장도 함께 고쳐야 합니다.
CORE4_ELIGIBLE_METHOD_CODE = "낙030001"
CORE4_ELIGIBLE_METHOD_NAME_KEYWORD = "적격심사"
# 첨부 원문상 적격심사인 공고가 낙찰방법 코드만 다르게 올라오는 유형입니다.
CORE4_EXTRA_METHOD_CODES: tuple[str, ...] = ("낙030022", "낙030004")
CORE4_CANCELLED_KIND_NAME = "취소공고"
# `src.rag.industry_terms.INDUSTRY_TERM_KEYWORDS` 의 다섯 라벨. 시설관리는 면허
# 코드(1260)로만 고르고 공고명 낱말로는 고르지 않습니다.
CORE4_TITLE_LABELS: tuple[str, ...] = ("청소", "경비", "파견", "직업소개", "위생")
# 공고번호 IN 절 한 번에 넣을 값 수. MySQL max_allowed_packet 과 SQLite 변수
# 상한을 모두 넘지 않게 둡니다.
CORE4_QUERY_BATCH = 500

_NOTICE_KEYWORDS = ("공고문", "입찰공고", "공고")
_TASK_KEYWORDS = ("과업지시서", "과업")
_RFP_KEYWORDS = ("제안요청서", "제안요청", "제안")
_EVAL_KEYWORDS = ("적격심사", "평가기준", "평가", "기준")
_GUIDE_KEYWORDS = ("입찰안내서", "안내서", "안내")

_FILENAME_UNSAFE = re.compile(r"[^\w가-힣.\-]+")


@dataclass(frozen=True)
class NoticeTarget:
    """판정 대상 공고 한 건. DB 행에서 뽑은 최소 필드만 담습니다."""

    bid_ntce_no: str
    bid_ntce_ord: str
    category: str
    source_method_code: str
    raw_data: dict[str, Any]
    bid_ntce_dt: datetime | None = None
    # 같은 공고번호의 다른 차수 (차수, raw_data). 상위 차수부터 정렬해 둡니다.
    other_orders: tuple[tuple[str, dict[str, Any]], ...] = ()


@dataclass(frozen=True)
class AttachmentCandidate:
    """내려받을 첨부 하나. seq 는 ntceSpecDocUrl 번호 또는 std 입니다."""

    seq: str
    name: str
    url: str


@dataclass
class BatchStats:
    """한 코드 실행의 누적 통계입니다."""

    processed: int = 0
    positive: int = 0
    failed: int = 0
    skipped: int = 0
    skipped_uncached: int = 0
    attachments_used: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "processed": self.processed,
            "positive": self.positive,
            "failed": self.failed,
            "skipped": self.skipped,
            "skipped_uncached": self.skipped_uncached,
            "attachments_used": self.attachments_used,
        }


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _parse_since(value: str, label: str = "--since") -> datetime:
    cleaned = value.strip().replace("-", "")
    if len(cleaned) != 8 or not cleaned.isdigit():
        raise ValueError(f"{label} 형식이 잘못되었습니다: {value}")
    return datetime(
        year=int(cleaned[:4]),
        month=int(cleaned[4:6]),
        day=int(cleaned[6:8]),
    )


def _raw_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes)):
        try:
            loaded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _safe_name(name: str) -> str:
    collapsed = _FILENAME_UNSAFE.sub("_", (name or "").strip())
    return collapsed or "attachment"


def _unit_location(
    unit_type: str,
    index: int,
    table_index: int | None,
    cell_index: int | None,
) -> str:
    if unit_type == "page":
        return f"쪽 {index}"
    if unit_type == "para":
        return f"문단 {index}"
    if unit_type == "cell" and table_index is not None and cell_index is not None:
        return f"표 {table_index} 셀 {cell_index}"
    return f"{unit_type} {index}"


def _unit_fields(unit: Any) -> tuple[str, int, str, int | None, int | None]:
    unit_type = str(getattr(unit, "unit_type", "para"))
    index = int(getattr(unit, "index", 0))
    content = str(getattr(unit, "text", "") or "")
    table_index = getattr(unit, "table_index", None)
    cell_index = getattr(unit, "cell_index", None)
    return unit_type, index, content, table_index, cell_index


def notice_attachments(raw: dict[str, Any]) -> list[AttachmentCandidate]:
    """raw_data 에서 첨부 후보를 순서대로 모읍니다. 같은 URL 은 한 번만 씁니다."""
    out: list[AttachmentCandidate] = []
    seen: set[str] = set()
    std_url = str(raw.get("stdNtceDocUrl") or "").strip()
    if std_url:
        out.append(
            AttachmentCandidate(
                seq="std",
                name=str(raw.get("ntceSpecFileNm1") or "stdNtceDoc"),
                url=std_url,
            )
        )
        seen.add(std_url)
    for i in range(1, 11):
        url = str(raw.get(f"ntceSpecDocUrl{i}") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(
            AttachmentCandidate(
                seq=str(i),
                name=str(raw.get(f"ntceSpecFileNm{i}") or f"spec{i}"),
                url=url,
            )
        )
    return out


def _attachment_priority(name: str) -> int:
    if any(keyword in name for keyword in _NOTICE_KEYWORDS + _TASK_KEYWORDS):
        return 0
    if any(keyword in name for keyword in _RFP_KEYWORDS):
        return 1
    if any(keyword in name for keyword in _EVAL_KEYWORDS):
        return 2
    if any(keyword in name for keyword in _GUIDE_KEYWORDS):
        return 3
    return 4


def select_attachments(
    raw: dict[str, Any],
    max_files: int = DEFAULT_MAX_FILES,
) -> list[AttachmentCandidate]:
    """공고문·과업지시서 계열을 먼저 고르고 max_files 개로 자릅니다."""
    if max_files <= 0:
        return []
    candidates = notice_attachments(raw)
    ordered = sorted(
        enumerate(candidates),
        key=lambda item: (_attachment_priority(item[1].name), item[0]),
    )
    criteria = [
        item
        for item in ordered
        if _attachment_priority(item[1].name) == 2 and "적격심사" in item[1].name
    ]
    if not criteria:
        return [candidate for _, candidate in ordered[:max_files]]
    reserved = criteria[0]
    others = [item for item in ordered if item is not reserved]
    selected = [*others[: max_files - 1], reserved]
    selected.sort(key=lambda item: (_attachment_priority(item[1].name), item[0]))
    return [candidate for _, candidate in selected]


def _order_number(order: str) -> int:
    try:
        return int(order)
    except (TypeError, ValueError):
        return 0


def select_notice_attachments(
    raw: dict[str, Any],
    order: str,
    other_orders: Sequence[tuple[str, dict[str, Any]]] = (),
    max_files: int = DEFAULT_MAX_FILES,
) -> list[AttachmentCandidate]:
    """현재 차수와 다른 차수 첨부를 합쳐 이름 우선순위대로 고릅니다.

    같은 이름 우선순위 안에서는 현재 차수, 상위 차수(내림차순), 하위 차수
    (내림차순) 순으로 둡니다. URL 이 같은 첨부는 한 번만 씁니다.
    """
    if max_files <= 0:
        return []
    own_number = _order_number(order)
    ranked: list[tuple[tuple[int, int, int, int], AttachmentCandidate]] = []
    seen_urls: set[str] = set()

    def _collect(
        candidates: Sequence[AttachmentCandidate],
        source_order: str,
    ) -> None:
        source_number = _order_number(source_order)
        if source_order == order:
            rank = 0
        elif source_number > own_number:
            rank = 1
        else:
            rank = 2
        for index, candidate in enumerate(candidates):
            if candidate.url in seen_urls:
                continue
            seen_urls.add(candidate.url)
            ranked.append(
                (
                    (
                        _attachment_priority(candidate.name),
                        rank,
                        -source_number,
                        index,
                    ),
                    candidate,
                )
            )

    _collect(notice_attachments(raw), order)
    for other_order, other_raw in other_orders:
        _collect(notice_attachments(other_raw), other_order)
    ranked.sort(key=lambda item: item[0])
    criteria = [
        item
        for item in ranked
        if _attachment_priority(item[1].name) == 2 and "적격심사" in item[1].name
    ]
    if not criteria:
        return [candidate for _, candidate in ranked[:max_files]]
    reserved = criteria[0]
    others = [item for item in ranked if item is not reserved]
    selected = [*others[: max_files - 1], reserved]
    selected.sort(key=lambda item: item[0])
    return [candidate for _, candidate in selected]


class RateLimiter:
    """요청 간 최소 간격을 보장합니다. 시계와 대기 함수를 주입할 수 있습니다."""

    def __init__(
        self,
        min_interval: float = DEFAULT_THROTTLE_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        now = self._clock()
        if self._last is not None:
            remaining = self._min_interval - (now - self._last)
            if remaining > 0:
                self._sleep(remaining)
                now = self._clock()
        self._last = now


def _allowed_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host == "g2b.go.kr" or host.endswith(".g2b.go.kr")


def _http_get(url: str, timeout: float) -> bytes:
    import httpx

    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        response = client.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36"
                ),
                "Accept": "*/*",
            },
        )
        response.raise_for_status()
        return response.content


class HttpAttachmentFetcher:
    """첨부 하나를 내려받습니다. 모든 시도가 간격 제한을 거칩니다."""

    def __init__(
        self,
        limiter: RateLimiter,
        *,
        fetch: Callable[[str, float], bytes] = _http_get,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = 1.0,
        max_bytes: int = DEFAULT_MAX_FILE_BYTES,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._limiter = limiter
        self._fetch = fetch
        self._timeout = timeout
        self._retries = max(0, retries)
        self._backoff_base = backoff_base
        self._max_bytes = max_bytes
        self._sleep = sleep

    def get(self, url: str) -> bytes | None:
        if not _allowed_url(url):
            log(f"  허용되지 않은 첨부 URL 건너뜀: {url[:100]}")
            return None
        last_error: Exception | None = None
        for attempt in range(self._retries + 1):
            self._limiter.wait()
            try:
                data = self._fetch(url, self._timeout)
            except Exception as exc:
                last_error = exc
            else:
                if len(data) > self._max_bytes:
                    log(f"  첨부 크기 상한 초과 건너뜀: {url[:100]}")
                    return None
                return data
            if attempt < self._retries:
                self._sleep(self._backoff_base * (2**attempt))
        log(f"  첨부 내려받기 실패: {url[:100]} ({last_error})")
        return None


def prepare_output(path: Path) -> set[tuple[str, str, str]]:
    """기존 JSONL 의 완료 키를 읽고, 잘린 마지막 줄은 잘라냅니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        return set()
    data = path.read_bytes()
    if data and not data.endswith(b"\n"):
        cut = data.rfind(b"\n") + 1
        data = data[:cut]
        path.write_bytes(data)
    done: set[tuple[str, str, str]] = set()
    for line in data.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        bid_no = str(record.get("bid_ntce_no") or "")
        order = str(record.get("bid_ntce_ord") or "")
        version = str(record.get("rule_version") or "")
        if bid_no and order and version:
            done.add((bid_no, order, version))
    return done


@dataclass
class _FileText:
    name: str
    pairs: list[tuple[str, str]] = field(default_factory=list)
    error: str | None = None


def _extract_attachment(
    *,
    name: str,
    data: bytes,
    sha: str,
    extractor: Callable[[bytes, str], Sequence[Any]],
    text_cache: TextCache,
) -> list[tuple[str, str]]:
    cached = text_cache.load_hash(sha)
    if cached is None:
        raw_units = extractor(data, name)
        fields = [_unit_fields(unit) for unit in raw_units]
        text_cache.save_hash(sha, fields)
    else:
        fields = list(cached)
    pairs: list[tuple[str, str]] = []
    for unit_type, index, content, table_index, cell_index in fields:
        if not content.strip():
            continue
        location = _unit_location(unit_type, index, table_index, cell_index)
        pairs.append((f"{name}#{location}", content))
    return pairs


def load_cached_notice(
    target: NoticeTarget,
    text_cache: TextCache,
) -> list[tuple[str, str]] | None:
    """공고의 저장된 추출 텍스트를 읽고, 없으면 None을 돌려줍니다."""
    return text_cache.load_notice(target.bid_ntce_no, target.bid_ntce_ord)


def _notice_date(target: NoticeTarget) -> date | None:
    """공고일을 판정용 날짜로 바꿉니다. 값이 없거나 읽을 수 없으면 None 입니다."""
    value = target.bid_ntce_dt
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _estimated_price(target: NoticeTarget) -> int | None:
    """공고 API 추정가격(presmptPrce)을 정수로 줍니다. 없거나 읽을 수 없으면 None 입니다."""
    value = target.raw_data.get("presmptPrce")
    try:
        price = int(Decimal(str(value).replace(",", "")))
    except (InvalidOperation, ValueError):
        return None
    return price if price > 0 else None


def _registration_standard(target: NoticeTarget) -> str | None:
    """공고 등록 정보의 낙찰방법 적용기준(sucsfbidMthdAppStd)을 줍니다.

    첨부 원문이 기준을 지목하지 못한 공고에서 사용자 결정(2026-12-15)이 정한 조건을
    모두 채울 때만 판정 근거로 쓰이므로, 값이 없으면 None 입니다.
    """
    return _raw_text(target.raw_data.get("sucsfbidMthdAppStd"))


def _registration_method_name(target: NoticeTarget) -> str | None:
    """공고 등록 정보의 낙찰방법명(sucsfbidMthdNm)을 줍니다."""
    return _raw_text(target.raw_data.get("sucsfbidMthdNm"))


def _registration_lower_rate(target: NoticeTarget) -> str | None:
    """공고 등록 정보의 낙찰하한율(sucsfbidLwltRate)을 줍니다."""
    value = target.raw_data.get("sucsfbidLwltRate")
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _raw_text(value: Any) -> str | None:
    """raw_data 값이 문자열이면 공백을 정리해 주고, 그 밖의 값이면 None 입니다."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def process_notice(
    target: NoticeTarget,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    download: Callable[[str], bytes | None],
    extractor: Callable[[bytes, str], Sequence[Any]] = extract_text,
    judge: Callable[..., ReclassVerdict] = judge_notice_texts,
    text_cache: TextCache,
    work_dir: Path,
    rejudge: bool = False,
    refetch: bool = False,
) -> dict[str, Any] | None:
    """공고 한 건을 내려받기·추출·판정해 JSONL 레코드로 만듭니다.

    재판정에서 텍스트 캐시가 없으면 판정할 수 없으므로 레코드를 만들지 않고
    None 을 돌려줍니다. 호출부가 건너뜀으로 집계합니다. refetch 는 텍스트
    캐시가 있어도 첨부를 다시 받고, 덮어쓰기 전에 기존 캐시를 .bak 로 남깁니다.
    """
    raw = target.raw_data
    all_urls = {candidate.url for candidate in notice_attachments(raw)}
    for _, other_raw in target.other_orders:
        all_urls.update(candidate.url for candidate in notice_attachments(other_raw))
    chosen = select_notice_attachments(
        raw,
        target.bid_ntce_ord,
        target.other_orders,
        max_files,
    )
    errors: list[str] = []
    pairs: list[tuple[str, str]] | None = None

    if rejudge:
        pairs = load_cached_notice(target, text_cache)
        if pairs is None:
            return None
    else:
        pairs = None if refetch else text_cache.load_notice(target.bid_ntce_no, target.bid_ntce_ord)
        if pairs is None:
            pairs = []
            for attachment in chosen:
                data = download(attachment.url)
                if data is None:
                    # 다운로드 실패 사유를 남겨야 호출부가 일시 실패와 텍스트 없음을
                    # 구분해 실패 기록에 넘길 수 있다.
                    errors.append(f"{attachment.name}: download_failed")
                    continue
                sha = hashlib.sha256(data).hexdigest()
                target_file = work_dir / (
                    f"{target.bid_ntce_no}_{target.bid_ntce_ord}_"
                    f"{attachment.seq}_{_safe_name(attachment.name)}"
                )
                try:
                    work_dir.mkdir(parents=True, exist_ok=True)
                    target_file.write_bytes(data)
                    file_pairs = _extract_attachment(
                        name=attachment.name,
                        data=data,
                        sha=sha,
                        extractor=extractor,
                        text_cache=text_cache,
                    )
                except AttachmentExtractionError as exc:
                    errors.append(f"{attachment.name}: {exc}")
                    continue
                except Exception as exc:
                    errors.append(f"{attachment.name}: {exc}")
                    continue
                finally:
                    with contextlib.suppress(OSError):
                        target_file.unlink()
                if file_pairs:
                    pairs.extend(file_pairs)
            if pairs:
                text_cache.save_notice(
                    target.bid_ntce_no,
                    target.bid_ntce_ord,
                    pairs,
                    backup=refetch,
                )

    units: list[tuple[str, str]] = pairs
    extract_failed = not units
    if extract_failed:
        verdict = ReclassVerdict(
            verdict=VERDICT_UNDETERMINED,
            reason="no_text",
            rule_version=RULE_VERSION,
        )
        if not errors:
            errors.append("no_text")
    else:
        segments: list[TextSegment] = []
        for loc, content in units:
            file_name, _, location = loc.partition("#")
            segments.append(
                TextSegment(
                    file_name=file_name,
                    location=location,
                    text=content,
                )
            )
        verdict = judge(
            segments,
            notice_date=_notice_date(target),
            estimated_price=_estimated_price(target),
            registration_standard=_registration_standard(target),
            registration_method_name=_registration_method_name(target),
            registration_lower_rate=_registration_lower_rate(target),
        )

    return build_record(
        target,
        verdict,
        files_total=len(all_urls),
        files_used=_count_files(units),
        extract_failed=extract_failed,
        error="; ".join(errors)[:500] if errors else None,
    )


def _count_files(units: Sequence[tuple[str, str]]) -> int:
    names = {loc.partition("#")[0] for loc, _ in units}
    return len(names)


def build_record(
    target: NoticeTarget,
    verdict: ReclassVerdict,
    *,
    files_total: int,
    files_used: int,
    extract_failed: bool,
    error: str | None,
) -> dict[str, Any]:
    """notice_method_reclassifications 열과 같은 이름으로 레코드를 만듭니다."""
    return {
        "bid_ntce_no": target.bid_ntce_no,
        "bid_ntce_ord": target.bid_ntce_ord,
        "category": target.category,
        "source_method_code": target.source_method_code,
        "verdict": verdict.verdict,
        "standard_name": verdict.standard_name,
        "standard_issuer": verdict.standard_issuer,
        "standard_ref": verdict.standard_ref,
        "rule_key": verdict.rule_key,
        "pass_score": (float(verdict.pass_score) if verdict.pass_score is not None else None),
        "location": verdict.location,
        "quote": verdict.quote,
        "quote_basis": verdict.quote_basis,
        "rule_id": verdict.rule_id,
        "rule_version": verdict.rule_version,
        "judged_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "files_total": files_total,
        "files_used": files_used,
        "extract_failed": extract_failed,
        "error": error,
    }


def run_batch(
    targets: Iterable[NoticeTarget],
    *,
    out_path: Path,
    text_cache: TextCache,
    work_dir: Path,
    download: Callable[[str], bytes | None],
    extractor: Callable[[bytes, str], Sequence[Any]] = extract_text,
    judge: Callable[..., ReclassVerdict] = judge_notice_texts,
    max_files: int = DEFAULT_MAX_FILES,
    rejudge: bool = False,
    refetch: bool = False,
    stop: threading.Event | None = None,
    progress_every: int = 100,
    max_cache_bytes: int = int(DEFAULT_MAX_DISK_GB * 1024**3),
    total_expected: int | None = None,
    progress_log: Callable[[str], None] = log,
) -> BatchStats:
    """대상 목록을 순서대로 처리하며 JSONL 을 덧붙입니다."""
    done = prepare_output(out_path)
    stats = BatchStats()
    started = time.monotonic()
    seen = 0
    with out_path.open("a", encoding="utf-8") as out:
        for target in targets:
            if stop is not None and stop.is_set():
                progress_log("중단 요청을 받아 현재 공고 뒤에서 멈춥니다.")
                break
            current = text_cache.total_bytes() + directory_bytes(work_dir)
            if current > max_cache_bytes:
                progress_log(
                    "디스크 사용량 상한을 넘어 멈춥니다: "
                    f"{current / (1024**3):.2f}GB > "
                    f"{max_cache_bytes / (1024**3):.2f}GB"
                )
                break
            seen += 1
            key = (target.bid_ntce_no, target.bid_ntce_ord, RULE_VERSION)
            if key in done:
                stats.skipped += 1
                continue
            record = process_notice(
                target,
                max_files=max_files,
                download=download,
                extractor=extractor,
                judge=judge,
                text_cache=text_cache,
                work_dir=work_dir,
                rejudge=rejudge,
                refetch=refetch,
            )
            if record is None:
                stats.skipped_uncached += 1
                if progress_every > 0 and stats.skipped_uncached % progress_every == 0:
                    progress_log(
                        f"진행 {stats.processed}건 양성 {stats.positive} "
                        f"실패 {stats.failed} "
                        f"skipped_uncached={stats.skipped_uncached}"
                    )
                continue
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            done.add(key)
            stats.processed += 1
            stats.attachments_used += int(record["files_used"] or 0)
            if record["verdict"] == VERDICT_QUALIFICATION:
                stats.positive += 1
            if record["extract_failed"]:
                stats.failed += 1
            if progress_every > 0 and stats.processed % progress_every == 0:
                elapsed = max(time.monotonic() - started, 1e-9)
                rate = stats.processed / elapsed
                remaining = max(total_expected - seen, 0) if total_expected is not None else None
                eta = f"{remaining / rate:.0f}s" if remaining is not None else "?"
                progress_log(
                    f"진행 {stats.processed}건 양성 {stats.positive} "
                    f"실패 {stats.failed} "
                    f"skipped_uncached={stats.skipped_uncached} "
                    f"속도 {rate:.2f}건/s 남은 {eta}"
                )
    return stats


def _chunked(values: Sequence[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(values), size):
        yield list(values[start : start + size])


def _load_rows_for_bids(session: Session, bid_nos: Sequence[str]) -> list[Any]:
    """공고번호 묶음의 모든 차수 행을 읽습니다. SELECT 만 씁니다."""
    unique = list(dict.fromkeys(bid_nos))
    rows: list[Any] = []
    sql = """
        SELECT bid_ntce_no, bid_ntce_ord, bid_ntce_dt, category, raw_data
        FROM bid_announcements
        WHERE bid_ntce_no IN :bids
    """
    statement = sql_text(sql).bindparams(bindparam("bids", expanding=True))
    for chunk in _chunked(unique, 500):
        rows.extend(session.execute(statement, {"bids": chunk}).mappings())
    return rows


def _sibling_raws(rows: Sequence[Any]) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """공고번호별 다른 차수 (차수, raw_data) 를 상위 차수부터 모읍니다."""
    grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for row in rows:
        bid_no = str(row["bid_ntce_no"])
        order = str(row["bid_ntce_ord"])
        grouped.setdefault(bid_no, []).append((order, _raw_dict(row["raw_data"])))
    for items in grouped.values():
        items.sort(key=lambda item: -_order_number(item[0]))
    return grouped


def build_notice_targets(
    session: Session,
    notices: Sequence[tuple[str, str]],
    *,
    include_other_orders: bool = False,
) -> list[NoticeTarget]:
    """지정한 (공고번호, 차수) 만 DB 에서 읽어 대상으로 만듭니다.

    --include-other-orders 이면 같은 공고번호의 다른 차수 raw_data 를 상위
    차수부터 대상에 붙입니다.
    """
    if not notices:
        return []
    rows = _load_rows_for_bids(session, [bid_no for bid_no, _ in notices])
    by_key = {(str(row["bid_ntce_no"]), str(row["bid_ntce_ord"])): row for row in rows}
    siblings = _sibling_raws(rows) if include_other_orders else {}
    targets: list[NoticeTarget] = []
    for bid_no, order in notices:
        row = by_key.get((bid_no, order))
        if row is None:
            log(f"  지정 공고를 DB 에서 찾지 못했습니다: {bid_no}_{order}")
            continue
        raw = _raw_dict(row["raw_data"])
        other_orders = (
            tuple(
                (other_order, other_raw)
                for other_order, other_raw in siblings.get(bid_no, ())
                if other_order != order
            )
            if include_other_orders
            else ()
        )
        targets.append(
            NoticeTarget(
                bid_ntce_no=bid_no,
                bid_ntce_ord=order,
                category=str(row.get("category") or "Servc"),
                source_method_code=str(raw.get("sucsfbidMthdCd") or ""),
                raw_data=raw,
                bid_ntce_dt=row.get("bid_ntce_dt"),
                other_orders=other_orders,
            )
        )
    return targets


def summarize_notice_plan(
    targets: Sequence[NoticeTarget],
    *,
    text_cache: TextCache,
    max_files: int = DEFAULT_MAX_FILES,
    rejudge: bool = False,
    refetch: bool = False,
) -> tuple[list[tuple[NoticeTarget, int]], int]:
    """공고별 새로 받을 첨부 수와 합계를 셉니다. 내려받기는 하지 않습니다."""
    plan: list[tuple[NoticeTarget, int]] = []
    total = 0
    for target in targets:
        cached = text_cache.load_notice(target.bid_ntce_no, target.bid_ntce_ord) is not None
        if rejudge or (cached and not refetch):
            needed = 0
        else:
            needed = len(
                select_notice_attachments(
                    target.raw_data,
                    target.bid_ntce_ord,
                    target.other_orders,
                    max_files,
                )
            )
        plan.append((target, needed))
        total += needed
    return plan, total


def parse_notices_file(path: Path) -> list[tuple[str, str]]:
    """지정 공고 목록 파일을 (공고번호, 차수) 목록으로 읽습니다.

    JSON 은 `bid_ntce_no`·`bid_ntce_ord` 키를 가진 객체 목록을 받고, 그 밖의
    파일은 `공고번호_차수` 한 줄 형식으로 읽습니다. 빈 줄과 `#` 주석은 건너뜁니다.
    """
    try:
        content = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"공고 목록을 읽지 못했습니다: {path} ({exc})") from exc
    text = content.strip()
    items: list[Any]
    if text.startswith("[") or text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"공고 목록 JSON 이 잘못되었습니다: {path}") from exc
        if isinstance(payload, dict):
            payload = payload.get("notices", payload.get("items"))
        if not isinstance(payload, list):
            raise ValueError(f"공고 목록 JSON 은 배열이어야 합니다: {path}")
        items = payload
    else:
        items = [
            line
            for line in content.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    notices: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        if isinstance(item, dict):
            bid_no = str(item.get("bid_ntce_no") or "").strip()
            order = str(item.get("bid_ntce_ord") or "").strip()
        else:
            raw = str(item).strip()
            if "_" in raw:
                bid_no, _, order = raw.rpartition("_")
            else:
                parts = raw.split(None, 1)
                if len(parts) != 2:
                    raise ValueError(f"공고 목록 항목 형식이 잘못되었습니다: {item!r}")
                bid_no, order = parts
            bid_no = bid_no.strip()
            order = order.strip()
        if order.isdigit():
            order = order.zfill(3)
        if not bid_no or not order:
            raise ValueError(f"공고 목록 항목 형식이 잘못되었습니다: {item!r}")
        key = (bid_no, order)
        if key in seen:
            continue
        seen.add(key)
        notices.append(key)
    if not notices:
        raise ValueError(f"공고 목록이 비어 있습니다: {path}")
    return notices


def _max_orders(
    session: Session,
    code: str,
    since: datetime,
) -> dict[str, str]:
    sql = """
        SELECT bid_ntce_no, MAX(bid_ntce_ord) AS max_ord
        FROM bid_announcements
        WHERE category = 'Servc'
          AND bid_ntce_dt >= :since
          AND raw_data->>'$.sucsfbidMthdCd' = :code
          AND (
            COALESCE(raw_data->>'$.ntceSpecDocUrl1', '') <> ''
            OR COALESCE(raw_data->>'$.stdNtceDocUrl', '') <> ''
          )
        GROUP BY bid_ntce_no
    """
    rows = session.execute(
        sql_text(sql),
        {"since": since, "code": code},
    ).mappings()
    return {str(row["bid_ntce_no"]): str(row["max_ord"]) for row in rows}


def _core4_license_code_pattern(
    license_codes: Sequence[str] = BID_INDUSTRY_CODES,
) -> re.Pattern[str]:
    """면허제한 정보에서 대상 업종 코드를 찾는 정규식입니다.

    정본 측정(coverage.py)과 같은 `/코드 + 숫자 아님` 모양만 업종 코드로 봅니다.
    `11721` 같은 다른 코드가 `1172` 로 잘못 걸리지 않게 합니다.
    """
    codes = "|".join(re.escape(code) for code in license_codes)
    return re.compile(rf"/({codes})([^0-9]|$)")


def _core4_license_hit_bid_nos(
    session: Session,
    bid_nos: Sequence[str],
    license_codes: Sequence[str] = BID_INDUSTRY_CODES,
) -> set[str]:
    """면허제한정보에 대상 업종 코드가 적힌 공고번호를 고릅니다."""
    if not bid_nos:
        return set()
    pattern = _core4_license_code_pattern(license_codes)
    hits: set[str] = set()
    for start in range(0, len(bid_nos), CORE4_QUERY_BATCH):
        chunk = list(bid_nos[start : start + CORE4_QUERY_BATCH])
        stmt = sql_text(
            """
            SELECT bid_ntce_no, lcns_lmt_nm, permsn_indstryty_list
            FROM bid_announcement_license_limits
            WHERE bid_ntce_no IN :bid_nos
            """
        ).bindparams(bindparam("bid_nos", expanding=True))
        for row in session.execute(stmt, {"bid_nos": chunk}).mappings():
            bid_no = str(row["bid_ntce_no"])
            if bid_no in hits:
                continue
            for column in ("lcns_lmt_nm", "permsn_indstryty_list"):
                value = row[column]
                if value and pattern.search(str(value)):
                    hits.add(bid_no)
                    break
    return hits


def _core4_order_key(value: Any) -> str:
    """차수를 문자열 정렬 키로 맞춥니다. 정본 정의와 같이 세 자리로 채웁니다."""
    order = str(value or "").strip()
    return order.zfill(3) if order.isdigit() else order


def _core4_eligible(raw: Mapping[str, Any]) -> bool:
    """낙찰방법이 적격심사인지 봅니다."""
    if str(raw.get("sucsfbidMthdCd") or "").strip() == CORE4_ELIGIBLE_METHOD_CODE:
        return True
    return CORE4_ELIGIBLE_METHOD_NAME_KEYWORD in str(raw.get("sucsfbidMthdNm") or "")


def _core4_extra_eligible(raw: Mapping[str, Any]) -> bool:
    """기존 모집단에 없는 추가 유형(낙030022·낙030004)인지 봅니다."""
    if _core4_eligible(raw):
        return False
    return str(raw.get("sucsfbidMthdCd") or "").strip() in CORE4_EXTRA_METHOD_CODES


def _core4_title_hit(orders: Sequence[Mapping[str, Any]]) -> bool:
    """어느 차수의 공고명이든 4개 업종 낱말 규칙에 걸리면 참입니다."""
    for row in orders:
        title = str(row["bid_ntce_nm"] or "")
        if not title:
            continue
        if any(title_has_industry_work(title, label) for label in CORE4_TITLE_LABELS):
            return True
    return False


def _core4_row_raw(row: Mapping[str, Any]) -> dict[str, Any]:
    """raw_data 열을 dict 로 풀어 돌려줍니다.

    text() 로 직접 읽으면 JSON 열이 드라이버에 따라 문자열로 오므로 여기서 푸릭니다.
    """
    value = row["raw_data"]
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value:
        try:
            loaded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return loaded if isinstance(loaded, dict) else {}
    return {}


def _core4_row_dt(row: Mapping[str, Any]) -> datetime | None:
    """공고일시 열을 datetime 으로 풀어 돌려줍니다. text() 조회는 문자열로 줄 수 있습니다."""
    value = row["bid_ntce_dt"]
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None


def _core4_target_from_orders(
    bid_no: str,
    orders: Sequence[Mapping[str, Any]],
    *,
    license_hit: bool,
    eligible: Callable[[Mapping[str, Any]], bool] = _core4_eligible,
) -> NoticeTarget | None:
    """공고번호 하나의 차수 행들을 모집단 판정해 대상으로 바꿉니다."""
    latest_index = max(
        range(len(orders)),
        key=lambda index: (
            _core4_order_key(orders[index]["bid_ntce_ord"]),
            _core4_row_dt(orders[index]) or datetime.min,
        ),
    )
    latest = orders[latest_index]
    if str(latest["ntce_kind_nm"] or "") == CORE4_CANCELLED_KIND_NAME:
        return None
    raw = _core4_row_raw(latest)
    if not eligible(raw):
        return None
    if not license_hit and not _core4_title_hit(orders):
        return None
    other_orders = tuple(
        (str(row["bid_ntce_ord"]), other_raw)
        for index, row in enumerate(orders)
        if index != latest_index and (other_raw := _core4_row_raw(row))
    )
    return NoticeTarget(
        bid_ntce_no=bid_no,
        bid_ntce_ord=str(latest["bid_ntce_ord"]),
        category="Servc",
        source_method_code=str(raw.get("sucsfbidMthdCd") or ""),
        raw_data=raw,
        bid_ntce_dt=_core4_row_dt(latest),
        other_orders=other_orders,
    )


def _iter_core4_candidates(
    session: Session,
    *,
    since: datetime,
    until: datetime | None = None,
    eligible: Callable[[Mapping[str, Any]], bool],
    license_codes: Sequence[str] = BID_INDUSTRY_CODES,
) -> list[NoticeTarget]:
    sql = """
        SELECT id, bid_ntce_no, bid_ntce_ord, bid_ntce_nm, bid_ntce_dt, ntce_kind_nm, raw_data
        FROM bid_announcements
        WHERE category = 'Servc'
          AND bid_ntce_dt >= :since
    """
    params: dict[str, Any] = {"since": since}
    if until is not None:
        sql += "  AND bid_ntce_dt < :until\n"
        params["until"] = until
    sql += "        ORDER BY bid_ntce_no, bid_ntce_ord, id\n"
    rows = list(session.execute(sql_text(sql), params).mappings())
    if not rows:
        return []
    by_bid: dict[str, list[Any]] = {}
    for row in rows:
        by_bid.setdefault(str(row["bid_ntce_no"]), []).append(row)
    license_hits = _core4_license_hit_bid_nos(session, list(by_bid), license_codes)
    candidates: list[NoticeTarget] = []
    for bid_no, orders in by_bid.items():
        target = _core4_target_from_orders(
            bid_no,
            orders,
            license_hit=bid_no in license_hits,
            eligible=eligible,
        )
        if target is not None:
            candidates.append(target)
    candidates.sort(
        key=lambda target: (target.bid_ntce_dt or datetime.min, target.bid_ntce_no),
        reverse=True,
    )
    return candidates


def iter_core4_candidates(
    session: Session,
    *,
    since: datetime,
    until: datetime | None = None,
    license_codes: Sequence[str] = BID_INDUSTRY_CODES,
) -> list[NoticeTarget]:
    """대상 업종 적격심사 모집단의 최신 차수를 최근 공고부터 모읍니다.

    `license_codes` 를 좁히면 그 업종 코드(와 공고명 낱말)에 걸리는 공고만 모읍니다.

    모집단 정의(최신 차수, 취소 제외, `낙030001` 또는 낙찰방법명 적격심사, 업종
    코드·제목 라벨)는 `.orca/evidence/core4_prev/coverage.py` 와 같습니다. 다만
    `iter_targets` 와 달리 **첨부 URL 보유를 요구하지 않습니다.** URL 이 없는
    공고도 "근거 없음" 판정 기록을 남겨야 미판정과 구분되기 때문입니다(G6).

    업종 판정은 SQL 이 아니라 파이썬에서 합니다. 하루 창(수백 건)이라 비용이
    작고, 정규식·낱말 규칙을 정본 함수 그대로 쓸 수 있습니다.
    """
    return _iter_core4_candidates(
        session,
        since=since,
        until=until,
        eligible=_core4_eligible,
        license_codes=license_codes,
    )


def iter_core4_extra_candidates(
    session: Session,
    *,
    since: datetime,
    until: datetime | None = None,
) -> list[NoticeTarget]:
    """4개 업종의 추가 유형(낙030022·낙030004) 최신 차수를 모읍니다.

    기존 `iter_core4_candidates` 모집단에 이미 들어간 공고는 빼서 두 모집단을
    겹치지 않게 합니다. 최신 차수·취소 제외·4개 업종 업종 조건은 기존과 같고,
    첨부 URL 보유는 요구하지 않습니다.
    """
    return _iter_core4_candidates(
        session,
        since=since,
        until=until,
        eligible=_core4_extra_eligible,
    )


def iter_core4_daily_candidates(
    session: Session,
    *,
    since: datetime,
    until: datetime | None = None,
) -> list[NoticeTarget]:
    """일일 판정 고리가 처리할 기존 모집단과 추가 유형을 합쳐 돌려줍니다."""
    candidates = iter_core4_candidates(session, since=since, until=until)
    extra = iter_core4_extra_candidates(session, since=since, until=until)
    if not extra:
        return candidates
    seen = {(target.bid_ntce_no, target.bid_ntce_ord) for target in candidates}
    merged = list(candidates)
    for target in extra:
        key = (target.bid_ntce_no, target.bid_ntce_ord)
        if key in seen:
            continue
        seen.add(key)
        merged.append(target)
    merged.sort(
        key=lambda target: (target.bid_ntce_dt or datetime.min, target.bid_ntce_no),
        reverse=True,
    )
    return merged


def core4_backfill_summary(
    session: Session,
    *,
    since: datetime,
    until: datetime | None = None,
) -> dict[str, int]:
    """기간 백필 dry-run 용 대상·판정 현황을 기존/추가로 나눠 셉니다."""
    base = iter_core4_candidates(session, since=since, until=until)
    extra = iter_core4_extra_candidates(session, since=since, until=until)
    combined_keys = [(t.bid_ntce_no, t.bid_ntce_ord) for t in base] + [
        (t.bid_ntce_no, t.bid_ntce_ord) for t in extra
    ]
    judged = find_judged_notice_keys(session, combined_keys, rule_version=RULE_VERSION)
    base_pending = sum(1 for t in base if (t.bid_ntce_no, t.bid_ntce_ord) not in judged)
    extra_pending = sum(1 for t in extra if (t.bid_ntce_no, t.bid_ntce_ord) not in judged)
    return {
        "core4_candidates": len(base),
        "core4_pending": base_pending,
        "extra_candidates": len(extra),
        "extra_pending": extra_pending,
        "extra_with_attachment": sum(1 for target in extra if notice_has_attachment_urls(target)),
        "total_candidates": len(base) + len(extra),
        "total_pending": base_pending + extra_pending,
    }


def count_core4_candidates(
    session: Session,
    *,
    since: datetime,
    until: datetime | None = None,
) -> int:
    """4개 업종 모집단 크기만 셉니다."""
    return len(iter_core4_candidates(session, since=since, until=until))


def notice_has_attachment_urls(target: NoticeTarget) -> bool:
    """공고와 다른 차수를 통틀어 내려받을 첨부 URL 이 있는지 봅니다."""
    if notice_attachments(target.raw_data):
        return True
    for _order, other_raw in target.other_orders:
        if isinstance(other_raw, dict) and notice_attachments(other_raw):
            return True
    return False


def find_judged_notice_keys(
    session: Session,
    keys: Sequence[tuple[str, str]],
    *,
    rule_version: str,
) -> set[tuple[str, str]]:
    """주어진 (공고번호, 차수) 가운데 해당 규칙 버전 판정 행이 있는 키를 고릅니다."""
    if not keys:
        return set()
    wanted = set(keys)
    bid_nos = sorted({bid_no for bid_no, _order in wanted})
    found: set[tuple[str, str]] = set()
    for start in range(0, len(bid_nos), CORE4_QUERY_BATCH):
        chunk = bid_nos[start : start + CORE4_QUERY_BATCH]
        stmt = sql_text(
            """
            SELECT bid_ntce_no, bid_ntce_ord
            FROM notice_method_reclassifications
            WHERE rule_version = :rule_version
              AND bid_ntce_no IN :bid_nos
            """
        ).bindparams(bindparam("bid_nos", expanding=True))
        for row in session.execute(
            stmt,
            {"rule_version": rule_version, "bid_nos": chunk},
        ).mappings():
            key = (str(row["bid_ntce_no"]), str(row["bid_ntce_ord"]))
            if key in wanted:
                found.add(key)
    return found


def iter_targets(
    session: Session,
    code: str,
    *,
    since: datetime,
    limit: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
    include_other_orders: bool = False,
) -> Iterator[NoticeTarget]:
    """최신 공고부터 키셋 페이지네이션으로 대상을 넘깁니다."""
    if page_size <= 0:
        raise ValueError("page_size 는 1 이상이어야 합니다")
    max_orders = _max_orders(session, code, since)
    if not max_orders:
        return
    base = """
        SELECT id, bid_ntce_no, bid_ntce_ord, bid_ntce_nm, bid_ntce_dt, raw_data
        FROM bid_announcements
        WHERE category = 'Servc'
          AND bid_ntce_dt >= :since
          AND raw_data->>'$.sucsfbidMthdCd' = :code
          AND (
            COALESCE(raw_data->>'$.ntceSpecDocUrl1', '') <> ''
            OR COALESCE(raw_data->>'$.stdNtceDocUrl', '') <> ''
          )
    """
    cursor_dt: datetime | None = None
    cursor_id: int | None = None
    emitted = 0
    while True:
        if cursor_dt is None or cursor_id is None:
            sql = base + " ORDER BY bid_ntce_dt DESC, id DESC LIMIT :page_size"
            params: dict[str, Any] = {
                "since": since,
                "code": code,
                "page_size": page_size,
            }
        else:
            sql = (
                base
                + """
                  AND (
                    bid_ntce_dt < :cursor_dt
                    OR (bid_ntce_dt = :cursor_dt AND id < :cursor_id)
                  )
                  ORDER BY bid_ntce_dt DESC, id DESC
                  LIMIT :page_size
                """
            )
            params = {
                "since": since,
                "code": code,
                "cursor_dt": cursor_dt,
                "cursor_id": cursor_id,
                "page_size": page_size,
            }
        rows = list(session.execute(sql_text(sql), params).mappings())
        if not rows:
            return
        siblings = (
            _sibling_raws(
                _load_rows_for_bids(
                    session,
                    [str(row["bid_ntce_no"]) for row in rows],
                )
            )
            if include_other_orders
            else {}
        )
        for row in rows:
            bid_no = str(row["bid_ntce_no"])
            order = str(row["bid_ntce_ord"])
            cursor_dt = row["bid_ntce_dt"]
            cursor_id = int(row["id"])
            if order != max_orders.get(bid_no):
                continue
            emitted += 1
            yield NoticeTarget(
                bid_ntce_no=bid_no,
                bid_ntce_ord=order,
                category="Servc",
                source_method_code=code,
                raw_data=_raw_dict(row["raw_data"]),
                bid_ntce_dt=cursor_dt,
                other_orders=tuple(
                    (other_order, other_raw)
                    for other_order, other_raw in siblings.get(bid_no, ())
                    if other_order != order
                ),
            )
            if limit and emitted >= limit:
                return


def count_targets(session: Session, code: str, since: datetime) -> int:
    sql = """
        SELECT COUNT(DISTINCT bid_ntce_no) AS n
        FROM bid_announcements
        WHERE category = 'Servc'
          AND bid_ntce_dt >= :since
          AND raw_data->>'$.sucsfbidMthdCd' = :code
          AND (
            COALESCE(raw_data->>'$.ntceSpecDocUrl1', '') <> ''
            OR COALESCE(raw_data->>'$.stdNtceDocUrl', '') <> ''
          )
    """
    value = session.execute(
        sql_text(sql),
        {"since": since, "code": code},
    ).scalar()
    return int(value or 0)


def _resolve(path_value: str) -> Path:
    path = Path(path_value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def _out_path_for(code: str, out_arg: str | None, rejudge: bool) -> Path:
    if out_arg:
        return _resolve(out_arg)
    suffix = f"_{RULE_VERSION}" if rejudge else ""
    return _resolve(DEFAULT_OUT_DIR) / f"results_{code}{suffix}.jsonl"


def _notices_out_path(
    code: str,
    out_arg: str | None,
    *,
    rejudge: bool,
    refetch: bool,
) -> Path:
    if out_arg:
        return _resolve(out_arg)
    suffix = "_rejudge" if rejudge else ("_refetch" if refetch else "_notices")
    return _resolve(DEFAULT_OUT_DIR) / f"results_{code}{suffix}.jsonl"


def _fmt_seconds(seconds: float) -> str:
    if seconds >= 3600:
        return f"{seconds / 3600:.1f}시간"
    if seconds >= 60:
        return f"{seconds / 60:.0f}분"
    return f"{seconds:.0f}초"


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="비적격심사 코드 용역 공고 첨부 판정 배치",
    )
    parser.add_argument("--codes", default=DEFAULT_CODES, help="쉼표 구분 업무구분 코드")
    parser.add_argument(
        "--since",
        default=None,
        help=f"공고일 하한 YYYY-MM-DD (생략하면 {DEFAULT_SINCE})",
    )
    parser.add_argument(
        "--until",
        default=None,
        help="공고일 상한 YYYY-MM-DD (포함, 기간 백필·추가 유형 dry-run 용)",
    )
    parser.add_argument("--limit", type=int, default=0, help="코드별 최대 공고 수, 0 은 전체")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument("--out", default=None, help="JSONL 경로, 생략하면 코드별 파일")
    parser.add_argument(
        "--text-cache",
        default=DEFAULT_TEXT_CACHE,
        help="공고 첨부 텍스트 저장소. 기본은 주 저장소 data/text_store",
    )
    parser.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    parser.add_argument(
        "--max-files",
        type=int,
        default=DEFAULT_MAX_FILES,
        help="공고당 최대 첨부 수, 0 은 없음 (기본 4, 원문 인용이면 8 권장)",
    )
    parser.add_argument("--max-disk-gb", type=float, default=DEFAULT_MAX_DISK_GB)
    parser.add_argument("--rejudge", action="store_true", help="텍스트 캐시만으로 재판정")
    parser.add_argument(
        "--notices",
        default=None,
        help="지정 공고 목록 JSON 또는 '공고번호_차수' 줄 파일",
    )
    parser.add_argument(
        "--refetch",
        action="store_true",
        help="지정 공고의 텍스트 캐시를 무시하고 첨부를 다시 받음",
    )
    parser.add_argument(
        "--include-other-orders",
        action="store_true",
        help="같은 공고번호의 다른 차수 raw_data 첨부도 후보에 더함",
    )
    parser.add_argument("--dry-run", action="store_true", help="대상 수와 예상 시간만 출력")
    parser.add_argument(
        "--core4-dry-run",
        action="store_true",
        help="4개 업종 적격심사 모집단 수와 목록만 출력(내려받기·저장 없음)",
    )
    parser.add_argument(
        "--core4-backfill",
        action="store_true",
        help=(
            "기간(--since, --until)을 지정해 4개 업종 추가 유형(낙030022·낙030004)을 "
            "포함한 밀린 공고를 1회 판정·적재. --dry-run 이면 대상 수만 출력"
        ),
    )
    parser.add_argument("--progress-every", type=int, default=100)
    return parser.parse_args(argv)


def _run_core4_backfill_mode(
    session: Session,
    *,
    args: argparse.Namespace,
    since: datetime,
    until: datetime | None,
    text_cache: TextStore,
    work_dir: Path,
) -> int:
    until_label = (until - timedelta(days=1)).date() if until else "현재"
    if args.dry_run:
        summary = core4_backfill_summary(session, since=since, until=until)
        log(
            f"4개 업종 일일 판정 기간 백필 대상 (공고일 {since.date()} ~ {until_label}): "
            f"기존 적격심사 {summary['core4_candidates']}건 · "
            f"추가 유형(낙030022·낙030004) {summary['extra_candidates']}건 · "
            f"합계 {summary['total_candidates']}건"
        )
        log(
            f"현 규칙({RULE_VERSION}) 기준 미판정 합계 {summary['total_pending']}건 "
            f"(기존 {summary['core4_pending']}건 · 추가 {summary['extra_pending']}건) · "
            f"추가 유형 첨부 있음 {summary['extra_with_attachment']}건"
        )
        return 0

    from src.tasks.judge_daily_task import run_core4_backfill

    fetcher = HttpAttachmentFetcher(RateLimiter())
    result = run_core4_backfill(
        session,
        since=since,
        until=until,
        text_cache=text_cache,
        work_dir=work_dir,
        download=fetcher.get,
        limit=args.limit,
        max_files=args.max_files,
    )
    log(
        f"기간 백필 완료: status={result.get('status')} · "
        f"대상 {result.get('candidates')}건(추가 {result.get('extra_candidates')}건) · "
        f"이번 판정 {result.get('judged')}건 · 새 행 {result.get('written')}건 · "
        f"실패 {len(result.get('failures') or [])}건"
    )
    return 0 if result.get("status") == "success" else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.core4_backfill and not args.since:
        log("--core4-backfill 은 --since 기간을 지정해야 합니다.")
        return 2
    codes = [code.strip() for code in args.codes.split(",") if code.strip()]
    if not codes:
        log("처리할 코드가 없습니다.")
        return 2
    try:
        since = _parse_since(args.since or DEFAULT_SINCE)
        until = _parse_since(args.until, "--until") + timedelta(days=1) if args.until else None
    except ValueError as exc:
        log(str(exc))
        return 2
    if until is not None and until <= since:
        log("--until 은 --since 이후 날짜여야 합니다.")
        return 2
    text_cache = TextStore(
        resolve_text_store_root(args.text_cache),
        source=SOURCE_EXTRACT,
        extractor_version=extractor_version(),
    )
    work_dir = _resolve(args.work_dir)
    max_cache_bytes = int(max(args.max_disk_gb, 0.0) * 1024**3)

    notices: list[tuple[str, str]] | None = None
    if args.notices:
        try:
            notices = parse_notices_file(_resolve(args.notices))
        except ValueError as exc:
            log(str(exc))
            return 2

    from src.app.core.db import SessionLocal

    session = SessionLocal()
    try:
        if args.core4_backfill:
            return _run_core4_backfill_mode(
                session,
                args=args,
                since=since,
                until=until,
                text_cache=text_cache,
                work_dir=work_dir,
            )

        if args.core4_dry_run:
            targets = iter_core4_candidates(session, since=since)
            judged = find_judged_notice_keys(
                session,
                [(target.bid_ntce_no, target.bid_ntce_ord) for target in targets],
                rule_version=RULE_VERSION,
            )
            pending = [
                target
                for target in targets
                if (target.bid_ntce_no, target.bid_ntce_ord) not in judged
            ]
            shown = pending[: args.limit] if args.limit else pending
            log(f"4개 업종 적격심사 모집단 {len(targets)}건 (공고일 {since.date()} 이후)")
            log(
                f"현 규칙({RULE_VERSION}) 판정 {len(judged)}건 · "
                f"미판정 {len(pending)}건 · "
                f"첨부 없음 {sum(1 for target in targets if not notice_has_attachment_urls(target))}건"
            )
            for target in shown:
                has_url = "첨부 있음" if notice_has_attachment_urls(target) else "첨부 없음"
                log(f"{target.bid_ntce_no}_{target.bid_ntce_ord} {target.bid_ntce_dt} {has_url}")
            return 0

        if args.dry_run:
            if notices is not None:
                targets = build_notice_targets(
                    session,
                    notices,
                    include_other_orders=args.include_other_orders,
                )
                plan, total_files = summarize_notice_plan(
                    targets,
                    text_cache=text_cache,
                    max_files=args.max_files,
                    rejudge=args.rejudge,
                    refetch=args.refetch,
                )
                for target, needed in plan:
                    log(f"{target.bid_ntce_no}_{target.bid_ntce_ord}: 새 첨부 {needed}개")
                seconds = (
                    total_files * SECONDS_PER_FILE_ESTIMATE
                    + len(plan) * SECONDS_PER_NOTICE_ESTIMATE
                )
                log(
                    f"지정 공고 {len(plan)}건, 새로 받을 첨부 {total_files}개, "
                    f"예상 {_fmt_seconds(seconds)}"
                )
                return 0
            total = 0
            for code in codes:
                count = count_targets(session, code, since)
                if args.limit:
                    count = min(count, args.limit)
                total += count
                log(f"{code}: 대상 {count}건")
            log(f"합계 {total}건, 예상 {_fmt_seconds(total * SECONDS_PER_NOTICE_ESTIMATE)}")
            return 0

        stop = threading.Event()

        def _handle_sigint(_signum: int, _frame: Any) -> None:
            stop.set()
            log("SIGINT: 현재 공고를 마치고 종료합니다.")

        signal.signal(signal.SIGINT, _handle_sigint)

        limiter = RateLimiter()
        fetcher = HttpAttachmentFetcher(limiter)
        grand = BatchStats()

        if notices is not None:
            targets = build_notice_targets(
                session,
                notices,
                include_other_orders=args.include_other_orders,
            )
            out_path = _notices_out_path(
                codes[0],
                args.out,
                rejudge=args.rejudge,
                refetch=args.refetch,
            )
            log(f"지정 공고 {len(targets)}건, 출력 {out_path}")
            stats = run_batch(
                targets,
                out_path=out_path,
                text_cache=text_cache,
                work_dir=work_dir,
                download=fetcher.get,
                max_files=args.max_files,
                rejudge=args.rejudge,
                refetch=args.refetch,
                stop=stop,
                progress_every=args.progress_every,
                max_cache_bytes=max_cache_bytes,
                total_expected=len(targets),
            )
            log(
                f"지정 공고: 완료 처리 {stats.processed}건 양성 {stats.positive} "
                f"실패 {stats.failed} 건너뜀 {stats.skipped} "
                f"skipped_uncached={stats.skipped_uncached}"
            )
            log(f"전체: {stats.as_dict()}")
            return 0

        for code in codes:
            total_expected = count_targets(session, code, since)
            if args.limit:
                total_expected = min(total_expected, args.limit)
            out_path = _out_path_for(code, args.out, args.rejudge)
            log(f"{code}: 대상 {total_expected}건, 출력 {out_path}")
            stats = run_batch(
                iter_targets(
                    session,
                    code,
                    since=since,
                    limit=args.limit,
                    page_size=args.page_size,
                    include_other_orders=args.include_other_orders,
                ),
                out_path=out_path,
                text_cache=text_cache,
                work_dir=work_dir,
                download=fetcher.get,
                max_files=args.max_files,
                rejudge=args.rejudge,
                refetch=args.refetch,
                stop=stop,
                progress_every=args.progress_every,
                max_cache_bytes=max_cache_bytes,
                total_expected=total_expected,
            )
            log(
                f"{code}: 완료 처리 {stats.processed}건 양성 {stats.positive} "
                f"실패 {stats.failed} 건너뜀 {stats.skipped} "
                f"skipped_uncached={stats.skipped_uncached}"
            )
            grand.processed += stats.processed
            grand.positive += stats.positive
            grand.failed += stats.failed
            grand.skipped += stats.skipped
            grand.skipped_uncached += stats.skipped_uncached
            grand.attachments_used += stats.attachments_used
            if stop.is_set():
                break
        log(f"전체: {grand.as_dict()}")
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
