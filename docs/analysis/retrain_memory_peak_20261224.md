# 용역 재학습 최고 메모리 축소 측정

> 작성일: 2026-12-24
> 작업: `.orca/capsules/task_retrain_memory_peak_20261224/capsule.yaml`
> 대상: `src/ml/dataset.py`, `src/ml/trainer.py`

---

## 1. 목적

용역 재학습(`build_training_dataset` -> `train_and_register`)의 학습 결과를 바꾸지 않고
최고 상주 메모리를 줄여 표본 95만 행이 가용 5.8GB 안에서 끝나게 합니다.
운영 DB 는 읽지 않고 합성 Servc 표본으로 측정했습니다.

---

## 2. 측정 방법

- 측정기: `tests/retrain_memory_probe.py` (별도 프로세스 실행)
- 값: 입력 프레임이 이미 상주한 뒤부터 30ms 간격으로 현재 RSS 를 샘플링한
  `peak_increase_mb = 최고 현재 RSS - 시작 현재 RSS`
- 학습 표본: `tests/retrain_memory_probe.py` 의 고정 합성 Servc 프레임
  (30,000 / 120,000 / 240,000 행, 모두 30만 행 이하)
- 학습 측정은 반복 횟수를 줄인 고정 하이퍼파라미터(트리 8회, `n_folds=3`)로
  수정 전후 같은 조건에서 비교하며 측정 한 번은 10~16초입니다.
- 데이터셋 측정은 합성 커서 행을 주는 가짜 세션으로 `build_training_dataset`
  기본 compact 경로를 실행합니다(수정 전후 모두 같은 표본과 순서).
- 수정 전 값은 같은 측정기에서 `main` 의 `src/ml/trainer.py` 와
  `src/ml/dataset.py` 소스를 읽어 실행해 측정했습니다.

---

## 3. 측정 결과

### 3.1 `train_and_register` 최고 메모리 증가분

| 표본 행 수 | 수정 전 MB | 수정 후 MB | 감소율 |
| --- | ---: | ---: | ---: |
| 30,000 | 540.1 | 347.2 | 35.7% |
| 120,000 | 1,093.8 | 627.3 | 42.6% |
| 240,000 | 1,838.5 | 1,015.7 | 44.8% |

### 3.2 `build_training_dataset` compact 경로 최고 메모리 증가분

| 표본 행 수 | 수정 전 MB | 수정 후 MB | 감소율 |
| --- | ---: | ---: | ---: |
| 30,000 | 70.5 | 27.5 | 61.0% |
| 120,000 | 115.8 | 47.6 | 58.9% |
| 240,000 | 165.9 | 93.5 | 43.6% |

두 경로 모두 표본 크기별로 30% 이상 감소했습니다. 240,000 행에서 학습 증가분이
1,015.7 MB 이므로, 표본 948,725 행에서도 같은 선형 비율이면 증가분은 약 4.0GB
수준이며 입력 프레임과 런타임 상주분을 더해도 5.8GB 안에 들어올 것으로 추정합니다.
실데이터 최고 메모리는 병합 전에 코디네이터가 확인합니다.

---

## 4. 바꾼 내용

### 4.1 `src/ml/trainer.py`

- 이력 첨부(`attach_institution_history`, `attach_repeat_history`)에는 두 함수가
  실제로 읽는 5개 열만 복사해 넘기고, 첨부 결과 9개 열은 청크별로 원본 입력
  프레임 행에 합쳐 특징을 만듭니다. 호출자 입력 프레임은 복사만 하고 수정하지
  않습니다. 전체 열 프레임을 첨부 과정에서 두 번 복사하던 상주분이 사라집니다.
- 특징 프레임을 전체 97열이 아니라 모델과 baseline 이 쓰는 특징 열만으로
  청크마다 조립합니다(`_build_feature_frame_reduced_chunked`). 열 조각을 열 단위로
  합쳐 전체 특징 프레임과 concat 복사본이 동시에 살아남지 않게 했습니다.
- `FEATURE_CHUNK_ROWS` 기본값을 50,000 에서 4,000 으로 낮춰 행 dict·특징 dict
  일시 피크를 줄입니다.
- `apply_categorical_dtypes` 를 전체 프레임 사본 대신 한 열씩 제자리에서
  적용합니다(`_apply_categorical_dtypes_inplace`). 문자열은 낮추지 않고 기존과
  같은 범주형 dtype·수준을 유지합니다.
- 후보 모델 평가 동안에는 전체 특징 프레임(`X`)을 놓고 학습·검증 구간 사본만
  들고 있다가, 선택이 끝나면 두 구간을 원래 행 순서로 합쳐 복원합니다.
  선택되지 않은 후보 모델과 평가용 폴드 사본은 평가 직후 놓습니다.
- `_to_numeric_matrix` 는 전체 프레임 사본을 만들지 않고 float 행렬 하나에
  열을 바로 채웁니다.
- baseline 은 열 목록 계약(`excluded_features`)을 유지하는 가벼운 뷰
  (`_BaselineFrameView`)를 넘겨 특징 열 요약과 집단 분리만 계산합니다.
- 기존 공개 진입점과 함수 시그니처(`train_and_register`, `_cross_validate_model`,
  `_build_feature_frame_chunked` 등)는 그대로 두었습니다.

### 4.2 `src/ml/dataset.py`

- compact 읽기 기본 묶음 크기를 50,000 에서 10,000 으로 낮춰 DB 행 문자열 버퍼의
  일시 상주분을 줄입니다. 묶음별 범주형 변환은 유지해 반환 프레임의 dtype 과
  값을 그대로 보존합니다.
- 묶음 DataFrame 목록과 완성 프레임을 동시에 통째로 들지 않도록 열을 하나씩
  옮기며 조립합니다.
- 낙찰률·추정가격 행 제외 조건을 한 번에 모아 필터 사본을 한 번만 만들고,
  `presmpt_prce` 변환은 원래 통과 행 집합에서 수행해 값·dtype·제외 규칙·로그가
  이전과 같습니다. 기본(비 compact) 읽기도 RowMapping 목록을 통째로 들지 않고
  행 스트림에서 dict 목록 하나만 만듭니다.

---

## 5. 동작 보존 확인

`tests/test_retrain_memory_peak_20261224.py` 에 추가한 시험이 다음을 단언합니다.

- `test_attached_frame_is_released_before_refit`: 이력 첨부 중간 프레임이 전량
  재적합 시점에 이미 해제되어야 합니다.
- `test_training_feeds_only_feature_columns_and_legacy_frames`: 첨부 입력 열 축소,
  범주 수준 수집·교차검증·전량 재적합에 넘기는 프레임이 이전 경로와 같은
  열·값·정확한 분할인지, 호출자 입력 프레임이 변하지 않았는지 확인합니다.
- `test_predictions_metrics_metadata_and_baseline_match_legacy`: 고정 표본에서
  후보별 CV·홀드아웃 지표, 홀드아웃 예측값, 저장 모델 재적합 예측값, 메타데이터,
  baseline JSON(생성 시각 제외)이 이전 경로와 정확히 같은지 확인합니다.
- `test_synthetic_peak_increase_is_at_least_30_percent_lower`: 3만 행 표본의
  최고 메모리 증가분이 기준 코드 540.1MB 대비 30% 이상 작아야 합니다.
- 기존 `tests/test_trainer_memory.py` 의 시험들은 수정하지 않았습니다.

---

## 6. 재현 명령

```bash
uv run python tests/retrain_memory_probe.py --rows 30000 --fast
uv run python tests/retrain_memory_probe.py --rows 120000 --fast
uv run python tests/retrain_memory_probe.py --rows 240000 --fast
uv run python tests/retrain_memory_probe.py --rows 240000 --fast --mode dataset
```
