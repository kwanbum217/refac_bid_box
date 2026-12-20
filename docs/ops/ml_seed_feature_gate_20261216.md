# ML 학습 시드·특징 단일 공급원 게이트

> **작성일**: 2026-12-16
> **대상 과업**: `ml_seed_feature_gate_20261216`
> **정본 시험**: `tests/test_ml_seed_feature_gate_20261216.py`
> **특징 공급원 검사**: `scripts/check_feature_single_source.py`

---

## 1. 목적

학습 재현성과 `src/ml/features.py` 단일 특징 공급원 규칙을 선언이 아니라 시험과 저장소 검사로 강제합니다. 검증은 `data/model_files` 자산이 없는 격리 워크트리에서도 돌도록 합성 소형 데이터만 사용합니다.

---

## 2. 학습 시드

| 항목 | 내용 |
| --- | --- |
| 기본 시드 상수 | `src/ml/training_config.py` 의 `DEFAULT_TRAINING_SEED = 42` |
| 학습 진입점 인자 | `ModelTrainer.train_and_register(..., seed: int = 42)` |
| 시드 주입 | `hyperparams_for_category(category_code, overrides, seed)` 가 `apply_training_seed` 와 `SEED_PARAM_BY_MODEL` 로 모든 모델 경로에 `random_state`/`random_seed` 를 기록 |
| 메타데이터 | 저장 `metadata.json` 의 `hyperparams` 에 시드가 반영된 각 모델 파라미터 기록 |
| 누락 방지 | `train_and_register` 는 시드가 주입되지 않은 모델 경로를 조회하면 모델 이름을 포함한 `RuntimeError` 로 거부하고, 시험은 모든 학습 경로의 모델 파라미터에서 같은 시드를 확인 |

`tests/test_ml_seed_feature_gate_20261216.py::test_same_seed_trains_identical_predictions` 는 같은 시드로 두 번 학습한 뒤 저장된 `model.bin` 의 예측이 완전히 같은지 확인합니다. `test_training_entrypoint_exposes_seed_default_42` 는 시드 인자와 기본값 42가 사라지면 실패합니다. `test_new_training_path_without_seed_fails` 는 새 학습 경로가 시드 매핑이나 시드 전달을 빠뜨리면 실패합니다.

---

## 3. 특징 단일 공급원 검사

`scripts/check_feature_single_source.py` 는 `src/` 와 `scripts/` 의 모든 `.py` 파일을 AST 로 검사합니다.

1. 학습 특징 계약의 키(`NUMERIC_FEATURES`, `CATEGORICAL_FEATURES`, `SERVC_EXTRA_FEATURES`, `REPEAT_FEATURES`)를 `src/ml/features.py` 밖에서 직접 생성하거나 덮어쓰면 위반입니다.
2. `features`/`feature_map` 등 특징 컨테이너에 새 키를 직접 넣으면 위반입니다.
3. 이름이 특징 생성 함수인데 `build_feature_frame`/`build_feature_dict`/`build_default_feature_map` 등 `features.py` 공급원을 거치지 않고 특징 컬럼을 직접 만들면 위반입니다.
4. 이름이 특징 생성 함수인데 `features.py` 공급원을 거치지 않고 dict 리터럴이나 DataFrame 을 바로 반환해도 위반입니다(예: `def build_custom_features(row): return {...}`).

실행 방법:

```bash
python3 scripts/check_feature_single_source.py
```

위반이 있으면 파일과 줄, 사유를 표준 오류로 출력하고 종료 코드 1을 반환합니다.

---

## 4. 허용 목록

오프라인 실험·진단 스크립트처럼 의도적으로 특징을 덧붙이는 경로는 `FEATURE_ALLOWLIST` 에 **파일 경로와 사유**를 함께 명시해 통과시킵니다.

| 파일 | 사유 |
| --- | --- |
| `scripts/build_servc_flag_dataset.py` | 기관 유형 플래그 특징 3종을 실험용 파생 parquet 에 덧붙이는 오프라인 데이터셋 빌더이며 운영 특징 계약에는 넣지 않습니다. |
| `scripts/eval_servc_flag_features.py` | 기관 유형 플래그 특징 3종의 효과를 비교하는 오프라인 실험 스크립트라서 플래그 컬럼을 직접 붙입니다. |
| `scripts/compare_servc_inst_fallback_paired.py` | 기관 이력 대체 정의를 쌍대 비교하는 오프라인 실험으로 특징 dict의 기관 이력 세 값을 의도적으로 덮어씁니다. |
| `scripts/diagnose_serving_vs_holdout_model.py` | 서빙 모델과 홀드아웃 모델을 진단하려고 요일 주기 특징을 직접 재구성합니다. |
| `scripts/ablation_servc_features.py` | 용역 특징 묶음의 제거 효과를 측정하는 오프라인 ablation 스크립트로 로그 가격·월·요일 특징을 직접 만듭니다. |
| `scripts/eval_servc_year_holdout.py` | 연도 홀드아웃을 재현하는 오프라인 평가 스크립트로 필요한 특징을 직접 만듭니다. |
| `scripts/segment_servc_models.py` | 용역 세그먼트별 모델을 비교하는 오프라인 실험 스크립트로 세그먼트별 특징을 직접 계산합니다. |

`RAW_INPUT_PROVIDERS` 는 `src/ml/institution_history.py` 와 `src/ml/repeat_history.py` 입니다. 두 모듈은 특징 파생 규칙을 두지 않고 기관·반복 발주 이력의 원천 값만 학습 프레임에 공급하며, 특징 조합과 범주 인코딩은 `src/ml/features.py` 가 담당합니다.

허용 목록에 없는 새 파일이 특징을 만들면 실패하고, 허용 목록 파일은 통과하며, 각 항목에 사유가 비어 있으면 시험이 실패합니다.
