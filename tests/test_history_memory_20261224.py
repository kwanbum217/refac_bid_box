"""기관 이력·재발주 이력 첨부의 정확성과 메모리 회귀 시험.

이전 pandas 구현을 시험 안에 복사해 두고, 값·NaN 위치·자료형·열 순서·인덱스가
정확히 같은지 비교합니다. 메모리 비교는 tracemalloc 최고값으로 합니다.
"""

from __future__ import annotations

import tracemalloc

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from src.ml.institution_history import (
    EWM_HALFLIFE,
    HISTORY_MIN_SAMPLES,
    INSTITUTION_COLUMN,
    RATE_COLUMN,
    TIME_COLUMN,
    VALID_RATE_MAX,
    VALID_RATE_MIN,
    _default_institution_rate,
    _frame_category,
    attach_institution_history,
)
from src.ml.repeat_history import (
    DEFAULT_REPEAT_RATE,
    NO_HISTORY_DAYS,
    attach_repeat_history,
    repeat_key,
)

_REPEAT_TITLE_COLUMN = "bid_ntce_nm"


def _legacy_attach_institution_history(
    df: pd.DataFrame,
    *,
    min_samples: int = HISTORY_MIN_SAMPLES,
) -> pd.DataFrame:
    out = df.copy()
    if INSTITUTION_COLUMN not in out.columns or RATE_COLUMN not in out.columns:
        out["inst_hist_rate"] = _default_institution_rate(_frame_category(out))
        out["inst_sample_cnt"] = 0
        out["inst_ewm_rate"] = out["inst_hist_rate"]
        return out

    rate = pd.to_numeric(out[RATE_COLUMN], errors="coerce")
    rate = rate.where(rate.between(VALID_RATE_MIN, VALID_RATE_MAX))

    if TIME_COLUMN in out.columns:
        time_index = pd.to_datetime(out[TIME_COLUMN], errors="coerce")
    else:
        time_index = pd.Series(range(len(out)), index=out.index)

    work = pd.DataFrame(
        {"key": out[INSTITUTION_COLUMN].astype("string"), "rate": rate, "t": time_index}
    )
    ordered = work.sort_values("t", kind="mergesort", na_position="first")
    grouped = ordered.groupby("key", sort=False)["rate"]
    hist = grouped.transform(lambda s: s.shift(1).expanding().mean())
    count = grouped.transform(lambda s: s.shift(1).expanding().count())
    ewm = grouped.transform(lambda s: s.shift(1).ewm(halflife=EWM_HALFLIFE, ignore_na=True).mean())
    ewm = ewm.groupby([ordered["key"], ordered["t"]], observed=True).transform(
        lambda values: values.iloc[0]
    )
    hist = hist.reindex(out.index)
    count = count.reindex(out.index).fillna(0)
    ewm = ewm.reindex(out.index)
    fallback = _default_institution_rate(_frame_category(out))
    usable = hist.notna() & (count >= min_samples)
    out["inst_hist_rate"] = (hist / 100.0).where(usable, fallback)
    out["inst_sample_cnt"] = count.astype(int)
    out["inst_ewm_rate"] = (ewm / 100.0).where(usable & ewm.notna(), fallback)
    return out


def _legacy_attach_repeat_history(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    required = {_REPEAT_TITLE_COLUMN, INSTITUTION_COLUMN, RATE_COLUMN}
    if not required.issubset(out.columns):
        out["is_repeat"] = 0.0
        out["repeat_cnt"] = 0.0
        out["repeat_hist_rate"] = DEFAULT_REPEAT_RATE
        out["repeat_prev_rate"] = DEFAULT_REPEAT_RATE
        out["repeat_hist_std"] = 0.0
        out["repeat_days_since"] = NO_HISTORY_DAYS
        return out

    keys = [
        repeat_key(inst, title)
        for inst, title in zip(out[INSTITUTION_COLUMN], out[_REPEAT_TITLE_COLUMN], strict=False)
    ]
    key_series = pd.Series(keys, index=out.index, dtype="string")
    rate = pd.to_numeric(out[RATE_COLUMN], errors="coerce")
    rate = rate.where(rate.between(VALID_RATE_MIN, VALID_RATE_MAX))
    if TIME_COLUMN in out.columns:
        time_index = pd.to_datetime(out[TIME_COLUMN], errors="coerce")
    else:
        time_index = pd.Series(range(len(out)), index=out.index)
    work = pd.DataFrame({"key": key_series, "rate": rate, "t": time_index})
    ordered = work.sort_values("t", kind="mergesort", na_position="first")
    grouped = ordered.groupby("key", sort=False)
    prior_rate = grouped["rate"]
    count = prior_rate.transform(lambda s: s.shift(1).expanding().count())
    mean = prior_rate.transform(lambda s: s.shift(1).expanding().mean())
    std = prior_rate.transform(lambda s: s.shift(1).expanding().std())
    prev = prior_rate.transform(lambda s: s.shift(1))
    prev_time = grouped["t"].transform(lambda s: s.shift(1))
    days_since = (ordered["t"] - prev_time).dt.total_seconds() / 86400.0
    scope = [ordered["key"], ordered["t"]]
    count = count.groupby(scope, observed=True).transform("first")
    mean = mean.groupby(scope, observed=True).transform("first")
    std = std.groupby(scope, observed=True).transform("first")
    prev = prev.groupby(scope, observed=True).transform("first")
    days_since = days_since.groupby(scope, observed=True).transform("first")
    count = count.reindex(out.index).fillna(0.0)
    mean = mean.reindex(out.index)
    std = std.reindex(out.index)
    prev = prev.reindex(out.index)
    days_since = days_since.reindex(out.index)
    usable = (key_series.fillna("") != "") & (count > 0)
    out["is_repeat"] = usable.astype(float)
    out["repeat_cnt"] = count.where(usable, 0.0).astype(float)
    out["repeat_hist_rate"] = (mean / 100.0).where(usable, DEFAULT_REPEAT_RATE)
    out["repeat_prev_rate"] = (prev / 100.0).where(usable, DEFAULT_REPEAT_RATE)
    out["repeat_hist_std"] = (std / 100.0).where(usable).fillna(0.0)
    out["repeat_days_since"] = days_since.where(usable, NO_HISTORY_DAYS).fillna(NO_HISTORY_DAYS)
    return out


def _edge_frame() -> pd.DataFrame:
    rows = [
        # 같은 기관 다른 사업, 정상 이력
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 88.0,
            "openg_dt": "2024-01-01",
            "category": "Servc",
            "marker": 0,
        },
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 92.0,
            "openg_dt": "2024-02-01",
            "category": "Servc",
            "marker": 1,
        },
        # 같은 개찰 시각 묶음
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 86.0,
            "openg_dt": "2024-02-01",
            "category": "Servc",
            "marker": 2,
        },
        # 한 건짜리 기관
        {
            "dminstt_nm": "B기관",
            "bid_ntce_nm": "경비용역 B",
            "winning_rate": 81.0,
            "openg_dt": "2024-03-01",
            "category": "Servc",
            "marker": 3,
        },
        # 빈 키(제목 너무 짧음), 빈 기관
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "2024",
            "winning_rate": 90.0,
            "openg_dt": "2024-01-15",
            "category": "Servc",
            "marker": 4,
        },
        {
            "dminstt_nm": "",
            "bid_ntce_nm": "청소용역 공백",
            "winning_rate": 90.0,
            "openg_dt": "2024-01-16",
            "category": "Servc",
            "marker": 5,
        },
        {
            "dminstt_nm": "",
            "bid_ntce_nm": "청소용역 공백",
            "winning_rate": 91.0,
            "openg_dt": "2024-02-16",
            "category": "Servc",
            "marker": 6,
        },
        # 결측 날짜
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 89.0,
            "openg_dt": None,
            "category": "Servc",
            "marker": 7,
        },
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 87.0,
            "openg_dt": "not-a-date",
            "category": "Servc",
            "marker": 8,
        },
        # 범위 밖 낙찰률
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 0.0,
            "openg_dt": "2024-03-01",
            "category": "Servc",
            "marker": 9,
        },
        {
            "dminstt_nm": "A기관",
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 500.0,
            "openg_dt": "2024-04-01",
            "category": "Servc",
            "marker": 10,
        },
        # 결측 기관명
        {
            "dminstt_nm": None,
            "bid_ntce_nm": "청소용역 A",
            "winning_rate": 90.0,
            "openg_dt": "2024-05-01",
            "category": "Servc",
            "marker": 11,
        },
    ]
    return pd.DataFrame(rows)


@pytest.mark.parametrize("min_samples", [1, 2, 5])
def test_attach_institution_history_matches_legacy_exactly(min_samples: int) -> None:
    frame = _edge_frame()
    expected = _legacy_attach_institution_history(frame, min_samples=min_samples)
    got = attach_institution_history(frame, min_samples=min_samples)
    assert_frame_equal(got, expected, check_exact=True, check_dtype=True)


def test_attach_institution_history_non_contiguous_index_matches_legacy() -> None:
    frame = _edge_frame()
    frame.index = [100, 7, 55, 3, *range(1000, 1008)]
    expected = _legacy_attach_institution_history(frame)
    got = attach_institution_history(frame)
    assert_frame_equal(got, expected, check_exact=True, check_dtype=True)


def test_attach_institution_history_duplicate_index_matches_legacy_error() -> None:
    frame = _edge_frame()
    frame.index = [1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    with pytest.raises(ValueError) as legacy_error:
        _legacy_attach_institution_history(frame)
    with pytest.raises(ValueError) as new_error:
        attach_institution_history(frame)
    assert str(new_error.value) == str(legacy_error.value)


def test_attach_repeat_history_matches_legacy_exactly() -> None:
    frame = _edge_frame()
    expected = _legacy_attach_repeat_history(frame)
    got = attach_repeat_history(frame)
    assert_frame_equal(got, expected, check_exact=True, check_dtype=True)


def test_attach_repeat_history_non_contiguous_index_matches_legacy() -> None:
    frame = _edge_frame()
    frame.index = [100, 7, 55, 3, *range(1000, 1008)]
    expected = _legacy_attach_repeat_history(frame)
    got = attach_repeat_history(frame)
    assert_frame_equal(got, expected, check_exact=True, check_dtype=True)


def test_attach_repeat_history_duplicate_index_matches_legacy_error() -> None:
    frame = _edge_frame()
    frame.index = [1, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    with pytest.raises(ValueError) as legacy_error:
        _legacy_attach_repeat_history(frame)
    with pytest.raises(ValueError) as new_error:
        attach_repeat_history(frame)
    assert str(new_error.value) == str(legacy_error.value)


def test_attach_history_missing_column_paths_match_legacy() -> None:
    institution_missing = pd.DataFrame({"category": ["Servc", "Servc"], "marker": [1, 2]})
    assert_frame_equal(
        attach_institution_history(institution_missing),
        _legacy_attach_institution_history(institution_missing),
        check_exact=True,
        check_dtype=True,
    )
    repeat_missing = pd.DataFrame({"winning_rate": [88.0, 90.0]})
    assert_frame_equal(
        attach_repeat_history(repeat_missing),
        _legacy_attach_repeat_history(repeat_missing),
        check_exact=True,
        check_dtype=True,
    )


def _make_memory_frame(rows: int) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    index = np.arange(rows)
    institutions = np.array([f"기관{i % 400:04d}" for i in index], dtype=object)
    titles = np.array(
        [
            f"{2020 + i % 5}학년도 용역사업 {i % 400:04d}호" if i % 2 else f"단발성 사업 {i:07d}"
            for i in index
        ],
        dtype=object,
    )
    rates = rng.uniform(75, 105, rows).astype(float)
    rates[rng.random(rows) < 0.03] = np.nan
    dates = pd.Series(pd.to_datetime("2022-01-01") + pd.to_timedelta(index % 700, unit="D"))
    dates[rng.random(rows) < 0.01] = pd.NaT
    institutions[rng.random(rows) < 0.005] = None
    return pd.DataFrame(
        {
            "dminstt_nm": institutions,
            "bid_ntce_nm": titles,
            "winning_rate": rates,
            "openg_dt": dates,
            "category": "Servc",
        }
    )


def _measure_tracemalloc_peak_mb(function, frame: pd.DataFrame) -> float:
    import gc

    gc.collect()
    tracemalloc.start()
    baseline = tracemalloc.get_traced_memory()[0]
    result = function(frame)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    del result
    gc.collect()
    return (peak - baseline) / (1024 * 1024)


def test_attach_institution_history_tracemalloc_peak_is_lower() -> None:
    frame = _make_memory_frame(100_000)
    old_peak = _measure_tracemalloc_peak_mb(_legacy_attach_institution_history, frame)
    new_peak = _measure_tracemalloc_peak_mb(attach_institution_history, frame)
    assert old_peak > 0
    assert new_peak <= old_peak * 0.7


def test_attach_repeat_history_tracemalloc_peak_is_lower() -> None:
    frame = _make_memory_frame(100_000)
    old_peak = _measure_tracemalloc_peak_mb(_legacy_attach_repeat_history, frame)
    new_peak = _measure_tracemalloc_peak_mb(attach_repeat_history, frame)
    assert old_peak > 0
    assert new_peak <= old_peak * 0.7


def test_attach_history_empty_frame_and_missing_time_match_legacy() -> None:
    empty = pd.DataFrame(
        {
            "dminstt_nm": pd.Series([], dtype=object),
            "bid_ntce_nm": pd.Series([], dtype=object),
            "winning_rate": pd.Series([], dtype=object),
            "openg_dt": pd.Series([], dtype="datetime64[ns]"),
        }
    )
    assert_frame_equal(
        attach_institution_history(empty),
        _legacy_attach_institution_history(empty),
        check_exact=True,
        check_dtype=True,
    )
    with pytest.raises(Exception) as legacy_error:
        _legacy_attach_repeat_history(empty)
    with pytest.raises(Exception) as new_error:
        attach_repeat_history(empty)
    assert type(new_error.value).__name__ == type(legacy_error.value).__name__
    assert str(new_error.value) == str(legacy_error.value)

    no_time = pd.DataFrame(
        {
            "dminstt_nm": ["A", "A"],
            "bid_ntce_nm": ["청소용역 A", "청소용역 A"],
            "winning_rate": [88.0, 90.0],
        }
    )
    with pytest.raises(AttributeError) as legacy_attr:
        _legacy_attach_repeat_history(no_time)
    with pytest.raises(AttributeError) as new_attr:
        attach_repeat_history(no_time)
    assert str(new_attr.value) == str(legacy_attr.value)
