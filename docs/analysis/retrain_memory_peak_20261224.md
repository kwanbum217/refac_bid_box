# 용역 재학습 최고 메모리 축소 측정

> 작성일: 2026-12-24
> 작업: `.orca/capsules/task_8bc80da08a4f/capsule.yaml`
> 대상: `src/ml/dataset.py`, `src/ml/trainer.py`, `src/ml/training_frames.py`,
> `src/ml/institution_history.py`, `src/ml/repeat_history.py`

---

## 1. 목적

용역 재학습(`build_training_dataset` -> `train_and_register`)의 학습 결과를 바꾸지 않고
최고 상주 메모리를 줄여 표본 95만 행이 가용 5.8GB 안에서 끝나게 합니다.

---

## 2. 측정 방법

- **운영과 같은 리눅스 이미지 실측(코디네이터 제공, 이력 첨부 재작성 전 기준)**
  - 합성 표본 30,000 / 100,000 / 300,000 행, 최고 메모리 증가분(MB)
  - 100,000 행 단계 추적: 시작 452 -> `attach_institution_history` 뒤 559
    (도중 692) -> `attach_repeat_history` 뒤 828 (도중 898, 전체 최고)
    -> 이후 LightGBM·CatBoost 학습 870~900.
  - 최고점은 이력 붙이기 구간이고, 그 상주 메모리가 학습 끝까지 남았습니다.
- **macOS RSS 측정은 신뢰할 수 없습니다.** macOS 의 메모리 압축 때문에 이전에
  보고한 36~42% 감소율과 5.8GB 추정은 실제 리눅스 동작을 반영하지 못합니다.
  아래 3.1 의 리눅스 실측으로 대체하고, macOS 수치는 근거로 쓰지 않습니다.
- 메모리 회귀 시험은 운영체제와 무관한 `tracemalloc` 최고값으로 이전 구현과
  비교합니다(`tests/test_history_memory_20261224.py`). 합성 표본은 10만~30만 행
  범위에서 측정합니다.
- 이력 첨부를 다시 쓴 뒤의 최종 리눅스 실측은 코디네이터가 리눅스 운영 이미지에서
  수행했습니다.

---

## 3. 측정 결과

### 3.1 리눅스 운영 이미지 실측 (이력 첨부 최적화 후)

| 표본 행 수 | 수정 전 MB | 수정 후 MB | 감소율 |
| --- | ---: | ---: | ---: |
| 30,000 | 402 | 305 | 24.1% |
| 100,000 | 688 | 451 | 34.4% |
| 300,000 | 1,424 | 755 | 47.0% |

100,000 행 단계 추적(최적화 전): 시작 452 -> `attach_institution_history` 뒤 559
(도중 692) -> `attach_repeat_history` 뒤 828 (도중 898, 전체 최고)
-> 이후 LightGBM·CatBoost 학습 870~900. 최고점은 이력 붙이기 구간이었고, 그
상주 메모리가 학습 끝까지 남았습니다. 따라서 이번 보완은 두 이력 함수의 최고
메모리와 끝난 뒤 남는 상주 메모리를 줄이는 데 집중했습니다.

실데이터 948,725행 전체에서 두 이력 함수의 결과는 이전과 완전히 같았고
(`assert_frame_equal`, `check_exact`), 실행 시간은 291초에서 24초로 줄었습니다.
300,000 행 리눅스 최고 메모리는 수정 후 755MB 로, 1,424MB 에서 47.0% 줄었습니다.

### 3.2 실데이터 948,725행 리눅스 실측

리눅스 운영 이미지, 실데이터 948,725행, 운영 하이퍼파라미터, 5폴드, 각 1회입니다.

| 지표 | 이전 코드 476d69d8 | 새 코드 c7793833 | 감소 |
| --- | ---: | ---: | ---: |
| 전체 최고 상주 메모리 | 3,812MB (CatBoost 단계) | 3,664MB (LightGBM 분위 학습·baseline 저장 단계) | 148MB (3.9%) |
| CatBoost 단계 최고 | 3,812MB | 3,466MB | 346MB (9.1%) |
| CatBoost 학습 시작 직전 RSS | 1,797MB | 1,789MB | 거의 같음 |
| 전체 실행 시간 | 207초 | 200초 | - |

이전 코드 476d69d8 의 3,812MB 는 CatBoost 후보의 마지막 학습(교차검증 뒤
학습 구간 전체로 하는 홀드아웃 평가용 학습)에서 나왔고, 이 실행에서 전량 재적합한
모델은 LightGBM 입니다. 상한 3,584MB 컨테이너에서는 이 최고점 때문에 종료 코드
137 로 죽었습니다. 새 코드 c7793833 의
전체 최고점은 LightGBM 분위 학습과 baseline 저장 단계이며 CatBoost 단계 최고는
3,466MB 로 내려갔습니다. CatBoost 시작 직전 RSS 는 1,797 / 1,789MB 로 같습니다.

이력 첨부 최적화 전 948,725행 값 약 4,900MB 는 추정이며 운영 설정 실측이 아닙니다.
476d69d8 에서 학습 반복을 8회로 줄인 설정은 2,735MB 였습니다(운영 설정과 다른 조건).

효과 없던 시도: 각 fit 직전에 `gc.collect` 와 glibc `malloc_trim(0)` 을 불러도 전체
최고는 3,741MB 로 줄지 않았고, CatBoost 학습 뒤 RSS 는 2,191 -> 2,189MB 처럼 거의
돌아오지 않았습니다. 원인은 확인하지 못했고 코드에는 넣지 않았습니다.

### 3.2.1 DB 적재 단계 리눅스 실측

리눅스 운영 이미지, 실데이터 948,725행, 각 1회 실측입니다. DB 적재 단계는 최고
3,039MB(464초, 끝난 뒤 1,075MB)였고, 학습 단계는 최고 3,664MB(운영 하이퍼파라미터,
5폴드, 200초)였습니다. 두 단계는 따로 잰 값이며 한 프로세스로 이어서 잰 값이
아닙니다. 실데이터에서 뽑은 100,000행·300,000행 표본과 948,725행 전체 수치 모두
학습·평가 경로의 최고 상주 메모리이며, macOS RSS 는 메모리 압축 때문에 근거로
쓰지 않습니다.

### 3.2.2 재학습 시작 메모리 기준

위 실측을 근거로 `ML_RETRAIN_MIN_AVAILABLE_MEMORY_MB` 기본값을 이전 기준값에서
5000 으로 낮춥니다. 5000 은 학습 단계 최고값 3,664MB 에 약 1.3GB 여유를 더한
값입니다.

- **한계**: 두 단계를 따로 쟀으므로 한 프로세스로 이어서 돌릴 때의 최고값은
  아닙니다. 실행 도중 다른 작업이 메모리를 쓰면 부족할 수 있고, 가드는 시작할
  때 한 번만 확인합니다.
- 이전 기준은 줄이기 전 추정으로 정한 값이라 평소 가용량 약 5.4GB 에서 재학습이
  늘 건너뛰어졌고, 2026-12-24 07:00 재학습도 가용 4,082MB 로 건너뛰었습니다.

CatBoost 입력 프레임 최소 사본 변경(c7793833) 뒤 실데이터에서 뽑은 표본의 리눅스
재측정은 운영 설정, 5폴드, 각 1회로 진행했습니다.

| 표본 | 전체 최고 MB (476d69d8 -> c7793833) | CatBoost 단계 최고 MB (476d69d8 -> c7793833) |
| --- | --- | --- |
| 100,000행 | 782 -> 807 (줄지 않음) | - |
| 300,000행 | 1,500 -> 1,340 | 1,500 -> 1,247 |

300,000행 새 코드의 최고점은 LightGBM 단계입니다. 변경과 무관한 앞 단계도 약
200MB 차이가 나서 일부 차이는 측정 편차입니다.

### 3.3 `tracemalloc` 합성 표본 비교 (이전 구현 대비, OS 독립)

`tests/test_history_memory_20261224.py` 의 이전 구현 복사본과 같은 합성 표본으로
측정한 최고 추적 메모리 증가분입니다.

| 함수 | 표본 행 수 | 이전 MB | 이후 MB | 감소율 |
| --- | ---: | ---: | ---: | ---: |
| `attach_institution_history` | 100,000 | 28.92 | 12.67 | 56.2% |
| `attach_institution_history` | 300,000 | 78.96 | 37.83 | 52.1% |
| `attach_repeat_history` | 100,000 | 33.11 | 12.87 | 61.1% |
| `attach_repeat_history` | 300,000 | 101.11 | 38.43 | 62.0% |

CatBoost 학습·예측 입력 준비의 `tracemalloc` 최고값 비교는
`tests/test_catboost_memory_20261224.py` 가 이전 구현 복사본과 함께 측정합니다.

실행 시간(같은 합성 표본, 초): 기관 이력 100,000 행 0.156 -> 0.053,
300,000 행 0.212 -> 0.076; 재발주 이력 100,000 행 0.339 -> 0.289,
300,000 행 0.798 -> 0.717 로 이전보다 느려지지 않았습니다.

macOS 에서 측정한 이전 3.1/3.2/3.3 표의 36~42% RSS 감소율과 4.7GB 추정은
메모리 압축 영향으로 신뢰할 수 없어 폐기합니다. 95만 행 전체의 최고 메모리는
리눅스 재측정으로 판단합니다.

---

## 4. 바꾼 내용

### 4.1 `src/ml/trainer.py`, `src/ml/training_frames.py`

- 이력 첨부(`attach_institution_history`, `attach_repeat_history`)에는 두 함수가
  실제로 읽는 5개 열만 복사해 넘기고, 첨부 결과 9개 열은 청크별로 원본 입력
  프레임 행에 합쳐 특징을 만듭니다. 호출자 입력 프레임은 복사만 하고 수정하지
  않습니다.
- 특징 프레임을 전체 97열이 아니라 모델과 baseline 이 쓰는 특징 열만으로
  청크마다 조립합니다. 열 조각을 열 단위로 합쳐 전체 특징 프레임과 concat
  복사본이 동시에 살아남지 않게 했습니다.
- `FEATURE_CHUNK_ROWS` 기본값을 50,000 에서 4,000 으로 낮춰 행 dict·특징 dict
  일시 피크를 줄입니다.
- 묶음 크기를 줄여도 특징 열의 자료형과 값이 전체 열을 한 번에 만든 이전
  50,000행 방식과 같도록 묶음별 Series 를 만들 때 원래 값 구분(None, 정수,
  실수, 문자열, NaN)을 보존하고, 묶음 자료형이 갈리면 전체 값을 한 열
  DataFrame 으로 다시 추론합니다.
- `apply_categorical_dtypes` 를 전체 프레임 사본 대신 한 열씩 제자리에서
  적용합니다. 문자열은 낮추지 않고 기존과 같은 범주형 dtype·수준을 유지합니다.
- 후보 모델 평가 동안에는 전체 특징 프레임(`X`)을 놓고 학습·검증 구간 사본만
  들고 있다가, 선택이 끝나면 두 구간을 원래 행 순서로 합쳐 복원합니다.
- `_to_numeric_matrix` 는 전체 프레임 사본을 만들지 않고 float 행렬 하나에
  열을 바로 채웁니다. 이전 `DataFrame.to_numpy(dtype=float)` 와 같은 F 순서(열
  우선)를 유지해 Ridge 예측값이 비트 단위로 같습니다.
- baseline 은 열 목록 계약(`excluded_features`)을 유지하는 가벼운 뷰
  (`_BaselineFrameView`)를 넘겨 특징 열 요약과 집단 분리만 계산합니다.
- 메모리용 프레임 조립 함수(`_BaselineFrameView`, `_build_feature_frame_reduced_chunked`,
  `_feature_column_series`, `_concat_series_stable`, `_assemble_feature_columns`,
  `_apply_categorical_dtypes_inplace`, 관련 상수)는 `src/ml/training_frames.py` 로
  분리했습니다. `trainer.py` 는 기존 이름(`FEATURE_CHUNK_ROWS`,
  `_build_feature_frame_chunked`, `_collect_category_levels_chunked`)을 그대로
  제공하고, 호출 시점에 trainer 모듈의 현재 청크 크기·특징 빌더·범주 적용기를
  인자로 넘겨 기존 시험의 `monkeypatch` 가 헛돌지 않게 합니다.
- `trainer.py` 의 기존 docstring 과 주석은 main 원문 그대로 복원했고, 줄 수 한도
  600줄은 `src/ml/training_frames.py` 분리로 맞췄습니다(현재 599줄).

### 4.2 `src/ml/dataset.py`

- 운영 기본 경로(`_read_training_frame_streamed`)는 행마다 dict 를 만들어 목록에
  쌓지 않고 열별 목록 버퍼에 모아 DataFrame 을 만듭니다. 반복 문자열은 작은
  캐시로 같은 객체를 다시 쓰고, 서버 커서(`stream_results=True`)는 모두 읽은 뒤
  `finally` 에서 닫아 같은 세션의 다음 질의와 충돌하지 않습니다.
- compact 경로는 기본 묶음 크기를 50,000 에서 10,000 으로 낮춰 DB 행 문자열
  버퍼의 일시 상주분을 줄이고, 묶음 DataFrame 목록과 완성 프레임을 동시에
  통째로 들지 않도록 열을 하나씩 옮기며 조립합니다. 묶음별 범주형 변환은
  유지해 반환 프레임의 dtype 과 값을 그대로 보존합니다.
- 낙찰률·추정가격 행 제외 조건을 한 번에 모아 필터 사본을 한 번만 만들고,
  `presmpt_prce` 변환은 원래 통과 행 집합에서 수행해 값·dtype·제외 규칙·로그가
  이전과 같습니다.

### 4.3 `src/ml/institution_history.py`, `src/ml/repeat_history.py`

- 문자열 키/그룹핑을 정수 코드로 바꿔 묶습니다. 기관 이력은 문자열 동치 기준
  코드(결측 -1)를 쓰고, 재발주 이력은 기관+정규화 공고명 키를 한 번만 만들어
  코드로 저장한 뒤 문자열 키 사본을 놓습니다.
- 한 건짜리 묶음은 이력이 있을 수 없으므로 pandas 계산 없이 기본값으로
  채웁니다. 두 건 이상인 묶음만 개찰일 안정 정렬 순서로 잘라
  `shift(1).expanding().mean()/count()/std()` 와 `shift(1).ewm(...).mean()` 을
  같은 pandas 계산으로 수행해 expanding 의 보정 합산과 끝자리를 유지합니다.
- 중간 Series(`shifted`, 시간 Series 등)는 묶음마다 쓰자마자 놓고, 정렬·그룹
  좌표 배열과 통계 배열은 numpy 배열로 관리해 `groupby.transform(파이썬 lambda)`
  의 묶음별 Series 생성과 문자열 키 반복 사용을 없앴습니다.
- 같은 개찰 시각 묶음 경계는 기존과 같은 규칙을 유지합니다. 기관 이력의 지수
  감쇠 값은 `(키, 개찰시각)` 묶음의 첫 행 값(결측 포함 원값)을 복제하고, 재발주
  이력의 다섯 통계는 `transform("first")` 처럼 묶음 첫 비결측 값을 복제하며
  결측 시각 행은 기존 그룹핑처럼 제외합니다. 중복 인덱스와 결측 시각 열의
  예외 동작도 이전과 같습니다.
- 입력 프레임 열 순서·인덱스·추가 열 dtype 과 값 / NaN 위치가 이전과 정확히
  같습니다.
- 개찰일 안정 정렬 순서 계산(`_time_sort_order`)은 `institution_history.py` 한 곳에
  두고 `repeat_history.py` 가 가져다 씁니다.

### 4.4 CatBoost 입력 프레임 (`prepare_catboost_frame`)

- `_train_catboost` 와 `_CatBoostFrameAdapter.predict` 는 프레임 전체를 깊은 복사한
  뒤 모든 범주형 열을 `astype(str)` 로 바꾸지 않습니다. 문자열 수준만 가진 범주형
  열은 CatBoost 가 범주형 dtype 을 그대로 읽으므로 원본 프레임을 그대로 넘깁니다.
- 문자열 수준이 아닌 범주형 열이나 범주형이 아닌 `cat_features` 열만 얕은 사본에서
  `astype(str)` 로 바꿉니다. 호출자 프레임과 나머지 열 배열은 바꾸지 않습니다.
- 이전 구현이 저장한 CatBoost 어댑터는 같은 `model`·`cat_features` 상태를 그대로
  가지므로 새 `predict` 가 이전과 같은 예측을 냅니다. 학습 설정과 저장 형식은
  바꾸지 않았습니다.
- 커밋 c7793833 리눅스 재측정(운영 설정, 5폴드, 각 1회)에서 실데이터 948,725행
  전체 최고는 476d69d8 3,812MB(CatBoost 단계)에서 3,664MB(LightGBM 분위 학습·baseline
  저장 단계)로 148MB(3.9%) 줄었고, CatBoost 단계 최고는 3,466MB 로 346MB(9.1%)
  줄었습니다. CatBoost 시작 직전 RSS 는 1,797 / 1,789MB 로 같고 실행 시간은
  207초에서 200초였습니다.
- 실데이터에서 뽑은 100,000행 표본 전체 최고 782 -> 807MB, 300,000행 표본 전체
  1,500 -> 1,340MB 와 CatBoost 단계 1,500 -> 1,247MB 는 앞 표와 같고 측정 편차가
  섞여 있습니다. 각 fit 직전 `gc.collect` 와 `malloc_trim(0)` 시도는 전체 최고
  3,741MB 로 효과가 없어 코드에 넣지 않았습니다.

---

## 5. 동작 보존 확인

`tests/test_history_memory_20261224.py` 가 이전 구현을 시험 안에 복사해 두고
다음을 단언합니다.

- 빈 키(제목이 너무 짧은 행, 빈 기관명), 결측 날짜(None·NaT·파싱 불가), 같은
  개찰 시각 묶음, 한 건짜리 묶음, 범위 밖 낙찰률, 비연속 인덱스, 중복 인덱스
  (이전과 같은 ValueError), 필수 열 누락 경로, 빈 프레임과 결측 시각 열 예외에서
  값·NaN 위치·dtype·열 순서·인덱스가 이전 구현과 정확히 같습니다.
- 기관 이력(100,000 행)과 재발주 이력(100,000 행)의 `tracemalloc` 최고 메모리
  증가분이 이전 구현보다 30% 이상 낮습니다.

`tests/test_retrain_memory_peak_20261224.py` 에 추가한 시험이 다음을 단언합니다.

- `test_attached_frame_is_released_before_refit`: 이력 첨부 중간 프레임이 전량
  재적합 시점에 이미 해제되어야 합니다.
- `test_training_feeds_only_feature_columns_and_legacy_frames`: 첨부 입력 열 축소,
  범주 수준 수집·교차검증·전량 재적합에 넘기는 프레임이 이전 경로와 같은
  열·값·정확한 분할인지, 호출자 입력 프레임이 변하지 않았는지 확인합니다.
- `test_predictions_metrics_metadata_and_baseline_match_legacy`: 고정 표본에서
  후보별 CV·홀드아웃 지표, 홀드아웃 예측값, 저장 모델 재적합 예측값, 메타데이터,
  baseline JSON(생성 시각 제외)이 이전 경로와 정확히 같은지 확인합니다.
- `test_chunked_feature_frame_preserves_whole_column_dtypes` 와
  `test_training_reduced_frame_preserves_mixed_dtype_chunks`: 전부 None 인 묶음,
  정수만 있는 묶음과 실수가 있는 묶음, 문자열과 None 이 섞인 묶음이 이어져도
  전체 열을 한 번에 만든 이전 방식과 dtype·값이 같음을 단언합니다.
- `test_default_dataset_matches_legacy_frame_parquet_and_closes_cursor`: 기본
  경로의 반환 프레임을 이전 dict 목록 DataFrame 방식과 `assert_frame_equal` 로
  맞세우고, 저장 parquet 바이트까지 같으며, 서버 커서를 닫아 다음 질의가
  가능한지 확인합니다.
- `test_default_dataset_session_can_run_followup_query`: 실제 SQLAlchemy 세션에서
  기본 경로 실행 뒤 다음 질의가 되는지 확인합니다.
- `test_numeric_matrix_keeps_legacy_memory_order_and_ridge_predictions`: 수치
  행렬의 F 순서·값과 Ridge 예측값이 이전 방식과 정확히 같은지 단언합니다.
- `test_trainer_chunk_rows_patch_reaches_training_frames`: trainer 의
  `FEATURE_CHUNK_ROWS`·`build_feature_frame` 바꿔치기가 새 모듈 호출에 전달되는지
  확인합니다.
- `test_synthetic_peak_increase_is_at_least_30_percent_lower`: 합성 10만행 이력
  표본의 `tracemalloc` 최고값을 이전 구현과 비교해 30% 이상 낮아야 합니다
  (고정 MB 문턱 제거).
- 기존 `tests/test_trainer_memory.py` 의 시험들은 수정하지 않았습니다.
- `tests/test_catboost_memory_20261224.py` 는 범주형·결측·정수 범주 표본에서 이전
  전체 복사 경로와 새 CatBoost 예측이 완전히 같음, 이전 클래스 구조로 저장한
  어댑터의 로드·예측 일치, 호출자 프레임 비변경, CatBoost 학습·예측 입력 준비의
  `tracemalloc` 최고 메모리 감소를 단언합니다.

---

## 6. 재현 명령

```bash
uv run pytest tests/test_history_memory_20261224.py
uv run pytest tests/test_institution_history.py tests/test_repeat_history.py
uv run pytest tests/test_retrain_memory_peak_20261224.py
uv run pytest tests/test_catboost_memory_20261224.py
uv run python tests/retrain_memory_probe.py --rows 240000 --mode dataset
```
