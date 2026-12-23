# 4개 업종 학습 범위 비교: 개찰 전 예측 저장과 개찰 뒤 자동 채점

> 작성일: 2026-12-23
> 버전: v1.0
> 관련 코드: `src/ml/core4_prospective.py`, `scripts/core4_prospective.py`
> 예약 작업: `src/tasks/scheduled_tasks.py`, `src/tasks/worker.py`

---

## 1. 목적

학습 범위가 다른 세 방식의 예측을 개찰 전에 같은 공고에 대해 저장하고, 개찰 결과가
생긴 뒤 자동 채점해 4개 업종에서 어느 방식이 더 정확한지 결과를 모르는 상태로 가린다.
이 실험은 운영 서빙 모델을 교체하지 않으며, 비교 모델을 `ModelRegistry` 에 등록하지
않는다. 예측·채점 작업은 별도 프로세스(`scripts/core4_prospective.py`)에서 실행해
서빙 프로세스의 전역 함수·설정을 바꿔치기하지 않는다.

---

## 2. 세 방식

| 방식 | 학습 행 범위 | 가중치 |
| --- | --- | --- |
| A | 전체 용역 Servc (기준) | 없음 |
| B2 | 면허 확인 4개 업종 + 2025-07-09 이전 추정 4개 업종만 | 없음 |
| C30 | 전체 용역 Servc | 4개 업종 행 30, 나머지 1 |

- 업종 추정 규칙은 `src/ml/core4_prospective.py` 의 `estimate_core4_industries` 로
  기존 분석(`docs/analysis/servc_core4_training_scope_20261223.md`)과 같다. 용역 분류명과
  공고명만 쓰며 낙찰률은 쓰지 않는다.
- 세 방식은 같은 특징 목록(35개, `training_features_for_category("Servc")`), 같은 목표값
  `log(max(낙찰률 - 하한율, 0.001))`, 같은 하이퍼파라미터(`LGB_BASE_PARAMS` +
  `CATEGORY_HYPERPARAMS["Servc"]["lightgbm"]`, 0.9 분위는 `num_leaves=63`),
  같은 시드 42, 같은 시간순 20% 조기 종료·전량 재적합, 같은 한쪽 등각 보정(0.9 분위,
  보정 행은 학습 프레임의 마지막 20%에서 고른 공통 보정 집합)을 쓴다.
- 세 모델의 차이는 학습 행 범위와 C30 가중치뿐이다. `metadata.json` 에 특징·목표값·
  시드·보정 방법·보정 행 수·보정값·파일 해시를 남긴다.

---

## 3. 학습 결과와 고정

- 학습 마감 시각: `2026-12-23 00:00:00` KST. 이 시각 이전에 개찰된 사용 가능 행만 쓴다.
- 원천 파일 해시
  - `frame_step1_v1.parquet`: `9846ea30e99e44956f21073aa8cbbf50b438a5e968c137901b3f69900f56bad1`
  - `dataset_Servc.parquet`: `769a3bcea460e8472452ddc06cb41fe7f6834ac5ff8ec4276dd13e37c55a0da2`
- 운영 조회 위치: `data/core4_prospective/models/{A,B2,C30}/`
  (`metadata.json`, `model.bin`, `model_q90.bin`). 학습 산출물은 `.cache/exp/core4_prospective/models/`
  에 그대로 두고 조율자가 운영 위치로 복사하며, 위 표의 해시로 복사본을 확인한다.
  한 번 학습한 뒤에는 `train_all_arms` 가 기존 메타데이터를 발견하면 재학습을 거부한다.
- 예측 전에 운영 위치의 `model.bin`·`model_q90.bin` sha256 을 각 `metadata.json` 의
  `model_sha256`·`q90_sha256` 과 대조한다. 파일이 없거나 일부만 있거나 해시가 다르면
  예측을 저장하지 않고 0 이 아닌 종료 코드로 실패한다.

| 방식 | 학습 행 | 4개 업종 행 | 보정 행 | 보정값 | 학습 시간 | 최대 RSS | model.bin SHA-256 | model_q90.bin SHA-256 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| A | 732,156 | 37,780 | 4,980 | -0.053474 | 29.28초 | 2,986 MB | `00cda8b999547c5f4b8505232332448aa36453e6e9d22d905076a01f8a515a6d` | `50c12d3890514edcef15a916a49db7e617b72609297671d56aedfd3f55906289` |
| B2 | 37,780 | 37,780 | 4,980 | -0.010864 | 5.03초 | 2,986 MB | `46f5df0b44438a181cdf118c15d656e63d00e364a7f04a71d287e1a502a31a02` | `44cc8a494391ff3768d71089974396a114cfe9aafe71813e9869cb91ec09cdd1` |
| C30 | 732,156 | 37,780 | 4,980 | -0.019006 | 60.36초 | 2,986 MB | `dda8b83719b23ed5ede1dc0aae69779e4f1e65140c10e40535f434281038a002` | `005029ee56ac0f2013050082e73fc346259fdd198654a448266a413c29492194` |

---

## 4. 개찰 전 예측

- 실행: `uv run python -m src.ml.core4_prospective predict`
  (`scripts/core4_prospective.py` 는 같은 처리를 부르는 얇은 진입점이다.)
- 매일 07:17 KST 자동 실행(`core4_prospective_predict_task`). 낮 수집은 07:10 이며
  시작 뒤 매시 5분·5분 배수·10분 배수·매시 23분과 겹치지 않는다. 다른 정기 작업
  (00:30, 02:00, 03:00, 04:00, 05:30, 05:37)과도 겹치지 않는다.
- 07:17 에 수집이 끝나지 않았으면 그 시점까지 DB 에 저장된 공고만 대상으로 예측하고,
  그 뒤에 수집된 공고는 그날 예측에서 빠진 채 다음 날 예측·채점 흐름으로 넘어간다.
- worker 컨테이너에는 저장소의 `src`, `data`, `ml_registry`, `chroma_db` 만 연결되어
  있으므로 예약 작업은 `python -m src.ml.core4_prospective predict|score` 로 실행하며
  `scripts/` 나 `.cache/` 경로를 쓰지 않는다.
- 대상 공고 조건
  - `category == "Servc"`, `bid_clse_dt > now`, `openg_dt > now` (둘 다 아직 미래)
  - 취소 공고(`ntce_kind_nm` 또는 `raw_data` 취소 표시) 제외
  - 4개 업종 하한율 모델 대상 판정은 운영 단일 함수 `core4_floor_applicable` 만 쓴다.
- 저장: `data/core4_prospective/predictions/YYYY-MM-DD.jsonl` 에 줄을 덧붙인다.
  이미 쓴 기록은 고치거나 지우지 않는다.
- 기록 시각(`recorded_at`)은 실행 시작 시각이 아니라 각 기록을 파일에 쓰기 직전에
  찍는다. 그 기록 시각에 이미 입찰 마감이나 개찰 시각이 되었거나 지난 공고는 저장하지
  않는다.
- 한 기록에 같은 입력으로 만든 세 방식 예측(`point`, `low`, `high`), 모델 해시,
  하한율, 기준 금액, 입찰 마감·예상 개찰 시각, 기록 시각, 특징 경로(`feature_source`:
  `serving` 또는 `fallback`)를 넣는다. 실행 결과 요약에는 운영 예측 누락 건수
  (`missing_operational_count`)와 대체 특징 사용 건수(`fallback_feature_count`)를 넣는다.
  운영 모델 로드·예측과 서빙 특징 생성이 실패하면 경고 로그를 남기고 기존 동작을
  유지하며, 로그에는 자격 증명을 지우는 `summarize_error` 를 쓴다.
- 운영 모델 `servc_core4_floor_v1` 을 읽을 수 있으면 그 시각의 예측값과 세대 ID 도
  `operational` 에 함께 저장한다. 현재 격리 작업 트리에는 `data/model_files/servc_core4_floor_v1/`
  에 `LIVE` 포인터만 있고 실제 세대·모델 파일이 없어 `operational` 은 null 로 저장되며
  경고 로그와 누락 건수가 남는다.
- `--dry-run` 은 대상을 계산하고 예측하되 파일을 쓰지 않는다.

### 4.1 실제 개찰 전 공고 읽기 전용 시험

2026-12-23 21:41:05 KST 기준으로 실제 DB 의 개찰 전 공고에 `predict --dry-run` 을
한 번 실행했다.

| 항목 | 결과 |
| --- | --- |
| 대상·예측 공고 수 | 361건 (하한율 누락 0건) |
| 걸린 시간 | 13.53초 |
| B2 - A 점 예측 절대차 | 평균 0.016289%p, 최대 0.258387%p, 차이 발생 361건 |
| C30 - A 점 예측 절대차 | 평균 0.015238%p, 최대 0.410677%p, 차이 발생 361건 |
| 운영 모델 참고값 | 로컬에 서빙 세대 파일이 없어 계산 불가(null) |

A 는 운영과 같은 전체 용역 학습 범위를 쓰지만 학습 마감 시각(2026-12-23 00:00 KST)과
고정 시드·보정 집합이 운영 재학습 시점과 달라 값이 같지 않다. 운영 모델이 있는 환경에서는
같은 기록의 `operational` 에 세대 ID 와 세 값을 남겨 A 와의 차이를 추적한다. 위 시험에서
세 방식의 점 예측 차이는 평균 0.02%p 이하로 작았고, 구간 위 끝은 B2/C30 이 서로 다른
보정값만큼 달랐다.

---

## 5. 개찰 뒤 채점

- 실행: `uv run python -m src.ml.core4_prospective score`
- 매일 07:47 KST 자동 실행(`core4_prospective_score_task`).
- 채점 대상은 예측 기록이 있고 개찰 결과(`sucsf_bid_rate`)가 생긴 공고다.
- 채점 기록 선택 규칙
  - `recorded_at` 이 실제 개찰 시각보다 **엄격히 이른** 기록 중 마지막 기록만 쓴다.
    개찰 시각과 같거나 늦은 기록은 쓰지 않는다.
  - `recorded_at` 이 입찰 마감 시각보다 **엄격히 이른** 기록만 쓴다. 마감이 지난 뒤
    채점하는 것은 정상이며, 마감 전에 저장한 기록은 그대로 채점한다. 마감 뒤에 만든
    기록은 개찰 전이어도 제외한다.
  - 개찰일이 바뀌면 실제 결과의 `rl_openg_dt`(없으면 공고 `openg_dt`)를 개찰 시각으로
    다시 대조한다. 개찰이 기록 시각보다 앞당겨지면 제외하고, 뒤로 밀리면 유효하다.
  - 취소 공고, 결과가 아직 없는 공고, 하한율이 없는 공고는 건너뛴다.
- 저장: `data/core4_prospective/scores.jsonl` 에 추가만 한다. 같은 공고·차수 키가 이미
  있으면 다시 채점하지 않는다. 채점 결과에는 세 방식별 점·구간·절대오차·0.5%p 적중·
  구간 포함·하한율 미만 여부를 남긴다.

---

## 6. 고정 판정 기준

- 200건 도달 시 중간 집계만 만들고 **우열 판정은 하지 않는다**. 200건 미만은 집계만
  보류한다. 1,000건 전에는 어떤 판정도 기록하지 않는다.
- 1,000건에 처음 도달했을 때 아래 기준으로 **한 번만** 판정하고
  `data/core4_prospective/verdict.json` 에 저장한다. 이후 점수가 추가되거나 달라져도
  저장된 판정을 다시 계산하지 않는다.
- B2 와 C30 각각 A 와 같은 공고 짝 비교를 한다. 두 비교가 있으므로 본페로니 보정으로
  구간 신뢰수준은 97.5%(양쪽 1.25%·98.75% 분위)이며, 부트스트랩 2,000회·시드
  20261223, 짝 표본 30건 미만이면 통과하지 않는다.
- 후보가 통과하려면 다섯 기준을 모두 만족해야 한다.
  1. 절대오차 차이(후보 - A)의 97.5% 구간 상한이 0 미만
  2. 0.5%p 적중률 차이의 97.5% 구간 하한이 -1.0%p 이상
  3. 후보 구간 포함률(coverage)이 0.88 이상
  4. 후보 평균 구간 폭이 A 의 1.05배 이하
  5. 후보의 하한율 미만 예측 건수가 0
- 최종 판정 문자열: 둘 다 통과하면 `adopt_both`, B2 만 통과하면 `adopt_B2`,
  C30 만 통과하면 `adopt_C30`, 모두 실패하면 `keep_A`.

---

## 7. 실행과 검증

```sh
uv run python -m src.ml.core4_prospective train      # 최초 1회, 이후 재학습 거부
uv run python -m src.ml.core4_prospective predict --dry-run
uv run python -m src.ml.core4_prospective score
uv run python -m src.ml.core4_prospective report
uv run pytest tests/test_core4_prospective_20261223.py -q
```
