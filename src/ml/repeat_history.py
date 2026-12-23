"""
src/ml/repeat_history.py

같은 발주처가 반복 발주하는 사업의 과거 낙찰 이력을 계산하는 모듈.

용역은 청소·경비·통학버스·방과후프로그램처럼 **같은 기관이 1~2년 주기로 같은
사업을 다시 발주**합니다. 2025년 검증 표본의 26.05% 가 재발주 건이고, 재발주
주기 중앙값은 358일입니다. 그리고 재발주 건의 낙찰률은 **직전 회차와의 절대차
중앙값이 0.252%p** 로 사실상 그대로 재현됩니다.

공고명을 분야 분류로 쓰는 것과는 다릅니다. 분야 신호는 이미 소분류 200종이
담고 있어 TF-IDF 를 얹어도 개선이 없었습니다(RMSE -0.19%). 반면 공고명을
**개체 식별 키**로 써서 재발주 이력을 붙이면 전체 RMSE 가 3.1% 내려갑니다.
근거: docs/design/servc_repeat_procurement_20260803.md

경로가 둘이고 정의는 하나여야 합니다 (AGENTS.md 6항, train/serve skew 금지).

| 경로 | 함수 | 방식 |
| --- | --- | --- |
| 학습 | `attach_repeat_history` | 프레임 전체를 pandas 로 한 번에 |
| 추론 | `lookup_repeat_history` | 같은 기관 이력을 조회해 제목으로 매칭 |

양쪽 모두 `normalize_title` 로 키를 만들고 **기준 시점 이전 개찰 건만** 씁니다.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from src.ml.institution_history import _time_sort_order

if TYPE_CHECKING:
    import pandas as pd

# 회차·연도·긴급 표기를 지워야 같은 사업의 서로 다른 해 공고가 한 키로 묶입니다.
# "2026학년도 창남초등학교 통학버스 임차 용역 입찰 공고" 와
# "2025학년도 창남초등학교 통학버스 임차 용역 재공고" 는 같은 사업입니다.
_BRACKET_RE = re.compile(r"[\[\(\{<][^\]\)\}>]*[\]\)\}>]")
_YEAR_RE = re.compile(r"(19|20)\d{2}\s*(학년도|년도|년분|년)?")
_NOISE_RE = re.compile(
    # 긴 표기를 먼저 둬야 합니다. "입찰" 을 앞에 두면 "입찰공고" 의 뒷글자가 남습니다.
    r"(재공고|재입찰|긴급|입찰공고|입찰|공고|제\s*\d+\s*차|\d+차|소액수의|견적|"
    r"단가계약|총액계약|변경|정정|취소|연장|추가)"
)
_NONWORD_RE = re.compile(r"[^가-힣A-Za-z]+")

# 정규화 후 이보다 짧으면 서로 다른 사업이 한 키로 뭉칩니다. 이력을 붙이지 않습니다.
MIN_TITLE_LENGTH = 4

RATE_COLUMN = "winning_rate"
TIME_COLUMN = "openg_dt"
TITLE_COLUMN = "bid_ntce_nm"
INSTITUTION_COLUMN = "dminstt_nm"

# institution_history 와 같은 이상치 기준을 씁니다.
VALID_RATE_MIN = 50.0
VALID_RATE_MAX = 120.0

DEFAULT_REPEAT_RATE = 0.925
NO_HISTORY_DAYS = -1.0

REPEAT_FEATURES = (
    "is_repeat",
    "repeat_cnt",
    "repeat_hist_rate",
    "repeat_prev_rate",
    "repeat_hist_std",
    "repeat_days_since",
)


def normalize_title(text: Any) -> str:
    """공고명을 재발주 매칭 키로 정규화합니다.

    학습과 추론이 반드시 이 함수를 공유해야 합니다. 정규화가 갈리면 같은
    사업이 다른 키가 되어 이력이 붙지 않습니다.
    """
    if text is None:
        return ""
    value = _BRACKET_RE.sub(" ", str(text))
    value = _YEAR_RE.sub(" ", value)
    value = _NOISE_RE.sub(" ", value)
    value = _NONWORD_RE.sub(" ", value)
    return " ".join(value.split())


def repeat_key(institution: Any, title: Any) -> str:
    """기관명 + 정규화 공고명. 제목이 너무 짧으면 빈 키를 돌려줍니다."""
    normalized = normalize_title(title)
    if len(normalized) < MIN_TITLE_LENGTH:
        return ""
    return f"{str(institution).strip()}|{normalized}"


def _repeat_key_codes(out: pd.DataFrame) -> Any:
    """기관+정규화 공고명 키를 정수 코드로 바꿉니다. 빈 키는 -1 입니다."""
    import numpy as np

    n = len(out)
    codes = np.empty(n, dtype=np.int64)
    key_to_code: dict[str, int] = {}
    next_code = 0
    for index, (institution, title) in enumerate(
        zip(out[INSTITUTION_COLUMN], out[TITLE_COLUMN], strict=False)
    ):
        key = repeat_key(institution, title)
        if not key:
            codes[index] = -1
            continue
        code = key_to_code.get(key)
        if code is None:
            code = next_code
            next_code += 1
            key_to_code[key] = code
        codes[index] = code
    return codes


def _scope_first_non_na(values: Any, run_ids: Any, starts: Any, invalid: Any):
    """(키, 개찰시각) 묶음 첫 비결측 값을 묶음 전체에 뿌립니다.

    pandas `groupby(...).transform("first")` 와 같은 정의이며, 결측 시각 행은
    old 그룹핑처럼 빠집니다.
    """
    import numpy as np

    n = len(values)
    values[invalid] = np.nan
    finite = ~np.isnan(values)
    positions = np.where(finite, np.arange(n), n)
    first_index = np.minimum.reduceat(positions, starts)
    clipped = np.minimum(first_index, n - 1)
    first_values = np.where(first_index < n, values[clipped], np.nan)
    values[:] = first_values[run_ids]
    values[invalid] = np.nan


def attach_repeat_history(df: pd.DataFrame) -> pd.DataFrame:
    """학습 프레임에 재발주 이력을 붙입니다.

    각 행은 **자기 자신과 미래를 제외한** 같은 키의 과거 낙찰 결과를 받습니다.
    개찰일 순으로 정렬한 뒤 `shift(1).expanding()` 을 쓰므로 누수가 없습니다.

    Returns:
        REPEAT_FEATURES 가 추가된 새 프레임. 입력 행 순서는 유지됩니다.
    """
    import numpy as np
    import pandas as pd

    out = df.copy()
    required = {TITLE_COLUMN, INSTITUTION_COLUMN, RATE_COLUMN}
    if not required.issubset(out.columns):
        return _fill_defaults(out)
    if TIME_COLUMN not in out.columns:
        # 이전 구현은 시각 열이 없으면 .dt 접근에서 같은 AttributeError 로 멈춥니다.
        raise AttributeError("Can only use .dt accessor with datetimelike values")
    if out.index.has_duplicates:
        # 중복 인덱스는 이전 구현도 reindex 단계에서 같은 ValueError 로 거부했습니다.
        raise ValueError("cannot reindex on an axis with duplicate labels")

    n = len(out)
    codes = _repeat_key_codes(out)
    # 키가 비면(제목이 너무 짧으면) 이력을 무효로 둡니다.
    key_valid = codes >= 0
    rate = pd.to_numeric(out[RATE_COLUMN], errors="coerce")
    rate = rate.where(rate.between(VALID_RATE_MIN, VALID_RATE_MAX))
    time_index = pd.to_datetime(out[TIME_COLUMN], errors="coerce")

    # 안정 정렬이라 개찰일이 같은 행끼리는 원래 순서를 지킵니다.
    sort_order = _time_sort_order(time_index)
    codes_time = codes[sort_order]
    group_order = np.argsort(codes_time, kind="stable")
    del codes_time
    orig_positions = sort_order[group_order]
    del sort_order, group_order

    rate_g = rate.to_numpy()[orig_positions]
    t_g = time_index.to_numpy()[orig_positions]
    codes_g = codes[orig_positions]
    del rate, time_index, codes
    if n == 0:
        # 빈 입력에서 이전 구현은 시각 차감에서 UFuncTypeError 로 멈추므로 같은 예외를 유지합니다.
        empty_t = pd.Series(t_g)
        prev_time_empty = empty_t.groupby(codes_g).transform(lambda values: values.shift(1))
        _ = empty_t - prev_time_empty

    count_g = np.full(n, np.nan, dtype=float)
    mean_g = np.full(n, np.nan, dtype=float)
    std_g = np.full(n, np.nan, dtype=float)
    prev_g = np.full(n, np.nan, dtype=float)
    days_g = np.full(n, np.nan, dtype=float)
    if n:
        group_start = np.empty(n, dtype=bool)
        group_start[0] = True
        group_start[1:] = codes_g[1:] != codes_g[:-1]
        starts = np.flatnonzero(group_start)
        ends = np.r_[starts[1:], n]
        for start, end in zip(starts, ends, strict=False):
            if codes_g[start] < 0 or end - start <= 1:
                continue
            shifted = pd.Series(rate_g[start:end]).shift(1)
            count_g[start:end] = shifted.expanding().count().to_numpy()
            mean_g[start:end] = shifted.expanding().mean().to_numpy()
            std_g[start:end] = shifted.expanding().std().to_numpy()
            prev_g[start:end] = shifted.to_numpy()
            t_series = pd.Series(t_g[start:end])
            prev_time = t_series.shift(1)
            days_g[start:end] = ((t_series - prev_time).dt.total_seconds() / 86400.0).to_numpy()
            del shifted, t_series, prev_time
        del group_start, starts, ends

        # 같은 시각에 열린 같은 사업의 다른 공고는 서로를 보면 안 됩니다. `shift(1)` 은
        # 자기 자신만 뺄 뿐이라 정렬 순서상 앞선 동시각 행이 이력으로 들어갑니다.
        # 운영에서는 알 수 없는 값이므로 누수이며, 추론 경로(`lookup_repeat_history`)
        # 는 `t < reference_ts` 로 이미 제외하고 있어 정의가 갈려 있었습니다.
        #
        # 규모는 작지 않습니다. 용역 917,060행 중 같은 키·같은 개찰시각이 2건 이상인
        # 행이 5.6%(51,175행)이고, 그중 실제로 동시각을 이력으로 쓴 행이 3.7%입니다.
        # 2026-08-05 대조에서 이 특징들의 일치율이 94~96% 로 나온 원인입니다.
        #
        # (키, 개찰시각) 그룹의 **첫 행 값**을 그룹 전체에 뿌려 시각 경계를 만듭니다.
        # 첫 행의 shift 값은 그 시각 이전까지만 반영합니다.
        t_na = pd.isna(t_g)
        same_time = np.zeros(n, dtype=bool)
        same_time[1:] = (
            (codes_g[1:] == codes_g[:-1]) & (~t_na[1:]) & (~t_na[:-1]) & (t_g[1:] == t_g[:-1])
        )
        run_ids = np.cumsum(~same_time) - 1
        starts = np.flatnonzero(~same_time)
        invalid = (codes_g < 0) | t_na
        _scope_first_non_na(count_g, run_ids, starts, invalid)
        _scope_first_non_na(mean_g, run_ids, starts, invalid)
        _scope_first_non_na(std_g, run_ids, starts, invalid)
        _scope_first_non_na(prev_g, run_ids, starts, invalid)
        _scope_first_non_na(days_g, run_ids, starts, invalid)
        del t_na, same_time, run_ids, starts, invalid
    del rate_g, t_g, codes_g

    # 정렬 전 순서로 되돌립니다.
    def _original(values_g: Any) -> Any:
        values = np.empty(n, dtype=float)
        values[orig_positions] = values_g
        return values

    count = pd.Series(_original(count_g), index=out.index).fillna(0.0)
    usable = pd.Series(key_valid, index=out.index) & (count > 0)
    out["is_repeat"] = usable.astype(float)
    out["repeat_cnt"] = count.where(usable, 0.0).astype(float)
    out["repeat_hist_rate"] = (pd.Series(_original(mean_g), index=out.index) / 100.0).where(
        usable, DEFAULT_REPEAT_RATE
    )
    out["repeat_prev_rate"] = (pd.Series(_original(prev_g), index=out.index) / 100.0).where(
        usable, DEFAULT_REPEAT_RATE
    )
    out["repeat_hist_std"] = (
        (pd.Series(_original(std_g), index=out.index) / 100.0).where(usable).fillna(0.0)
    )
    out["repeat_days_since"] = (
        pd.Series(_original(days_g), index=out.index)
        .where(usable, NO_HISTORY_DAYS)
        .fillna(NO_HISTORY_DAYS)
    )
    return out


def _fill_defaults(out: pd.DataFrame) -> pd.DataFrame:
    out["is_repeat"] = 0.0
    out["repeat_cnt"] = 0.0
    out["repeat_hist_rate"] = DEFAULT_REPEAT_RATE
    out["repeat_prev_rate"] = DEFAULT_REPEAT_RATE
    out["repeat_hist_std"] = 0.0
    out["repeat_days_since"] = NO_HISTORY_DAYS
    return out


def lookup_repeat_history(
    features_dict: dict[str, Any],
    session: Any,
    *,
    max_rows: int = 5000,
) -> dict[str, float] | None:
    """추론 경로에서 재발주 이력을 조회합니다.

    정규화 제목은 DB 컬럼이 아니라 인덱스를 못 씁니다. 기관으로 먼저 좁힌 뒤
    파이썬에서 매칭합니다. 기관 한 곳의 이력은 통상 수백~수천 건입니다.

    반환값이 None 이면 이력이 없다는 뜻이며, 호출부가 기본값을 씁니다.
    """
    if session is None:
        return None

    institution = features_dict.get("dminstt_nm") or features_dict.get("ntceInsttNm")
    title = features_dict.get("bid_ntce_nm") or features_dict.get("bidNtceNm")
    key = repeat_key(institution, title)
    if not key:
        return None

    # 학습은 카테고리별 parquet 을 보므로 같은 업무구분의 이력만 씁니다. 이 조건이
    # 없던 동안 추론은 같은 기관의 물품·공사 낙찰까지 용역 이력에 섞어 넣었습니다
    # (2026-08-05 대조에서 일치율 94~96%). 정의가 갈리면 train/serve skew 입니다.
    category = str(
        features_dict.get("category") or features_dict.get("category_code") or ""
    ).strip()

    try:
        import pandas as pd
        from sqlalchemy import select

        from src.app.models.bids import BidResult

        conditions = [
            BidResult.dminstt_nm == institution,
            BidResult.sucsf_bid_rate.is_not(None),
            BidResult.sucsf_bid_rate > VALID_RATE_MIN,
            BidResult.sucsf_bid_rate < VALID_RATE_MAX,
        ]
        if category:
            conditions.append(BidResult.category == category)
        stmt = (
            select(BidResult.bid_ntce_nm, BidResult.sucsf_bid_rate, BidResult.rl_openg_dt)
            .where(*conditions)
            .order_by(BidResult.rl_openg_dt.desc())
            .limit(max_rows)
        )
        rows = session.execute(stmt).all()
    except Exception:
        # 조회 실패는 이력 없음으로 처리합니다. 예측 자체를 막지 않습니다.
        return None

    matched = [
        (float(rate), opened) for name, rate, opened in rows if repeat_key(institution, name) == key
    ]
    if not matched:
        return None

    reference = features_dict.get(TIME_COLUMN) or features_dict.get("bid_ntce_dt")
    reference_ts = pd.to_datetime(reference, errors="coerce")
    if pd.notna(reference_ts):
        matched = [(r, t) for r, t in matched if t is not None and t < reference_ts]
    if not matched:
        return None

    matched.sort(key=lambda item: item[1])
    rates = pd.Series([r for r, _ in matched], dtype="float64")
    last_rate, last_time = matched[-1]

    days_since = NO_HISTORY_DAYS
    if pd.notna(reference_ts) and last_time is not None:
        days_since = float((reference_ts - last_time).total_seconds() / 86400.0)

    return {
        "is_repeat": 1.0,
        "repeat_cnt": float(len(rates)),
        "repeat_hist_rate": float(rates.mean()) / 100.0,
        "repeat_prev_rate": float(last_rate) / 100.0,
        "repeat_hist_std": float(rates.std()) / 100.0 if len(rates) > 1 else 0.0,
        "repeat_days_since": days_since,
    }
