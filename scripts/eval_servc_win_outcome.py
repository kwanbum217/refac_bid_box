"""용역 4개 업종 낙찰 결과 오프라인 실험 1(모의 투찰)과 4(진단).

예측 캐시는 `.cache/exp/positive_excess/preds/step1_max0` 의 `na`(현행+하한)와
`sa_all`(새 방식)을 쓴다. 시장 자료(예비가격, 개찰결과)는 읽기 전용 질의
진입점 `scripts/db_readonly_query.py` 를 통해 조회해 `.cache/exp/win_outcome`
에 저장한다.

사용:
    uv run python scripts/eval_servc_win_outcome.py --experiment both
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FRAME_PATH = ROOT / ".cache" / "exp" / "positive_excess" / "frame_step1_v1.parquet"
PRED_DIR = ROOT / ".cache" / "exp" / "positive_excess" / "preds" / "step1_max0"
DATASET_PATH = ROOT / ".cache" / "exp" / "dataset_Servc.parquet"
CACHE_DIR = ROOT / ".cache" / "exp" / "win_outcome"
MARKET_PATH = CACHE_DIR / "market_A_D.parquet"
MEDIAN_PATH = CACHE_DIR / "sajeong_medians.json"

SEEDS = (42, 7, 2024)
WINDOWS = ("A", "B", "C", "D")
WINDOW_STARTS = {
    "A": pd.Timestamp("2025-11-01"),
    "B": pd.Timestamp("2026-01-01"),
    "C": pd.Timestamp("2026-05-26"),
    "D": pd.Timestamp("2026-11-16"),
}
AWARD_METHODS = ("적격심사", "제한적최저가", "소액수의견적")
INDUSTRIES = ("dispatch", "security", "sanitation", "job_placement")
INDUSTRY_LABELS = {
    "dispatch": "파견",
    "security": "경비",
    "sanitation": "위생관리",
    "job_placement": "유료직업소개",
}
PRICE_BANDS = [
    ("1천만 미만", 0.0, 10_000_000.0),
    ("1천만~5천만", 10_000_000.0, 50_000_000.0),
    ("5천만~1억", 50_000_000.0, 100_000_000.0),
    ("1억~2.3억", 100_000_000.0, 230_000_000.0),
    ("2.3억~10억", 230_000_000.0, 1_000_000_000.0),
    ("10억 이상", 1_000_000_000.0, np.inf),
]
MIN_GROUP_ROWS = 30


def simulate_bid_outcomes(
    base_amount: Any,
    presumed_price: Any,
    winning_amount: Any,
    floor_rate: Any,
    predicted_rate: Any,
    sajeong_rate: Any = None,
) -> dict[str, np.ndarray]:
    """모의 투찰금액과 낙찰/실패 여부를 계산한다.

    sajeong_rate 가 None 이면 기초금액 x 예측률, 값이 있으면 사정률(%)을
    추가로 곱한다. 세 인자는 같은 길이의 배열로 브로드캐스트한다.
    """
    base = np.atleast_1d(np.asarray(base_amount, dtype=float))
    price = np.atleast_1d(np.asarray(presumed_price, dtype=float))
    winning = np.atleast_1d(np.asarray(winning_amount, dtype=float))
    floor = np.atleast_1d(np.asarray(floor_rate, dtype=float))
    predicted = np.atleast_1d(np.asarray(predicted_rate, dtype=float))
    bid = base * predicted / 100.0
    if sajeong_rate is not None:
        bid = bid * np.asarray(sajeong_rate, dtype=float) / 100.0
    floor_amount = price * floor / 100.0
    fail_floor = bid < floor_amount
    fail_high = (~fail_floor) & (bid >= winning)
    win = (~fail_floor) & (~fail_high)
    return {
        "bid_amount": bid,
        "floor_amount": floor_amount,
        "win": win,
        "fail_floor": fail_floor,
        "fail_high": fail_high,
    }


def paired_binary_test(base_win: Any, candidate_win: Any) -> dict[str, Any]:
    """같은 공고의 두 이분 결과를 McNemar 정확검정으로 비교한다."""
    from scipy.stats import binomtest

    base = np.asarray(base_win, dtype=bool)
    candidate = np.asarray(candidate_win, dtype=bool)
    if base.shape != candidate.shape:
        raise ValueError("두 낙찰 배열의 길이가 다릅니다")
    n_01 = int((~base & candidate).sum())
    n_10 = int((base & ~candidate).sum())
    diff = float(candidate.mean() - base.mean()) if len(base) else 0.0
    discordant = n_01 + n_10
    p_value = 1.0 if discordant == 0 else float(binomtest(min(n_01, n_10), discordant, 0.5).pvalue)
    return {"diff": diff, "p_value": p_value, "n_01": n_01, "n_10": n_10}


def judge_win_verdict(diff: float, p_value: float, pre_diff: float, post_diff: float) -> str:
    """실험 1의 사전 판정 기준을 적용한다."""
    if diff >= 0.01 and p_value < 0.05 and pre_diff > 0 and post_diff > 0:
        return "우세"
    if diff <= -0.01 and p_value < 0.05 and pre_diff < 0 and post_diff < 0:
        return "열세"
    return "차이 없음 또는 판정 불가"


def diagnostic_summary(actual: Any, predicted: Any) -> dict[str, Any]:
    """한 구간의 평균오차, 치우침, 1%p 초과 오류 비율을 계산한다."""
    y = np.asarray(actual, dtype=float)
    p = np.asarray(predicted, dtype=float)
    valid = np.isfinite(y) & np.isfinite(p)
    y = y[valid]
    p = p[valid]
    n = len(y)
    if n == 0:
        return {
            "n": 0,
            "sufficient": False,
            "mae": None,
            "bias": None,
            "error_gt_1pct": None,
        }
    error = p - y
    return {
        "n": n,
        "sufficient": n >= MIN_GROUP_ROWS,
        "mae": float(np.mean(np.abs(error))),
        "bias": float(np.mean(error)),
        "error_gt_1pct": float(np.mean(np.abs(error) > 1.0)),
    }


def grouped_diagnostics(
    frame: pd.DataFrame,
    group_col: str,
    actual_col: str,
    predicted_col: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name, part in frame.groupby(group_col, dropna=False, observed=True):
        stats = diagnostic_summary(part[actual_col], part[predicted_col])
        rows.append({"group": str(name), **stats})
    return rows


def _query(sql: str) -> pd.DataFrame:
    import subprocess  # nosec B404

    command = [
        sys.executable,
        str(ROOT / "scripts" / "db_readonly_query.py"),
        "--sql",
        sql,
        "--limit",
        "0",
        "--format",
        "json",
    ]
    completed = subprocess.run(  # nosec B603
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip())
    payload = json.loads(completed.stdout)
    return pd.DataFrame(payload)


def _fetch_market() -> pd.DataFrame:
    prearng_sql = """
        SELECT bid_ntce_no,
               MAX(bssamt) AS bssamt,
               MAX(plnprc) AS plnprc,
               MAX(sajeong_rate) AS sajeong_rate,
               MAX(rl_openg_dt) AS prearng_dt
        FROM bid_prearng_prices
        WHERE category = 'Servc'
          AND rl_openg_dt >= '2025-11-01'
          AND rl_openg_dt < '2026-12-23'
        GROUP BY bid_ntce_no
    """
    result_sql = """
        SELECT bid_ntce_no,
               MAX(sucsf_bid_amt) AS sucsf_bid_amt,
               MAX(sucsf_bid_rate) AS sucsf_bid_rate,
               MAX(rl_openg_dt) AS result_dt
        FROM bid_results
        WHERE category = 'Servc'
          AND rl_openg_dt >= '2025-11-01'
          AND rl_openg_dt < '2026-12-23'
        GROUP BY bid_ntce_no
    """
    prearng = _query(prearng_sql)
    results = _query(result_sql)
    merged = prearng.merge(results, on="bid_ntce_no", how="inner")
    for column in ("bssamt", "plnprc", "sajeong_rate", "sucsf_bid_amt", "sucsf_bid_rate"):
        merged[column] = pd.to_numeric(merged[column], errors="coerce")
    for column in ("prearng_dt", "result_dt"):
        merged[column] = pd.to_datetime(merged[column], errors="coerce")
    return merged


def _fetch_sajeong_medians() -> dict[str, float]:
    parts = []
    for label, boundary in WINDOW_STARTS.items():
        boundary_text = boundary.strftime("%Y-%m-%d %H:%M:%S")
        parts.append(
            f"SELECT '{label}' AS label, AVG(sajeong_rate) AS median_rate "  # nosec B608
            + "FROM ("
            + "SELECT sajeong_rate, "
            + "ROW_NUMBER() OVER (ORDER BY sajeong_rate) AS rn, "
            + "COUNT(*) OVER () AS n "
            + "FROM bid_prearng_prices "
            + "WHERE category = 'Servc' "
            + f"AND rl_openg_dt < '{boundary_text}' "
            + "AND sajeong_rate BETWEEN 50 AND 150"
            + ") ranked "
            + "WHERE rn IN (FLOOR((n + 1) / 2), CEIL((n + 1) / 2))"
        )
    sql = " UNION ALL ".join(parts)
    table = _query(sql)
    return {str(row.label): float(row.median_rate) for row in table.itertuples(index=False)}


def load_market(force: bool = False) -> tuple[pd.DataFrame, dict[str, float]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if force or not MARKET_PATH.exists():
        market = _fetch_market()
        market.to_parquet(MARKET_PATH, index=False)
    else:
        market = pd.read_parquet(MARKET_PATH)
    if force or not MEDIAN_PATH.exists():
        medians = _fetch_sajeong_medians()
        MEDIAN_PATH.write_text(json.dumps(medians, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        medians = json.loads(MEDIAN_PATH.read_text(encoding="utf-8"))
    return market, medians


def _load_eval_base() -> pd.DataFrame:
    eval_cols = [
        "window",
        "openg_dt",
        "bid_ntce_no",
        "base_amount",
        "presmpt_prce",
        "raw_lwlt",
        "lwlt_rate",
        "winning_rate",
        "raw_method",
        "family",
        "any4",
        *INDUSTRIES,
        "ntceInsttNm",
    ]
    frame = pd.read_parquet(FRAME_PATH, columns=eval_cols)
    raw_cols = [
        "bid_ntce_no",
        "bid_ntce_nm",
        "dminstt_nm",
        "bid_ntce_dt",
        "mid_clsfc_nm",
        "srvce_div_nm",
        "ntce_kind_nm",
        "bid_methd_nm",
        "cntrct_mthd_nm",
    ]
    raw = pd.read_parquet(DATASET_PATH, columns=raw_cols)
    if len(raw) != len(frame) or not np.array_equal(
        raw["bid_ntce_no"].astype(str).to_numpy(), frame["bid_ntce_no"].astype(str).to_numpy()
    ):
        raise ValueError("특징 프레임과 원자료 행 순서가 어긋납니다")
    for column in raw_cols[1:]:
        frame[column] = raw[column].to_numpy()
    return frame


def _main_mask(frame: pd.DataFrame) -> pd.Series:
    return (
        frame["window"].notna()
        & frame["any4"].astype(bool)
        & frame["family"].isin(AWARD_METHODS)
        & frame["raw_lwlt"].notna()
    )


def load_eval_with_predictions() -> pd.DataFrame:
    frame = _load_eval_base()
    main = _main_mask(frame)
    eval_frame = frame.loc[main].copy()
    positions = {window: frame.index[frame["window"] == window] for window in WINDOWS}
    for window in WINDOWS:
        window_index = positions[window]
        local_main = main.loc[window_index].to_numpy(dtype=bool)
        for seed in SEEDS:
            data = np.load(PRED_DIR / f"w{window}_s{seed}.npz")
            for method in ("na", "sa_all"):
                values = np.asarray(data[method], dtype=float)
                if len(values) != len(window_index):
                    raise ValueError(f"{window}/{seed}/{method} 길이 불일치")
                eval_frame.loc[window_index[local_main], f"{method}_s{seed}"] = values[local_main]
    return eval_frame.reset_index(drop=True)


def experiment_one(
    eval_frame: pd.DataFrame,
    market: pd.DataFrame,
    medians: dict[str, float],
    rounds: int = 1000,
) -> dict[str, Any]:
    data = eval_frame.merge(
        market[["bid_ntce_no", "bssamt", "plnprc", "sucsf_bid_amt", "sajeong_rate"]],
        on="bid_ntce_no",
        how="left",
        suffixes=("", "_market"),
    )
    data["sajeong_median"] = data["window"].map(medians)
    data["usable"] = (
        data["base_amount"].notna()
        & data["plnprc"].notna()
        & data["sucsf_bid_amt"].notna()
        & data["raw_lwlt"].notna()
        & data["sajeong_median"].notna()
    )
    usable = data.loc[data["usable"]].copy()
    excluded = int(len(data) - len(usable))
    pre_mask = usable["openg_dt"] < pd.Timestamp("2026-05-26")

    per_seed: list[dict[str, Any]] = []
    for seed in SEEDS:
        record: dict[str, Any] = {"seed": seed, "n": len(usable), "excluded": excluded}
        for method in ("na", "sa_all"):
            pred = usable[f"{method}_s{seed}"].to_numpy(dtype=float)
            primary = simulate_bid_outcomes(
                usable["base_amount"],
                usable["plnprc"],
                usable["sucsf_bid_amt"],
                usable["raw_lwlt"],
                pred,
            )
            secondary = simulate_bid_outcomes(
                usable["base_amount"],
                usable["plnprc"],
                usable["sucsf_bid_amt"],
                usable["raw_lwlt"],
                pred,
                usable["sajeong_median"],
            )
            record[method] = {
                "primary_win_rate": float(primary["win"].mean()),
                "primary_fail_floor_rate": float(primary["fail_floor"].mean()),
                "primary_fail_high_rate": float(primary["fail_high"].mean()),
                "secondary_win_rate": float(secondary["win"].mean()),
                "primary_win": primary["win"],
                "secondary_win": secondary["win"],
            }
        for label in ("primary", "secondary"):
            base = record["na"][f"{label}_win"]
            cand = record["sa_all"][f"{label}_win"]
            test = paired_binary_test(base, cand)
            pre_diff = float(cand[pre_mask].mean() - base[pre_mask].mean())
            post_diff = float(cand[~pre_mask].mean() - base[~pre_mask].mean())
            record[f"{label}_comparison"] = {
                **test,
                "pre_diff": pre_diff,
                "post_diff": post_diff,
                "verdict": judge_win_verdict(test["diff"], test["p_value"], pre_diff, post_diff),
            }
        record["verdict"] = record["primary_comparison"]["verdict"]
        per_seed.append(record)

    baselines: dict[str, dict[str, float]] = {}
    for label, mult in (("floor_sajeong", True), ("floor_only", False)):
        ratings = {
            "na": usable["raw_lwlt"].to_numpy(dtype=float),
            "sa_all": usable["raw_lwlt"].to_numpy(dtype=float),
        }
        out: dict[str, float] = {}
        for name, rate in ratings.items():
            sim = simulate_bid_outcomes(
                usable["base_amount"],
                usable["plnprc"],
                usable["sucsf_bid_amt"],
                usable["raw_lwlt"],
                rate,
                usable["sajeong_median"] if mult else None,
            )
            out[name] = float(sim["win"].mean())
        baselines[label] = out

    result = {
        "n": len(usable),
        "excluded_missing_market": excluded,
        "sajeong_medians": medians,
        "per_seed": [
            {k: v for k, v in row.items() if k != "na" and k != "sa_all"}
            | {
                "na": {k: v for k, v in row["na"].items() if not k.endswith("_win")},
                "sa_all": {k: v for k, v in row["sa_all"].items() if not k.endswith("_win")},
            }
            for row in per_seed
        ],
        "baselines": baselines,
        "superiority_seed_count": int(sum(1 for row in per_seed if row["verdict"] == "우세")),
        "inferiority_seed_count": int(sum(1 for row in per_seed if row["verdict"] == "열세")),
    }
    return result


def _seed_averaged(frame: pd.DataFrame, method: str) -> np.ndarray:
    columns = [f"{method}_s{seed}" for seed in SEEDS]
    return frame[columns].to_numpy(dtype=float).mean(axis=1)


def _group_table(
    frame: pd.DataFrame,
    group_key: pd.Series,
    *,
    key_name: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    temp = frame.copy()
    temp["_group"] = group_key
    for name, part in temp.groupby("_group", dropna=False, observed=True):
        row: dict[str, Any] = {"group": str(name)}
        sim_part = part.loc[part["market_ok"]]
        for method in ("na", "sa_all"):
            stats = diagnostic_summary(
                part["winning_rate"],
                part[f"{method}_avg"],
            )
            if len(sim_part):
                sim = simulate_bid_outcomes(
                    sim_part["base_amount"],
                    sim_part["plnprc"],
                    sim_part["sucsf_bid_amt"],
                    sim_part["raw_lwlt"],
                    sim_part[f"{method}_avg"],
                )
                sim_rate: float | None = float(sim["win"].mean())
            else:
                sim_rate = None
            row[method] = {
                **stats,
                "sim_win_rate": sim_rate,
                "n_sim": len(sim_part),
            }
        row["n"] = len(part)
        row["sufficient"] = row["n"] >= MIN_GROUP_ROWS
        rows.append(row)
    rows.sort(key=lambda item: (-item["n"], item["group"]))
    return rows


def experiment_four(
    eval_frame: pd.DataFrame,
    market: pd.DataFrame,
    medians: dict[str, float],
    top_n: int = 30,
) -> dict[str, Any]:
    data = eval_frame.merge(
        market[["bid_ntce_no", "bssamt", "plnprc", "sucsf_bid_amt", "sajeong_rate"]],
        on="bid_ntce_no",
        how="left",
    )
    data["sajeong_median"] = data["window"].map(medians)
    data["market_ok"] = (
        data["base_amount"].notna()
        & data["plnprc"].notna()
        & data["sucsf_bid_amt"].notna()
        & data["raw_lwlt"].notna()
    )
    for method in ("na", "sa_all"):
        data[f"{method}_avg"] = _seed_averaged(data, method)

    groups: dict[str, list[dict[str, Any]]] = {
        "industry": [],
        "award_method": [],
        "institution": [],
        "amount_band": [],
        "month": [],
    }
    for industry in INDUSTRIES:
        part = data.loc[data[industry].astype(bool)]
        sim_part = part.loc[part["market_ok"]]
        row: dict[str, Any] = {
            "group": INDUSTRY_LABELS[industry],
            "industry": industry,
        }
        for method in ("na", "sa_all"):
            stats = diagnostic_summary(part["winning_rate"], part[f"{method}_avg"])
            sim_rate: float | None = None
            if len(sim_part):
                sim = simulate_bid_outcomes(
                    sim_part["base_amount"],
                    sim_part["plnprc"],
                    sim_part["sucsf_bid_amt"],
                    sim_part["raw_lwlt"],
                    sim_part[f"{method}_avg"],
                )
                sim_rate = float(sim["win"].mean())
            row[method] = {
                **stats,
                "sim_win_rate": sim_rate,
                "n_sim": len(sim_part),
            }
        row["n"] = len(part)
        row["sufficient"] = row["n"] >= MIN_GROUP_ROWS
        groups["industry"].append(row)
    groups["award_method"] = _group_table(data, data["family"].astype(str), key_name="family")
    groups["institution"] = _group_table(
        data, data["dminstt_nm"].fillna("미상").astype(str), key_name="institution"
    )
    band_values = pd.Series("기타", index=data.index, dtype=object)
    for label, low, high in PRICE_BANDS:
        mask = (data["presmpt_prce"] >= low) & (data["presmpt_prce"] < high)
        band_values[mask] = label
    groups["amount_band"] = _group_table(data, band_values, key_name="amount_band")
    month_values = data["openg_dt"].dt.to_period("M").astype(str)
    groups["month"] = _group_table(data, month_values, key_name="month")

    data["abs_error_sa_all"] = np.abs(data["sa_all_avg"] - data["winning_rate"])
    top = data.sort_values("abs_error_sa_all", ascending=False).head(top_n).copy()
    top_rows: list[dict[str, Any]] = []
    for record in top.itertuples(index=False):
        if record.market_ok:
            sim = simulate_bid_outcomes(
                [record.base_amount],
                [record.plnprc],
                [record.sucsf_bid_amt],
                [record.raw_lwlt],
                [record.sa_all_avg],
            )
            sim_win = bool(sim["win"][0])
            sim_floor = bool(sim["fail_floor"][0])
            sim_high = bool(sim["fail_high"][0])
        else:
            sim_win = sim_floor = sim_high = None
        top_rows.append(
            {
                "bid_ntce_no": str(record.bid_ntce_no),
                "bid_ntce_nm": str(record.bid_ntce_nm),
                "openg_dt": str(record.openg_dt),
                "window": str(record.window),
                "family": str(record.family),
                "raw_method": str(record.raw_method),
                "dminstt_nm": str(record.dminstt_nm),
                "mid_clsfc_nm": str(record.mid_clsfc_nm),
                "srvce_div_nm": str(record.srvce_div_nm),
                "ntce_kind_nm": str(record.ntce_kind_nm),
                "bid_methd_nm": str(record.bid_methd_nm),
                "presmpt_prce": float(record.presmpt_prce)
                if pd.notna(record.presmpt_prce)
                else None,
                "raw_lwlt": float(record.raw_lwlt),
                "winning_rate": float(record.winning_rate),
                "na_avg": float(record.na_avg),
                "sa_all_avg": float(record.sa_all_avg),
                "abs_error_sa_all": float(record.abs_error_sa_all),
                "error_sign_sa_all": "과대" if record.sa_all_avg > record.winning_rate else "과소",
                "excess_sign": "양수" if record.winning_rate > record.raw_lwlt else "0 이하",
                "market_ok": bool(record.market_ok),
                "sim_win": sim_win,
                "sim_fail_floor": sim_floor,
                "sim_fail_high": sim_high,
            }
        )
    commonality = {
        "family_counts": top["family"].value_counts().to_dict(),
        "raw_method_counts": top["raw_method"].value_counts().to_dict(),
        "overestimate_count": int((top["sa_all_avg"] > top["winning_rate"]).sum()),
        "underestimate_count": int((top["sa_all_avg"] <= top["winning_rate"]).sum()),
        "nonpositive_excess_count": int((top["winning_rate"] <= top["raw_lwlt"]).sum()),
        "industry_counts": {
            INDUSTRY_LABELS[name]: int(top[name].astype(bool).sum()) for name in INDUSTRIES
        },
        "institution_top": top["dminstt_nm"].fillna("미상").value_counts().head(10).to_dict(),
    }
    return {
        "n": len(data),
        "n_sim": int(data["market_ok"].sum()),
        "groups": groups,
        "top_notices": top_rows,
        "top_commonality": commonality,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="용역 낙찰 결과 실험 1·4")
    parser.add_argument("--experiment", choices=("1", "4", "both"), default="both")
    parser.add_argument("--force-fetch", action="store_true")
    parser.add_argument("--rounds", type=int, default=1000)
    args = parser.parse_args(argv)

    market, medians = load_market(force=args.force_fetch)
    eval_frame = load_eval_with_predictions()
    output: dict[str, Any] = {}
    if args.experiment in ("1", "both"):
        output["experiment_1"] = experiment_one(eval_frame, market, medians, args.rounds)
        path = CACHE_DIR / "exp1_results.json"
        path.write_text(json.dumps(output["experiment_1"], ensure_ascii=False, indent=2))
        print(json.dumps(output["experiment_1"], ensure_ascii=False, indent=2))
    if args.experiment in ("4", "both"):
        output["experiment_4"] = experiment_four(eval_frame, market, medians)
        path = CACHE_DIR / "exp4_results.json"
        path.write_text(json.dumps(output["experiment_4"], ensure_ascii=False, indent=2))
        summary = {
            "n": output["experiment_4"]["n"],
            "top_commonality": output["experiment_4"]["top_commonality"],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
