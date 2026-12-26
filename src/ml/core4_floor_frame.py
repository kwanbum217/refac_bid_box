"""코어4 하한율 초과분 모델의 최신 학습 프레임을 DB 읽기 전용으로 만듭니다.

기존 주간 재학습과 같은 `src/ml/dataset.py` 적재 경로로 최신 낙찰 결과를 읽고,
`src/ml/features.py` 한 곳의 특징 생성 함수로 35개 특징을 만듭니다. 4개 업종
표시(any4 포함)는 `floor_excess_model.core4_industry_codes()` 와
`license_match_clause` EXISTS 조건을 월 단위 묶음 조회로 붙입니다.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

DEFAULT_FEATURE_BATCH_SIZE = 50_000
DEFAULT_FLAG_WINDOW_DAYS = 92
AWARD_METHOD_FAMILIES = ("적격심사", "제한적최저가", "소액수의견적")
INDUSTRY_FLAG_KEYS = ("dispatch", "security", "sanitation", "job_placement")


def award_family(value: Any) -> str:
    """낙찰방법 문자열을 적격심사·제한적최저가·소액수의견적 세 가족으로 접습니다."""
    text = "" if pd.isna(value) else str(value)
    for family in AWARD_METHOD_FAMILIES:
        if text.startswith(family):
            return family
    return "기타"


def _flag_window_bounds(start_at: datetime, end_at: datetime, window_days: int):
    if window_days <= 0:
        raise ValueError("flag_window_days 는 1 이상이어야 합니다.")
    cursor = start_at
    step = timedelta(days=window_days)
    while cursor < end_at:
        window_end = min(end_at, cursor + step)
        yield cursor, window_end
        cursor = window_end


def load_core4_industry_flags(
    db_session: Any,
    *,
    start_at: datetime,
    end_at: datetime,
    window_days: int = DEFAULT_FLAG_WINDOW_DAYS,
) -> pd.DataFrame:
    """기간 안 낙찰 결과의 4개 업종 표시를 EXISTS 절 묶음 조회로 모읍니다."""
    from sqlalchemy import func, or_, select

    from src.app.models.bid_restrictions import BidAnnouncementLicenseLimit
    from src.app.models.bids import BidResult
    from src.app.services.bid_queries import MODEL_INDUSTRY_GROUPS, license_match_clause
    from src.ml.floor_excess_model import core4_industry_codes

    columns = ["bid_ntce_no", *INDUSTRY_FLAG_KEYS]
    if end_at <= start_at:
        return pd.DataFrame(columns=columns)

    code_list = tuple(core4_industry_codes())
    like_clauses = []
    for code in code_list:
        pattern = f"%/{code}%"
        like_clauses.append(BidAnnouncementLicenseLimit.lcns_lmt_nm.like(pattern))
        like_clauses.append(BidAnnouncementLicenseLimit.permsn_indstryty_list.like(pattern))
    license_min_at = db_session.execute(
        select(func.min(BidResult.rl_openg_dt))
        .select_from(BidAnnouncementLicenseLimit)
        .join(
            BidResult,
            (BidResult.bid_ntce_no == BidAnnouncementLicenseLimit.bid_ntce_no)
            & (BidResult.bid_ntce_ord == BidAnnouncementLicenseLimit.bid_ntce_ord)
            & (BidResult.category == "Servc"),
        )
        .where(or_(*like_clauses))
    ).scalar()
    if license_min_at is None:
        return pd.DataFrame(columns=columns)
    if isinstance(license_min_at, str):
        license_min_at = datetime.fromisoformat(license_min_at)
    effective_start = max(start_at, license_min_at)
    if effective_start >= end_at:
        return pd.DataFrame(columns=columns)

    group_keys = tuple(key for key, _label, _codes in MODEL_INDUSTRY_GROUPS)
    group_clauses = {
        key: license_match_clause(
            codes,
            bid_ntce_no_column=BidResult.bid_ntce_no,
            bid_ntce_ord_column=BidResult.bid_ntce_ord,
        )
        for key, _label, codes in MODEL_INDUSTRY_GROUPS
    }
    union_clause = license_match_clause(
        core4_industry_codes(),
        bid_ntce_no_column=BidResult.bid_ntce_no,
        bid_ntce_ord_column=BidResult.bid_ntce_ord,
    )
    labels = {key: clause.label(key) for key, clause in group_clauses.items()}
    flags_by_notice: dict[str, dict[str, bool]] = {}
    for window_start, window_end in _flag_window_bounds(effective_start, end_at, window_days):
        stmt = (
            select(BidResult.bid_ntce_no, *(labels[key] for key in group_keys))
            .where(
                BidResult.category == "Servc",
                BidResult.rl_openg_dt >= window_start,
                BidResult.rl_openg_dt < window_end,
                union_clause,
            )
            .distinct()
        )
        for row in db_session.execute(stmt):
            notice_no = str(row[0])
            entry = flags_by_notice.setdefault(notice_no, dict.fromkeys(INDUSTRY_FLAG_KEYS, False))
            for index, key in enumerate(group_keys, start=1):
                if bool(row[index]):
                    entry[key] = True
    rows = [{"bid_ntce_no": notice_no, **values} for notice_no, values in flags_by_notice.items()]
    if not rows:
        return pd.DataFrame(columns=columns)
    return pd.DataFrame(rows, columns=columns)


def _empty_live_frame(feature_names: list[str]) -> pd.DataFrame:
    columns = [
        *feature_names,
        "openg_dt",
        "winning_rate",
        "raw_lwlt",
        "raw_method",
        "family",
        "bid_ntce_no",
        *INDUSTRY_FLAG_KEYS,
        "any4",
    ]
    return pd.DataFrame(columns=columns)


def build_live_training_frame(
    db_session: Any,
    *,
    feature_batch_size: int = DEFAULT_FEATURE_BATCH_SIZE,
    flag_window_days: int = DEFAULT_FLAG_WINDOW_DAYS,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> pd.DataFrame:
    """운영 DB 만 읽어 실행 시점의 최신 Servc 학습 프레임을 만듭니다."""
    if feature_batch_size <= 0:
        raise ValueError("feature_batch_size 는 1 이상이어야 합니다.")
    from src.ml.dataset import build_training_dataset
    from src.ml.features import (
        apply_categorical_dtypes,
        build_feature_frame,
        collect_category_levels,
    )
    from src.ml.institution_history import attach_institution_history
    from src.ml.repeat_history import attach_repeat_history
    from src.ml.training_config import training_features_for_category

    feature_names = training_features_for_category("Servc")
    raw = build_training_dataset(
        db_session,
        category_code="Servc",
        persist=False,
        compact=True,
        chunk_size=feature_batch_size,
    )
    if raw.empty:
        return _empty_live_frame(feature_names)
    raw = raw[raw["winning_rate"].notna()].copy()
    raw["openg_dt"] = pd.to_datetime(raw["openg_dt"], errors="coerce")
    raw["bid_ntce_no"] = raw["bid_ntce_no"].astype(str)
    raw = raw[raw["openg_dt"].notna()].reset_index(drop=True)
    if raw.empty:
        return _empty_live_frame(feature_names)

    if progress is not None:
        progress({"phase": "dataset_loaded", "rows": len(raw)})
    start_ts = raw["openg_dt"].min().to_pydatetime()
    end_ts = raw["openg_dt"].max().to_pydatetime() + timedelta(seconds=1)
    flags = load_core4_industry_flags(
        db_session,
        start_at=start_ts,
        end_at=end_ts,
        window_days=flag_window_days,
    )
    if progress is not None:
        progress({"phase": "flags_loaded", "flagged_notices": len(flags)})
    raw["bid_ntce_no"] = raw["bid_ntce_no"].astype(str)
    flags["bid_ntce_no"] = flags["bid_ntce_no"].astype(str)
    raw = raw.merge(flags, on="bid_ntce_no", how="left")
    for key in INDUSTRY_FLAG_KEYS:
        if key not in raw.columns:
            raw[key] = False
        raw[key] = raw[key].fillna(False).astype(bool)
    raw["any4"] = raw[list(INDUSTRY_FLAG_KEYS)].any(axis=1)
    raw = raw.sort_values("openg_dt", kind="mergesort").reset_index(drop=True)
    if progress is not None:
        progress({"phase": "histories_start", "rows": len(raw)})
    raw = attach_institution_history(raw)
    raw = attach_repeat_history(raw)
    if progress is not None:
        progress({"phase": "histories_done", "rows": len(raw)})

    chunk_frames: list[pd.DataFrame] = []
    total = len(raw)
    for start in range(0, total, feature_batch_size):
        end = min(total, start + feature_batch_size)
        chunk = raw.iloc[start:end]
        records = chunk.to_dict(orient="records")
        built = build_feature_frame(records, None)
        chunk_frame = pd.DataFrame(built)
        missing = [column for column in feature_names if column not in chunk_frame.columns]
        if missing:
            raise RuntimeError(f"특징 생성 결과에 필요한 열이 없습니다: {missing}")
        chunk_frame = chunk_frame[feature_names].copy()
        chunk_frame["openg_dt"] = chunk["openg_dt"].to_numpy()
        chunk_frame["winning_rate"] = pd.to_numeric(
            chunk["winning_rate"], errors="coerce"
        ).to_numpy(dtype=float)
        chunk_frame["raw_lwlt"] = pd.to_numeric(chunk["lwlt_rate"], errors="coerce").to_numpy(
            dtype=float
        )
        raw_method = chunk["sucsfbid_mthd_nm"].astype("string").fillna("").astype(str)
        chunk_frame["raw_method"] = raw_method.to_numpy()
        chunk_frame["family"] = [award_family(value) for value in raw_method]
        chunk_frame["bid_ntce_no"] = chunk["bid_ntce_no"].astype(str).to_numpy()
        for key in INDUSTRY_FLAG_KEYS:
            chunk_frame[key] = chunk[key].to_numpy(dtype=bool)
        chunk_frame["any4"] = chunk["any4"].to_numpy(dtype=bool)
        chunk_frames.append(chunk_frame)
        if progress is not None:
            progress({"phase": "features", "processed": end, "total": total})
    del raw
    if not chunk_frames:
        return _empty_live_frame(feature_names)
    frame = pd.concat(chunk_frames, ignore_index=True)
    levels = collect_category_levels(frame)
    frame = apply_categorical_dtypes(frame, levels)
    if progress is not None:
        progress({"phase": "done", "rows": len(frame), "features": len(feature_names)})
    return frame
