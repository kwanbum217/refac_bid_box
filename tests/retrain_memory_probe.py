"""용역 재학습 최고 메모리 비교용 합성 표본 측정기.

같은 합성 표본으로 ``ModelTrainer.train_and_register`` 와
``build_training_dataset`` 을 별도 프로세스에서 실행하고, 입력 프레임이 잡힌
뒤의 최고 상주 메모리 증가분을 JSON 으로 돌려줍니다. 측정 결과는
docs/analysis/retrain_memory_peak_20261224.md 에 기록합니다.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from src.ml.trainer import ModelTrainer

FAST_HYPERPARAMS = {
    "lightgbm": {"n_estimators": 8},
    "catboost": {"iterations": 8, "allow_writing_files": False},
    "lightgbm_quantile": {"n_estimators": 8},
}


def current_rss_mb() -> float:
    statm = Path("/proc/self/statm")
    if statm.exists():
        pages = int(statm.read_text().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 1e6
    output = subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())], text=True)  # noqa: S603, S607
    return float(output.strip()) / 1024.0


class RssSampler:
    def __init__(self, interval: float = 0.03) -> None:
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.baseline_mb = 0.0
        self.peak_mb = 0.0

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                value = current_rss_mb()
                if value > self.peak_mb:
                    self.peak_mb = value
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            time.sleep(self._interval)

    def start(self) -> None:
        self.baseline_mb = current_rss_mb()
        self.peak_mb = self.baseline_mb
        self._thread.start()

    def stop(self) -> dict[str, float]:
        self._stop.set()
        self._thread.join(timeout=2.0)
        return {
            "rss_before_mb": round(self.baseline_mb, 1),
            "peak_rss_mb": round(self.peak_mb, 1),
            "peak_increase_mb": round(max(0.0, self.peak_mb - self.baseline_mb), 1),
        }


def synthetic_servc_frame(rows: int) -> pd.DataFrame:
    base = datetime(2024, 1, 1, 9)
    rng = np.random.default_rng(7)
    inst = [f"기관{i % 300}시청" for i in range(rows)]
    titles = [f"{2020 + (i % 5)}학년도 청소용역 {i % 300}호" for i in range(rows)]
    return pd.DataFrame(
        {
            "bid_ntce_no": [f"R24BK{i:010d}" for i in range(rows)],
            "bid_ntce_nm": titles,
            "ntce_instt_nm": inst,
            "dminstt_nm": inst,
            "category": ["Servc"] * rows,
            "cntrct_mthd_nm": rng.choice(["제한경쟁", "일반경쟁", "수의계약"], rows),
            "ntce_kind_nm": rng.choice(["등록공고", "재공고"], rows),
            "bid_methd_nm": rng.choice(["전자입찰", "적격심사"], rows),
            "presmpt_prce": rng.integers(100_000_000, 900_000_000, rows).astype(float),
            "base_amount": rng.integers(95_000_000, 850_000_000, rows).astype(float),
            "bid_ntce_dt": [base + timedelta(days=i % 400) for i in range(rows)],
            "bid_clse_dt": [base + timedelta(days=(i % 400) + 10) for i in range(rows)],
            "openg_dt": [base + timedelta(days=i % 800) for i in range(rows)],
            "sucsf_bid_amt": rng.integers(90_000_000, 800_000_000, rows).astype(float),
            "winning_rate": rng.uniform(78, 102, rows),
            "lwlt_rate": np.where(
                rng.random(rows) < 0.6,
                rng.choice([0.0, 87.745, 89.995, 85.0], rows),
                np.nan,
            ),
            "prearng_mthd": rng.choice(["복수예가", "단일예가", "없음"], rows),
            "sucsfbid_mthd_nm": rng.choice(["적격심사", "최저가"], rows),
            "srvce_div_nm": rng.choice(["일반용역", "기술용역"], rows),
            "lrg_clsfc_nm": rng.choice(["시설관리", "청소", "경비", "기타"], rows),
            "mid_clsfc_nm": [f"중분류{i % 40}" for i in range(rows)],
            "clsfc_nm": [f"소분류{i % 200}" for i in range(rows)],
            "intrbid_yn": rng.choice(["Y", "N"], rows),
            "ppsw_gnrl_srvce_yn": rng.choice(["Y", "N"], rows),
            "tech_ablt_evl_rt": rng.choice([np.nan, 90.0, 80.0], rows),
            "bid_prce_evl_rt": rng.choice([np.nan, 10.0, 20.0], rows),
            "tot_prdprc_num": rng.choice([15.0, np.nan], rows),
            "drwt_prdprc_num": rng.choice([4.0, np.nan], rows),
        }
    )


def _trainer_result(rows: int, *, fast: bool, n_folds: int, trace: bool) -> dict[str, object]:
    stages: list[tuple[str, float]] = []
    frame = synthetic_servc_frame(rows)
    input_mb = float(frame.memory_usage(deep=True).sum() / 1e6)
    sampler = RssSampler()
    sampler.start()
    started = time.time()
    if trace:
        import src.ml.trainer as trainer_module

        names = [
            "attach_institution_history",
            "attach_repeat_history",
            "_collect_category_levels_chunked",
            "_time_based_split",
            "_cross_validate_model",
            "_refit_on_full",
            "_train_quantile_models",
            "save_baseline_distributions",
        ]
        for name in names:
            original = getattr(trainer_module, name)

            def make_wrapper(orig, label):
                def wrapped(*args, **kwargs):
                    result = orig(*args, **kwargs)
                    stages.append((label, round(current_rss_mb() - sampler.baseline_mb, 1)))
                    return result

                return wrapped

            setattr(trainer_module, name, make_wrapper(original, name))

    hyperparams = FAST_HYPERPARAMS if fast else None
    with tempfile.TemporaryDirectory() as registry:
        metadata = ModelTrainer(registry_dir=registry, category_code="Servc").train_and_register(
            frame, hyperparams=hyperparams, n_folds=n_folds
        )
    elapsed = round(time.time() - started, 2)
    result: dict[str, object] = {
        "mode": "trainer",
        "rows": rows,
        "fast": fast,
        "n_folds": n_folds,
        "elapsed_s": elapsed,
        "input_frame_mb": round(input_mb, 1),
        "model_type": metadata["model_type"],
        "stages": stages,
    }
    result.update(sampler.stop())
    return result


def _dataset_result(rows: int, *, compact: bool) -> dict[str, object]:
    from src.ml.dataset import build_training_dataset

    columns = list(_dataset_columns())
    frame = synthetic_servc_frame(rows)
    input_mb = float(rows * len(columns) * 8 / 1e6)

    class _Row:
        __slots__ = ("_positions", "_values")

        def __init__(self, values, positions):
            self._values = values
            self._positions = positions

        def keys(self):
            return columns

        def __getitem__(self, key):
            if isinstance(key, int):
                return self._values[key]
            return self._values[self._positions[key]]

    positions = {column: index for index, column in enumerate(columns)}

    class _Streamed:
        def __init__(self, data, keys):
            self._data = data
            self._keys = keys

        def keys(self):
            return self._keys

        def __iter__(self):
            for values in self._data.itertuples(index=False, name=None):
                yield _Row(values, positions)

        def mappings(self):
            return self

        def all(self):
            return list(self)

        def close(self):
            return None

    class _FakeSession:
        def execute(self, stmt):
            return _Streamed(frame, columns)

    class _FakeStmt:
        def execution_options(self, **kwargs):
            return self

    sampler = RssSampler()
    sampler.start()
    started = time.time()
    with tempfile.TemporaryDirectory() as out_dir:
        df = build_training_dataset(
            _FakeSession(),
            category_code="Servc",
            output_dir=Path(out_dir),
            require_announcement=False,
            compact=compact,
            persist=False,
        )
    elapsed = round(time.time() - started, 2)
    result: dict[str, object] = {
        "mode": "dataset",
        "rows": rows,
        "compact": compact,
        "elapsed_s": elapsed,
        "output_rows": len(df),
        "input_mb": round(input_mb, 1),
        "output_frame_mb": round(float(df.memory_usage(deep=True).sum() / 1e6), 1),
    }
    result.update(sampler.stop())
    return result


def _dataset_columns() -> tuple[str, ...]:
    from src.ml.dataset import TRAINING_COLUMNS

    return TRAINING_COLUMNS


def run(
    rows: int,
    *,
    fast: bool,
    n_folds: int,
    trace: bool,
    mode: str = "trainer",
    compact: bool = False,
) -> dict[str, object]:
    if mode == "dataset":
        return _dataset_result(rows, compact=compact)
    return _trainer_result(rows, fast=fast, n_folds=n_folds, trace=trace)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--fast", action="store_true")
    parser.add_argument("--n-folds", type=int, default=3)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--mode", choices=["trainer", "dataset"], default="trainer")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.rows,
                fast=args.fast,
                n_folds=args.n_folds,
                trace=args.trace,
                mode=args.mode,
                compact=args.compact,
            ),
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
