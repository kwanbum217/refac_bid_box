"""Meilisearch 검색 읽기 모델.

원본 MySQL의 공고·낙찰 테이블은 변경하지 않습니다. 활성화 시 검색어 유무와 관계없이
목록 요청을 처리하고, 장애는 API의 HTTP 503 계약으로 전파할 수 있게 호출자에게 알립니다.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.app.core.config import settings
from src.app.models.bids import BidAnnouncement, BidResult
from src.app.services.band_regime_lookup import (
    attachment_regime_key,
    lookup_attachment_regimes,
)
from src.app.services.method_reclass_store import (
    MethodReclassification,
    lookup_method_reclassifications,
    reclass_verdict_and_rule_key,
)

logger = logging.getLogger(__name__)

INDEX_UID = "bid_records"

# 정렬 파라미터가 있는 검색에서 정렬을 typo·proximity 계산보다 먼저 적용합니다.
# 기본 순서는 sort 가 attribute 뒤에 있어 키워드에 걸린 후보 전부의 근접도를 계산한
# 뒤에야 정렬했습니다. 정렬 파라미터가 없는 검색은 sort 규칙을 건너뛰므로 나머지
# 규칙의 상대 순서는 기본값과 같습니다.
RANKING_RULES = ["words", "sort", "typo", "proximity", "attribute", "exactness"]

_LICENSE_CODE_PATTERN = re.compile(r"/(\d{4})(?!\d)")


def extract_license_codes(*texts: str | None) -> list[str]:
    codes: set[str] = set()
    for text in texts:
        if not text:
            continue
        for match in _LICENSE_CODE_PATTERN.finditer(text):
            codes.add(match.group(1))
    return sorted(codes)


SYNC_BATCH_SIZE = 1_000
DOCUMENT_ID_BATCH_SIZE = 10_000
INDEX_MAX_TOTAL_HITS = 10_000_000


class SearchBackendUnavailable(RuntimeError):
    """검색 인덱스를 사용할 수 없을 때 API 경계까지 전달하는 오류입니다."""


@dataclass(frozen=True)
class SearchPage:
    ids: list[int]
    has_next: bool


def _region_codes(*values: str | None) -> list[str]:
    from src.app.services.bid_queries import BID_REGION_CHOICES

    text = " ".join(value or "" for value in values)
    return [
        item["code"]
        for item in BID_REGION_CHOICES
        if any(alias in text for alias in item["aliases"])
    ]


def _region_rank(codes: list[str]) -> int:
    from src.app.services.bid_queries import BID_REGION_CHOICES

    return min(
        (index + 1 for index, item in enumerate(BID_REGION_CHOICES) if item["code"] in codes),
        default=999,
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def announcement_document(
    row: BidAnnouncement,
    license_codes: list[str] | None = None,
    participation_region_names: Sequence[str] | None = None,
    attachment_regime: str | None = None,
    method_reclass: MethodReclassification | str | None = None,
    method_reclass_rule_key: str | None = None,
) -> dict[str, Any]:
    # 판정 정본은 bid_queries 에 있고, 이 모듈은 bid_queries 를 지연 import 합니다
    # (bid_queries 가 이 모듈을 함수 안에서 import 하므로 최상단 import 는 순환입니다).
    from src.app.services.bid_queries import (
        CANCELLED_NTCE_KIND,
        filter_amount_value,
        is_private_contract,
        is_qualification_analyzable,
        is_qualification_announcement,
    )

    method_reclass, method_reclass_rule_key = reclass_verdict_and_rule_key(
        method_reclass, method_reclass_rule_key
    )

    region_codes = _region_codes(row.dminstt_nm, row.ntce_instt_nm)
    participation_region_codes = _region_codes(*(participation_region_names or []))
    return {
        # 차수가 새로 수집돼도 기존 문서를 교체해야 하므로 DB PK가 아니라 공고의
        # 업무구분+번호를 읽기 모델의 안정 ID로 씁니다.
        "id": f"announcement_{row.category}_{row.bid_ntce_no}",
        "source_id": row.id,
        "dataset": "announcement",
        "bid_ntce_no": row.bid_ntce_no,
        "bid_ntce_nm": row.bid_ntce_nm or "",
        "dminstt_nm": row.dminstt_nm or "",
        "ntce_instt_nm": row.ntce_instt_nm or "",
        "category": row.category,
        "qualification_analyzable": is_qualification_analyzable(
            row, attachment_regime, method_reclass, method_reclass_rule_key
        ),
        # 목록 뱃지 대상(적격심사 공고)입니다. 위 계산 가능 여부와 분리되어 있어,
        # 기관 자체 기준으로 차단된 공고도 뱃지는 달고 계산 불가만 표시할 수 있습니다.
        "qualification": is_qualification_announcement(
            row, method_reclass, method_reclass_rule_key
        ),
        # 색인에는 (공고번호, 업무구분)마다 최신 차수 행만 들어가므로 이 값은 그
        # 공고번호의 최신 차수 취소 여부입니다. 목록 질의는 재색인 전 옛 문서도
        # 통과하도록 '!= true' 로 거릅니다(필드 없는 문서는 통과).
        "is_cancelled": row.ntce_kind_nm == CANCELLED_NTCE_KIND,
        "region_codes": region_codes,
        # 발주처 지역(region_codes)과 달리 실제 참가가능지역 제한입니다. 지역 제한
        # 필터는 이 필드를 기준으로 걸어 SQL 경로와 같은 결과를 냅니다.
        "participation_region_codes": participation_region_codes,
        "region_rank": _region_rank(region_codes),
        "license_codes": sorted(set(license_codes)) if license_codes else [],
        "bid_ntce_dt": _iso(row.bid_ntce_dt),
        "bid_clse_dt": _iso(row.bid_clse_dt),
        "base_amount": row.resolved_base_amount,
        # 금액 구간 필터의 정본 값입니다. 추정가격, 없으면 기초금액이며 SQL 경로의
        # coalesce 와 같은 축입니다. Meilisearch 필터에는 함수가 없어 문서에 미리
        # 계산해 두고, 두 경로가 같은 경계 상수를 씁니다.
        "presmpt_prce": row.presmpt_prce,
        "filter_amount": filter_amount_value(row.presmpt_prce, row.base_amount),
        # 계약방법 필터(수의계약 제외·수의계약만)가 쓰는 판정입니다. 계약방법명에
        # '수의'가 없거나 비어 있으면 거짓입니다.
        "is_private_contract": is_private_contract(row.cntrct_mthd_nm),
        "collected_at": _iso(row.collected_at),
    }


def result_document(row: BidResult, license_codes: list[str] | None = None) -> dict[str, Any]:
    region_codes = _region_codes(row.dminstt_nm)
    return {
        "id": f"result_{row.id}",
        "source_id": row.id,
        "dataset": "result",
        "bid_ntce_no": row.bid_ntce_no,
        "bid_ntce_nm": row.bid_ntce_nm or "",
        "dminstt_nm": row.dminstt_nm or "",
        "bidwinnr_nm": row.bidwinnr_nm or "",
        "category": row.category,
        "region_codes": region_codes,
        "region_rank": _region_rank(region_codes),
        # 낙찰 결과도 공고의 면허제한 행에서 뽑은 업종 코드로 4개 업종 제한 여부를
        # 판정합니다. 값이 비면 목록 업종 필터에서 빠지므로 재색인이 필요합니다.
        "license_codes": sorted(set(license_codes)) if license_codes else [],
        "rl_openg_dt": _iso(row.rl_openg_dt),
        "sucsf_bid_amt": row.sucsf_bid_amt,
        "sucsf_bid_rate": float(row.sucsf_bid_rate) if row.sucsf_bid_rate is not None else None,
        "collected_at": _iso(row.collected_at),
    }


class MeiliSearchClient:
    def __init__(self, *, base_url: str | None = None, master_key: str | None = None):
        self.base_url = (base_url or settings.MEILI_URL).rstrip("/")
        self.master_key = settings.MEILI_MASTER_KEY if master_key is None else master_key

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.master_key}"} if self.master_key else {}

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = httpx.request(
                method,
                f"{self.base_url}{path}",
                headers=self._headers,
                timeout=settings.MEILI_TIMEOUT_SECONDS,
                **kwargs,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise SearchBackendUnavailable("Meilisearch에 연결할 수 없습니다.") from exc
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise SearchBackendUnavailable("Meilisearch 응답을 해석할 수 없습니다.") from exc

    def configure_index(self) -> None:
        try:
            self._request("POST", "/indexes", json={"uid": INDEX_UID, "primaryKey": "id"})
        except SearchBackendUnavailable:
            # 이미 존재하는 인덱스는 409을 돌려도 이후 설정·upsert는 정상입니다.
            # 연결 실패와 구별하려고 먼저 상태를 확인합니다.
            self._request("GET", f"/indexes/{INDEX_UID}")
        self._request(
            "PATCH",
            f"/indexes/{INDEX_UID}/settings",
            json={
                "rankingRules": RANKING_RULES,
                "searchableAttributes": [
                    "bid_ntce_nm",
                    "bid_ntce_no",
                    "dminstt_nm",
                    "ntce_instt_nm",
                    "bidwinnr_nm",
                ],
                "filterableAttributes": [
                    "dataset",
                    "category",
                    "qualification",
                    "qualification_analyzable",
                    "is_cancelled",
                    "is_private_contract",
                    "region_codes",
                    "participation_region_codes",
                    "license_codes",
                    "sucsf_bid_rate",
                    "filter_amount",
                ],
                "sortableAttributes": [
                    "bid_ntce_dt",
                    "bid_clse_dt",
                    "base_amount",
                    "rl_openg_dt",
                    "sucsf_bid_amt",
                    "sucsf_bid_rate",
                    "region_rank",
                    "source_id",
                ],
                "pagination": {"maxTotalHits": INDEX_MAX_TOTAL_HITS},
            },
        )

    def upsert(self, documents: list[dict[str, Any]]) -> None:
        if documents:
            self._request("POST", f"/indexes/{INDEX_UID}/documents", json=documents)

    def iter_document_ids(
        self, dataset: str, *, batch_size: int = DOCUMENT_ID_BATCH_SIZE
    ) -> Iterator[str]:
        """dataset 에 속한 문서 id 를 페이지 단위로 끝까지 순회합니다.

        검색 API 의 offset 상한(maxTotalHits)을 피하려고 documents API 를 limit·offset
        으로 순회합니다. filter 질의 대신 dataset 필드를 함께 받아 클라이언트에서
        거르므로, 문서 조회의 필터 지원 여부에 기대지 않습니다. 문서 본문은 받지
        않으므로 페이지당 응답은 (id, dataset) 두 필드뿐입니다.
        """
        offset = 0
        while True:
            payload = self._request(
                "GET",
                f"/indexes/{INDEX_UID}/documents",
                params={
                    "fields": "id,dataset",
                    "limit": batch_size,
                    "offset": offset,
                },
            )
            rows = payload.get("results")
            if not isinstance(rows, list):
                raise SearchBackendUnavailable("Meilisearch 응답에 문서 목록이 없습니다.")
            page = [
                str(row["id"])
                for row in rows
                if isinstance(row, dict)
                and row.get("dataset") == dataset
                and row.get("id") is not None
            ]
            yield from page
            offset += len(rows)
            total = payload.get("total")
            if len(rows) < batch_size or (isinstance(total, int) and offset >= total):
                return

    def delete_documents(self, ids: Sequence[str]) -> int | None:
        """documents/delete-batch 로 문서를 지우고 taskUid 를 돌려줍니다."""
        if not ids:
            return None
        payload = self._request(
            "POST",
            f"/indexes/{INDEX_UID}/documents/delete-batch",
            json=list(ids),
        )
        task_uid = payload.get("taskUid")
        return task_uid if isinstance(task_uid, int) else None

    def search(
        self,
        *,
        query: str,
        dataset: str,
        category: str | None,
        region: str | None,
        sort: list[str],
        offset: int,
        limit: int,
        license_code: str | None = None,
        license_codes: Sequence[str] | None = None,
        qualification_only: bool = False,
        qualification_include_blocked: bool = False,
        amount_band: str = "",
        contract: str = "",
    ) -> SearchPage:
        filters = [f"dataset = {json.dumps(dataset, ensure_ascii=False)}"]
        if dataset == "announcement":
            # 최신 차수가 취소공고인 공고는 목록 기본 조건에서 뺍니다. 아직 재색인하지
            # 않은 문서에는 이 필드가 없으므로 '!= true' 로 걸러 옛 문서는 통과시킵니다.
            filters.append("is_cancelled != true")
        if category:
            filters.append(f"category = {json.dumps(category, ensure_ascii=False)}")
        if region:
            # 공고의 지역 제한은 참가가능지역 기준입니다. 낙찰 결과에는 참가가능지역이
            # 없으므로 기관명 기반 region_codes 를 그대로 씁니다.
            region_field = (
                "participation_region_codes" if dataset == "announcement" else "region_codes"
            )
            filters.append(f"{region_field} = {json.dumps(region, ensure_ascii=False)}")
        # 코드 하나면 기존과 같은 등호 필터를, 둘 이상이면 하나라도 해당하면 통과하는
        # IN 필터를 만듭니다.
        if license_codes:
            if len(license_codes) == 1:
                filters.append(
                    f"license_codes = {json.dumps(license_codes[0], ensure_ascii=False)}"
                )
            else:
                encoded = ", ".join(json.dumps(code, ensure_ascii=False) for code in license_codes)
                filters.append(f"license_codes IN [{encoded}]")
        elif license_code:
            filters.append(f"license_codes = {json.dumps(license_code, ensure_ascii=False)}")
        if qualification_include_blocked:
            # 적격심사 공고 전체 조건입니다. 계산 가능 여부와 무관하게 뱃지 대상
            # 공고를 모두 돌려줍니다.
            filters.append("qualification = true")
        elif qualification_only:
            filters.append("qualification_analyzable = true")
        if amount_band or contract:
            # 경계·판정 상수는 SQL 경로와 같은 곳(bid_queries)에서 가져옵니다.
            from src.app.services.bid_queries import (
                CONTRACT_FILTER_EXCLUDE_PRIVATE,
                CONTRACT_FILTER_ONLY_PRIVATE,
                amount_band_bounds,
            )

            if amount_band:
                bounds = amount_band_bounds(amount_band)
                if bounds is not None:
                    lower, upper = bounds
                    if lower is not None:
                        filters.append(f"filter_amount >= {lower}")
                    if upper is not None:
                        filters.append(f"filter_amount < {upper}")
            if contract == CONTRACT_FILTER_ONLY_PRIVATE:
                filters.append("is_private_contract = true")
            elif contract == CONTRACT_FILTER_EXCLUDE_PRIVATE:
                filters.append("is_private_contract = false")
        if dataset == "result" and any(
            item in {"sucsf_bid_rate:asc", "sucsf_bid_rate:desc"} for item in sort
        ):
            filters.append("sucsf_bid_rate IS NOT NULL")
        payload = self._request(
            "POST",
            f"/indexes/{INDEX_UID}/search",
            json={
                "q": query,
                "filter": " AND ".join(filters),
                "sort": sort,
                "offset": offset,
                "limit": limit,
                "attributesToRetrieve": ["source_id"],
            },
        )
        try:
            ids = [int(hit["source_id"]) for hit in payload.get("hits", [])]
        except (KeyError, TypeError, ValueError) as exc:
            raise SearchBackendUnavailable("Meilisearch 응답에 원본 PK가 없습니다.") from exc
        estimated_total = payload.get("estimatedTotalHits")
        has_next = (
            estimated_total > offset + len(ids)
            if isinstance(estimated_total, int)
            else len(ids) == limit
        )
        return SearchPage(ids=ids, has_next=has_next)

    def count(self, *, dataset: str) -> int:
        """dataset 필터에 해당하는 문서의 정확한 총 건수를 돌려줍니다.

        offset·limit 검색은 추정치 estimatedTotalHits 만 주므로 page·hitsPerPage 로
        조회해 정확한 totalHits 를 읽습니다. 문서 본문은 받지 않으며 전체를 내려받아
        세지 않습니다.
        """
        payload = self._request(
            "POST",
            f"/indexes/{INDEX_UID}/search",
            json={
                "q": "",
                "filter": f"dataset = {json.dumps(dataset, ensure_ascii=False)}",
                "page": 1,
                "hitsPerPage": 1,
                "attributesToRetrieve": ["id"],
            },
        )
        total = payload.get("totalHits")
        if not isinstance(total, int) or isinstance(total, bool):
            raise SearchBackendUnavailable("Meilisearch 응답에 정확한 총 건수가 없습니다.")
        return total


def _latest_announcements(db: Session, collected_since: datetime | None):
    from src.app.services.bid_queries import latest_announcement_filter

    stmt = latest_announcement_filter(select(BidAnnouncement), collected_since=collected_since)
    if collected_since:
        stmt = stmt.where(BidAnnouncement.collected_at >= collected_since)
    return (
        db.execute(stmt.execution_options(stream_results=True)).scalars().yield_per(SYNC_BATCH_SIZE)
    )


def _license_codes_by_key(
    db: Session, pairs: set[tuple[str, str]]
) -> dict[tuple[str, str], list[str]]:
    """공고 키 묶음의 면허제한 업종 코드를 한 번의 질의로 모읍니다.

    공고·낙찰 결과 배치 빌더가 함께 씁니다. 키는 (공고번호, 차수)이고 차수가 비면
    '000' 으로 맞춥니다. 묶음 IN 질의 한 번이므로 행마다 단건 질의가 생기지 않습니다.
    """
    from sqlalchemy import tuple_

    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit

    if not pairs:
        return {}
    limits = (
        db.execute(
            select(BidAnnouncementLicenseLimit).where(
                tuple_(
                    BidAnnouncementLicenseLimit.bid_ntce_no,
                    BidAnnouncementLicenseLimit.bid_ntce_ord,
                ).in_(pairs)
            )
        )
        .scalars()
        .all()
    )
    codes_by_key: dict[tuple[str, str], list[str]] = {}
    for limit in limits:
        codes = extract_license_codes(limit.lcns_lmt_nm, limit.permsn_indstryty_list)
        if codes:
            key = (limit.bid_ntce_no, limit.bid_ntce_ord)
            codes_by_key.setdefault(key, []).extend(codes)
    return codes_by_key


def _build_announcement_batch(db: Session, rows: list[BidAnnouncement]) -> list[dict[str, Any]]:
    from sqlalchemy import tuple_

    from src.app.models.bid_restrictions import BidAnnouncementParticipationRegion

    if not rows:
        return []

    pairs = {(row.bid_ntce_no, row.bid_ntce_ord or "000") for row in rows}
    limits_by_key = _license_codes_by_key(db, pairs)
    region_rows = (
        db.execute(
            select(BidAnnouncementParticipationRegion).where(
                tuple_(
                    BidAnnouncementParticipationRegion.bid_ntce_no,
                    BidAnnouncementParticipationRegion.bid_ntce_ord,
                ).in_(pairs)
            )
        )
        .scalars()
        .all()
    )

    regions_by_key: dict[tuple[str, str], list[str]] = {}
    for region in region_rows:
        if not region.prtcpt_psbl_rgn_nm:
            continue
        key = (region.bid_ntce_no, region.bid_ntce_ord)
        regions_by_key.setdefault(key, []).append(region.prtcpt_psbl_rgn_nm)

    # 색인 문서의 적격심사 판정도 목록 배지·분석 API 와 같은 갈래를 쓰도록 배치 단위로
    # 한 번만 조회합니다. 공고별 단건 질의로 늘리지 않습니다.
    batch_keys = [attachment_regime_key(row) for row in rows]
    attachment_regimes = lookup_attachment_regimes(db, batch_keys)
    method_reclassifications = lookup_method_reclassifications(db, batch_keys)

    batch_docs: list[dict[str, Any]] = []
    for row in rows:
        key = (row.bid_ntce_no, row.bid_ntce_ord or "000")
        codes = sorted(set(limits_by_key.get(key, [])))
        batch_docs.append(
            announcement_document(
                row,
                license_codes=codes,
                participation_region_names=regions_by_key.get(key, []),
                attachment_regime=attachment_regimes.get(attachment_regime_key(row)),
                method_reclass=method_reclassifications.get(attachment_regime_key(row)),
            )
        )
    return batch_docs


def _announcement_batches(
    db: Session, rows: Iterable[BidAnnouncement]
) -> Iterable[list[dict[str, Any]]]:
    current_rows: list[BidAnnouncement] = []
    for row in rows:
        current_rows.append(row)
        if len(current_rows) == SYNC_BATCH_SIZE:
            yield _build_announcement_batch(db, current_rows)
            current_rows = []
    if current_rows:
        yield _build_announcement_batch(db, current_rows)


def _build_result_batch(db: Session, rows: list[BidResult]) -> list[dict[str, Any]]:
    """낙찰 결과 묶음에 공고의 면허제한 업종 코드를 붙여 색인 문서로 만듭니다.

    공고 배치와 같은 방식으로 (공고번호, 차수) 묶음을 한 번의 IN 질의로 조회합니다.
    업종 제한 행이 없는 결과는 빈 코드가 되고, 결과 목록 업종 필터에서 빠집니다.
    """
    if not rows:
        return []

    pairs = {(row.bid_ntce_no, row.bid_ntce_ord or "000") for row in rows}
    codes_by_key = _license_codes_by_key(db, pairs)
    batch_docs: list[dict[str, Any]] = []
    for row in rows:
        key = (row.bid_ntce_no, row.bid_ntce_ord or "000")
        batch_docs.append(result_document(row, license_codes=codes_by_key.get(key, [])))
    return batch_docs


def _result_batches(db: Session, rows: Iterable[BidResult]) -> Iterable[list[dict[str, Any]]]:
    current_rows: list[BidResult] = []
    for row in rows:
        current_rows.append(row)
        if len(current_rows) == SYNC_BATCH_SIZE:
            yield _build_result_batch(db, current_rows)
            current_rows = []
    if current_rows:
        yield _build_result_batch(db, current_rows)


def upsert_announcement_documents(
    db: Session,
    rows: Iterable[BidAnnouncement],
    *,
    client: MeiliSearchClient | None = None,
) -> int:
    """주어진 공고의 색인 문서만 현재 DB 상태로 다시 upsert 합니다.

    첨부 판별 갈래가 새로 분류된 공고처럼 일부 문서만 갱신할 때 씁니다. 문서 생성·판정은
    `sync_search_index` 와 같은 경로를 재사용하며, `MEILI_ENABLED` 가 거짓이면 아무것도
    하지 않습니다. 저장된 문서 수를 돌려줍니다.
    """
    if not settings.MEILI_ENABLED:
        return 0
    target = client or MeiliSearchClient()
    written = 0
    batch: list[BidAnnouncement] = []
    for row in rows:
        batch.append(row)
        if len(batch) == SYNC_BATCH_SIZE:
            documents = _build_announcement_batch(db, batch)
            target.upsert(documents)
            written += len(documents)
            batch = []
    if batch:
        documents = _build_announcement_batch(db, batch)
        target.upsert(documents)
        written += len(documents)
    if written:
        logger.info("Meilisearch 공고 문서 갱신: %s건", written)
    return written


def sync_search_index(db: Session, *, collected_since: datetime | None = None) -> dict[str, int]:
    """초기 전체 또는 최근 수집분을 Meilisearch 읽기 모델로 upsert 합니다."""
    client = MeiliSearchClient()
    client.configure_index()
    counts = {"announcements": 0, "results": 0}
    # 공고·낙찰 결과 모두 서버 측 커서로 스트리밍합니다. 같은 연결로 제한정보를 조회하면
    # pymysql 이 "Previous unbuffered result was left incomplete" 를 내고 스트림이 첫
    # 배치에서 끊겨 색인이 조용히 누락됩니다(2026-09-14 실측: 1,000건에서 중단).
    # 제한정보 조회는 별도 연결로 합니다.
    lookup_db = Session(bind=db.get_bind())
    try:
        for batch in _announcement_batches(lookup_db, _latest_announcements(db, collected_since)):
            client.upsert(batch)
            counts["announcements"] += len(batch)

        result_stmt = select(BidResult)
        if collected_since:
            result_stmt = result_stmt.where(BidResult.collected_at >= collected_since)
        results = (
            db.execute(result_stmt.execution_options(stream_results=True))
            .scalars()
            .yield_per(SYNC_BATCH_SIZE)
        )
        for batch in _result_batches(lookup_db, results):
            client.upsert(batch)
            counts["results"] += len(batch)
    finally:
        lookup_db.close()
    logger.info(
        "Meilisearch 동기화 완료: 공고 %s, 낙찰 %s", counts["announcements"], counts["results"]
    )
    return counts
