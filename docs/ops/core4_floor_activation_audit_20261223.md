# 코어4 하한율 모델 활성화 감사 (2026-12-23)

> **작성일**: 2026-12-23
> **대상 모델**: `servc_core4_floor_v1` (4개 업종·낙찰하한율 보유 용역 공고 하한율 초과분 모델)
> **스위치**: `ML_CORE4_FLOOR_MODEL_ENABLED` (기본값 `false`)

---

## 1. 결론 요약

| 항목 | 결론 |
| --- | --- |
| 컨테이너 전달 | `docker-compose.yml` 의 `app`·`worker` 모두 `ML_CORE4_FLOOR_MODEL_ENABLED=${ML_CORE4_FLOOR_MODEL_ENABLED:-false}` 로 기본 꺼짐 전달. 운영 compose 는 이 서비스 환경변수를 상속합니다 |
| 스위치 꺼짐 | 사용자 예측 응답·질의 횟수·모델 목록이 스위치 도입 이전과 같음 |
| 스위치 켜짐 | 사용자 요청 경로(예측 API, 평가, 보고서, 챗봇)는 기존 병합 동작대로 대상 공고에서 새 모델 사용 |
| 자동 승격 | 평가·승격 전 점검·승격 후 감시 예측 호출은 `suppress_core4_floor_selection()` 문맥 안에서 기존 모델(`servc_institution_v1`)을 직접 지정해 호출하므로 새 모델 값이 섞이지 않음 |
| 진짜 대체 응답 | 우회 문맥과 무관하게 `_smoke_failure_reason` 이 `fallback_used`·`unexpected_model_id` 를 그대로 실패 처리 |
| 승격 기준 | 표본 하한, 개선폭 기준, 롤백 조건, 기존 시험 단언 변경 없음 |

---

## 2. 과거 승격·감시가 오판하던 원인과 수정

### 2.1 원인

- `src/ml/auto_promotion.py` 는 `predict_price_api` 로 기존 모델의 짝대 비교, 승격 전 스모크 점검, 승격 후 감시를 수행합니다.
- 승격 전 스모크 점검은 `model_name = servc_institution_v1` 을 직접 지정해 호출합니다. 스위치가 켜지면 `select_model_for_features` 가 이 기본 모델 요청을 `servc_core4_floor_v1` 로 바꾸므로 응답 `model_id` 가 기존 모델과 달라져 `_smoke_failure_reason` 이 실패로 판정합니다.
- 모델 로딩 실패로 다른 모델이 답한 진짜 대체 응답은 계속 실패여야 하므로, 실패 판정에서 새 모델 이름을 허용하는 방식은 사용하지 않았습니다.

### 2.2 수정

- `src/ml/floor_excess_model.py`
  - `contextvars.ContextVar` 기반의 `suppress_core4_floor_selection()` 문맥 관리자를 추가했습니다.
  - 문맥 안에서는 `select_model_for_features` 가 기본 모델 치환을 건너뛰고 요청 모델을 그대로 돌려줍니다.
  - `try/finally` 로 토큰을 복원하므로 예외가 나도 우회가 남지 않고, ContextVar 이므로 다른 스레드·다른 비동기 문맥으로 새지 않습니다.
- `src/ml/auto_promotion.py` 의 모든 예측 호출 지점에 이 문맥을 씌웠습니다.
  - `_call_predict_price_api`
  - `build_paired_frame` (도전자 평가, 승격 후 감시)
  - `_promote_and_verify` 스모크 점검
  - `_legacy_smoke_failed_bids` 레거시 실패 표본 점검
- `src/ml/model_registry.py`
  - `list_models_info` 는 스위치가 꺼져 있으면 `servc_core4_floor_v1` 을 사용자 모델 목록에서 제외합니다. 스위치가 켜지면 목록에 포함됩니다.

---

## 3. `predict_price_api`·서빙 모델 이름을 쓰는 정기 작업 감사

| 호출 지점 | 용도 | 스위치 켜짐 영향 | 판정 |
| --- | --- | --- | --- |
| `src/ml/auto_promotion.py` (`_call_predict_price_api`, `build_paired_frame`, `_promote_and_verify`, `_legacy_smoke_failed_bids`) | 매일 05:30 자동 승격의 도전자 평가·점검·승격 후 감시 | 우회 문맥으로 기존 모델 직접 지정. 새 모델 값이 섞이지 않음 | 수정함 |
| `src/tasks/scheduled_tasks.py` `_resolve_drift_monitor_targets` / `drift_monitor_task` | 주간 분포 드리프트 감시 | `CATEGORY_DEFAULT_MODELS` 의 서빙 모델 이름만 순회하며 `predict_price_api` 를 부르지 않음. 새 슬롯은 감시 대상에 들어오지 않음 | 변경 없음, 오판 없음 |
| `src/tasks/scheduled_tasks.py` 주간·드리프트 재학습 fan-out | 정기 재학습 | 카테고리별 기존 모델 이름(`servc_institution_v1`)으로 학습·승격 후보를 만듭니다. 새 슬롯 id 와 충돌하지 않음 | 변경 없음, 오판 없음 |
| `src/ml/serving_metrics.py` `serving_holdout_metrics` | 운영 대시보드 서빙 지표 집계 | `CATEGORY_DEFAULT_MODELS` 값만 읽어 새 슬롯의 메타데이터를 섞지 않음 | 변경 없음, 오판 없음 |
| `src/tasks/automation_steps.py` `_step_predict` | 자동화 예측 검증 | 샘플 특징에 `_servc_core4_floor_applicable` 이 없어 스위치가 켜져도 모델 선택은 바뀌지 않음. `available_models` 수는 내부 진단 값이며 사용자 모델 목록이 아님 | 변경 없음, 오판 없음 |
| `src/app/api/v1/health.py` 서빙 버전 점검 | 컨테이너 헬스체크 | `CATEGORY_DEFAULT_MODELS` 값만 검사하므로 새 슬롯이 없거나 로드되지 않아도 거짓 불일치를 내지 않음 | 변경 없음, 오판 없음 |
| `src/app/api/v1/predictions.py` `list_predictions_models` (`ModelRegistry.list_models_info`) | 사용자가 고르는 모델 목록 | 스위치가 꺼져 있으면 새 슬롯 숨김. 스위치가 켜지면 기존 병합 동작대로 노출 | 수정함 |
| `src/app/api/v1/predictions.py` `predict_price_api` | 사용자 예측 API | 스위치가 켜지면 대상 공고의 기본 모델을 새 모델로 치환 | 기존 동작 유지 |
| `src/app/api/v1/evaluations.py` | 평가·추천 API | `predict_price_api` 를 그대로 호출하므로 스위치를 따름 | 기존 동작 유지 |
| `src/app/services/report/notice_facts.py` | 보고서 사실 생성 | `predict_optimal_price_with_provenance` 로 스위치를 따름 | 기존 동작 유지 |
| `src/app/services/tools/bid_prediction_tool.py` | 챗봇 예측 도구 | `predict_optimal_price_with_provenance` 로 스위치를 따름 | 기존 동작 유지 |
| `src/ml/predictor.py` | 배치/내부 추론 | `predict_optimal_price_with_provenance` 경유. 스위치가 꺼져 있으면 선택 불변 | 기존 동작 유지 |
| `scripts/compare_*`, `scripts/eval_*` | 개발·평가 스크립트 | 스위치 값을 명시하거나 고정 모델을 지정하는 개발 도구이며 정기 운영 작업이 아님 | 변경 없음 |

---

## 4. 모델 슬롯 설치와 배포 호환

- `data/model_files/servc_core4_floor_v1/LIVE` 는 `v_20261223_055456_570_production` 을 가리킵니다.
- 세대 폴더(`generations/`)는 `.gitignore` 대상이라 `model.bin`, `model_q90.bin`, `metadata.json`, 서명 파일 `artifact_manifest.json` 을 모두 커밋하지 않습니다. 병합 직후 운영 머신의 세대 폴더에 함께 설치합니다.
- `model.bin` 이 없는 CI·새 작업 폴더에서는 `ModelRegistry` 가 해당 슬롯 로드 실패를 격리해 기록하므로 시험 수집과 서버 시작이 실패하지 않습니다.
- 스위치가 꺼진 환경에서는 `list_models_info` 가 새 슬롯을 사용자 목록에서 제외하고, `select_model_for_features` 가 어떤 예측도 새 모델로 보내지 않습니다.
- 서빙 버전 감시는 `CATEGORY_DEFAULT_MODELS` 의 기존 서빙 모델만 확인하므로 새 슬롯의 부재·로드 실패로 오판하지 않습니다. 무결성·백업 점검은 `data/model_files` 아래 로컬 슬롯 디렉터리를 그대로 다루며 새 슬롯을 별도 하드코딩하지 않습니다.

---

## 5. 검증

- `tests/test_core4_floor_holding_eval_isolation_20261223.py`: 스위치를 켠 채 실제 호출 경로로 평가·스모크 점검을 돌려 기존 모델 값이 쓰이고 승격이 통과하는지, 진짜 대체 응답은 실패하는지, 우회 문맥이 다른 스레드·예외 뒤에 복원되는지 확인합니다.
- `tests/test_model_listing_core4_floor_gate_20261223.py`: 스위치 꺼짐 모델 목록과 모델 선택이 그대로인지 확인합니다.
- `tests/test_core4_floor_compose_flag_20261223.py`: 개발·운영 compose 양쪽 `app`·`worker` 에 기본 false 로 스위치가 전달되고, `.env.example` 은 주석 처리된 예시만 두며 환경변수 문서·감사 문서가 계약을 지키는지 확인합니다.
