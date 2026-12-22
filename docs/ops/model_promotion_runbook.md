# 모델 승격·롤백 런북

> **작성일**: 2026-08-05
> **수정일**: 2026-12-22
> **버전**: v1.1.0
> **상태**: 수동 승격 도구 및 자동 승격·복구 엔진 구현 완료. 자동 승격 스케줄 연결은 후속 과업

---

## 1. 왜 수동인가

승격은 자동으로 일어나지 않습니다. 재학습 태스크는 `PROMOTE_CHALLENGER` 권고만 남기고 멈춥니다.

근거는 실측입니다. 2026-08-05 에 `num_leaves` 127 이 승격 게이트 4개를 전부 통과하고 홀드아웃에서 champion 을 이겼으나, 운영 경로 쌍대 비교에서 제곱오차가 유의하게 나빴습니다(t=2.13). 자동 승격이었다면 서비스가 조용히 나빠졌을 것입니다. 홀드아웃 이득이 운영에서 재현되지 않은 사례가 그 시점까지 세 번입니다.

**수동이라는 것과 도구가 없다는 것은 다릅니다.** 이 런북은 그 조작을 절차로 고정합니다.

---

## 2. 명령

| 목적 | 명령 |
| --- | --- |
| 현황 확인 | `uv run python scripts/promote_model.py status` |
| 승격 예행 | `uv run python scripts/promote_model.py promote --model <이름>` |
| 승격 실행 | `uv run python scripts/promote_model.py promote --model <이름> --category <코드> --apply` |
| 롤백 | `uv run python scripts/promote_model.py rollback --model <이름>` |

`--apply` 가 없으면 아무것도 바꾸지 않습니다. 되돌리기 어려운 변경이라 예행이 기본입니다.

---

## 3. 표준 절차

```mermaid
flowchart TD
    A["재학습 완료<br/>PROMOTE_CHALLENGER 알림 수신"] --> B["promote_model.py status<br/>지표와 거부 사유 확인"]
    B --> C{"승격 조건 통과"}
    C -- 아니오 --> D["중단. 사유를 문서에 기록"]
    C -- 예 --> E["compare_servc_models_paired.py<br/>운영 경로 쌍대 비교"]
    E --> F{"운영에서도 우세"}
    F -- 아니오 --> G["기각. 기각 목록에 근거 추가"]
    F -- 예 --> H["promote --apply"]
    H --> I["예측 API 실측 확인"]
    I --> J{"정상"}
    J -- 아니오 --> K["rollback"]
    J -- 예 --> L["work_log 에 기록"]
```

4단계(쌍대 비교)를 건너뛰지 마십시오. 홀드아웃 지표만 보고 승격한 판단이 세 번 뒤집혔습니다. 요약값 비교로 우열을 말하지 말고 같은 공고에 대한 쌍대 검정을 쓰십시오.

---

## 4. 승격 게이트

`src/ml/promotion.py::check_promotion_criteria` 가 집행합니다. 하나라도 걸리면 `--force` 없이는 승격되지 않습니다.

| 조건 | 근거 |
| --- | --- |
| 홀드아웃 분리 성공 | 분리 실패 시 지표가 학습 구간 자기 점수입니다 |
| 시계열 분할 | 무작위 분할은 미래 정보가 학습에 샙니다 |
| 어느 폴드도 R2 > 0.99 아닐 것 | `ssh_hist_premium` 타깃 누수 사고(5폴드 중 3개가 R2 0.9999999999999998) 재발 방지 |
| 서빙 가능한 특징만 요구 | `features.py` 가 만들지 못하는 특징을 요구하면 추론이 상수로 떨어집니다 |

`--force` 는 담당자 확인을 거친 경우에만 씁니다.

### 4.0 쌍대검정 판정 파일 만들기 (2026-11-11)

승격 게이트는 챌린저 디렉터리의 `paired_verdict.json` 이 `approved` 여야 통과합니다(`src/ml/promotion.py::check_promotion_criteria`). 파일이 없으면 "운영 쌍대검정 미판정" 으로 막힙니다. 새 모델·새 카테고리는 쌍대 비교를 마친 뒤 아래 명령으로 판정 파일을 만듭니다.

```bash
uv run python scripts/promote_model.py create-verdict \
  --model <모델> --version <챌린저 버전> --champion-version <서빙 버전> \
  --verdict approved --sample-hash <표본 해시> --code-commit <비교 코드 커밋> \
  --evidence <비교 보고서 경로>
```

| 항목 | 규칙 |
| --- | --- |
| `approved` | `--sample-hash`, `--code-commit` 이 없으면 거부됩니다. `--decided-at` 을 생략하면 현재 시각을 씁니다 |
| 체크섬 | 명령이 챔피언·챌린저 아티팩트 체크섬을 직접 계산해 넣습니다. 손으로 쓴 판정 파일은 쓰지 않습니다 |
| `rejected` | 이 판정을 받은 버전은 `--force` 로도 승격되지 않습니다 |
| `--force` | 구조적 조건(분할, 누수, 특징) 위반만 무시합니다. 판정 파일 부재·기각은 우회하지 않습니다 |

### 4.1 champion 은 서빙 슬롯에서 읽습니다 (2026-08-06)

재학습의 비교 대상은 **실제 서빙 중인 모델**입니다(`data/model_files/<모델>/metadata.json` 의 `source_metrics`). 레지스트리의 최신 버전이 아닙니다.

이전에는 "지표를 가진 가장 최근 레지스트리 버전" 을 champion 으로 골랐습니다. 승격된 적 없는 실험 아티팩트가 비교 대상이 되는 구조였고, `quantum_leap_v25_pro` 가 실제로 그 상태였습니다.

| 항목 | 값 |
| --- | --- |
| 서빙본 | 25.1 (원본 이식 가중치, 지표 없음) |
| 당시 비교 대상 | `v_20260802_064546_937` (표본 2개, R2 -35999) |
| 결과 | `improved_r2 = challenger.r2 >= -35999 + 최소개선` 이라 어떤 챌린저든 통과 |

**서빙본에 지표가 없으면 비교 불가로 기각합니다.** 예전 cold start 값(`rmse=inf`)은 어떤 챌린저든 자동으로 이기게 만들었습니다. 주석은 "무조건 승격되지 않도록" 이라 적혀 있었으나 동작은 정반대였습니다.

비교 불가는 조용한 기각이 아니라 경고 알림으로 나갑니다. 게이트가 판단을 못 한 상태이므로 담당자가 직접 봐야 합니다.

### 4.2 서빙 모델 지표 실측 (2026-08-06)

원본에서 이식한 모델은 학습 이력이 없어 지표가 없습니다. 그렇다고 서빙 `metadata.json` 에 지표를 써넣으면 안 됩니다. **그 파일은 체크섬 매니페스트에 포함돼 있어 한 글자만 바꿔도 G1 무손실 검증이 깨집니다.**

실측은 `data/model_metrics/<모델>.json` 사이드카에 씁니다.

```bash
uv run python scripts/measure_serving_model.py --model quantum_leap_v25_pro \
    --category Thng --since 2026-01-01 --sample 3000          # 미리보기
uv run python scripts/measure_serving_model.py --model ... --apply   # 기록
```

측정은 `SingletonPredictor.predict` 를 그대로 태웁니다. 학습 프레임에서 잰 값이 아니라 **사용자가 실제로 받는 예측**을 재므로, 서빙에서만 달라지는 결함이 있으면 이 값에 드러납니다.

사이드카는 **버전이 일치할 때만** 쓰입니다. 모델이 교체됐는데 옛 측정값을 물려주면 없는 근거로 승격을 판단하게 됩니다. 승격이 기록한 `source_metrics` 가 있으면 그쪽이 정본입니다.

#### `quantum_leap_v25_pro` 실측 결과

| 지표 | 값 |
| --- | ---: |
| RMSE | 6.3769 |
| MAE | 5.4942 |
| MAPE | 5.9648% |
| **R2** | **-0.2133** |
| 편향 | -0.0774 |

물품 2026-01-01 이후 3,000건, 실패 0건입니다. **R2 가 음수입니다 — 평균값으로 예측하는 것보다 못합니다.** 편향은 거의 없으므로 값의 중심은 맞으나 변별력이 없습니다.

이 모델은 `quantum_leap_rule` 형 규칙 기반 보조 모델이며 학습된 적이 없습니다. 물품 학습 경로를 세우면 이 값을 넘는 것은 어렵지 않을 것으로 보이나, 승격 판단은 실측 비교를 거쳐야 합니다.

2026-08-06에 784,266행으로 재학습한 `v_20260806_043408_749`를 운영 쌍대
검증 후 승격했습니다. 승격 후 전체 특징 서빙 측정 3,000건에서 MAE 2.8958,
R2 0.4160이었으며 상세는
[`thng_retraining_20260806.md`](../design/thng_retraining_20260806.md)에 기록했습니다.

---

## 5. 롤백

승격은 직전 서빙본을 `data/model_backups/<모델명>/` 으로 옮긴 뒤 교체합니다. 롤백은 그 백업본을 서빙 자리로 되돌리고, 물러난 현재 서빙본을 백업 자리에 넣습니다.

따라서 **롤백은 되돌릴 수 있습니다.** 잘못 되돌렸으면 같은 명령을 한 번 더 실행하면 제자리입니다. 보관되는 것은 직전 한 세대뿐입니다.

승격 도중 실패하면 자동으로 직전 서빙본이 복원됩니다. 반쯤 쓰인 디렉터리를 남기면 다음 기동에서 모델 로드가 깨지기 때문입니다.

---

## 6. 알림과의 연결

`PROMOTE_CHALLENGER` 판정이 나오면 `src/tasks/notifier.py` 가 웹훅으로 두 버전의 지표와 이 런북의 명령을 함께 보냅니다. 정상 기각은 보내지 않습니다. 상세는 [`docs/design/mlops_notification_20260805.md`](../design/mlops_notification_20260805.md).

`MLOPS_WEBHOOK_URL` 이 비어 있으면 알림은 생략되며, 그때는 `promote_model.py status` 로 직접 확인해야 합니다. 2026-08-06 기준 Slack 웹훅이 설정돼 실환경 수신까지 확인된 상태입니다.

---

## 7. 검증

`tests/test_promotion_cli.py` 가 다음을 고정합니다.

| 대상 | 검증 |
| --- | --- |
| `--apply` 없는 승격 | 서빙 디렉터리가 생기지 않을 것 |
| 조건 위반 | 예행에서 사유를 출력하고 종료 코드 1 |
| 승격 -> 롤백 | 직전 버전으로 복원될 것 |
| 롤백 두 번 | 제자리로 돌아올 것 |
| 백업 없음 | 명확한 사유와 함께 실패할 것 |
| 분위 아티팩트 | `model_q*.bin` 이 함께 복사될 것 |

---

## 8. 자동 승격·복구 엔진 (2026-12-22)

엔진은 `src/ml/auto_promotion.py`, CLI 는 `scripts/ml_auto_promote.py` 입니다. 쌍대 비교 통계의 순수 계산부는 `src/ml/paired_evaluation.py` 로 옮겼고 `scripts/compare_servc_models_paired.py` 가 같은 구현을 호출합니다. 스케줄 연결은 후속 과업이며, 활성화 여부는 후속 과업에서 `ML_AUTO_PROMOTION_ENABLED` 설정으로 연결합니다. **엔진 모듈은 환경변수를 읽지 않습니다.**

### 8.1 명령

| 목적 | 명령 |
| --- | --- |
| 매일 워커 작업 | `ML_AUTO_PROMOTION_ENABLED=true` 일 때 worker 가 05:30 KST 자동 실행(기본 false) |
| 예행(기본, 아무 파일도 쓰지 않음) | `uv run python scripts/ml_auto_promote.py` |
| 실제 실행 | `uv run python scripts/ml_auto_promote.py --apply --enabled` |
| 활성화 스위치 없이 실행 요구 | `--apply` 만 넘기면 종료 코드 2 로 거부되고 아무것도 쓰지 않음 |
| 기준값 조정 | `--min-eval-samples`, `--min-industry-samples`, `--t-threshold`, `--max-samples`, `--post-promotion-min-samples`, `--max-asof-exclusion-ratio` |

### 8.2 승격 기준

모두 만족해야 승격하며, 하나라도 미달하면 승격하지 않습니다. 이름 있는 상수로 고정했습니다.

| 기준 | 상수 | 기본값 |
| --- | --- | ---: |
| 전체 평가 표본 최소 | `MIN_EVAL_SAMPLES` | 1,000 |
| 4개 업종 합산 표본 최소 | `MIN_INDUSTRY_SAMPLES` | 100 |
| 쌍대 t 임계값 | `PAIRED_T_THRESHOLD` | 2.0 |
| 판정 전 제외 비율 상한 | `MAX_PRE_PROMOTION_EXCLUSION_RATIO` | 0.01 |
| 기준일 이력 제외 비율 상한 | `MAX_ASOF_EXCLUSION_RATIO` | 0.1 |
| 사후 감시 최소 표본 | `POST_PROMOTION_MIN_SAMPLES` | 200 |
| 사후 감시 새 모델 단독 실패 및 공통 실패 비율 상한 | `MAX_POST_PROMOTION_UNIQUE_FAILURE_RATIO` | 0.01 |
| 스모크 표본 수 | `SMOKE_TEST_SAMPLES` | 20 |

표본은 용역 전체에서 `BidResult.rl_openg_dt` 가 후보와 서빙 모델의 `trained_at` 보다 모두 뒤인 최근 낙찰을 수집합니다(4개 업종 표시를 붙이며, 상한을 넘으면 4개 업종 표본을 모두 남기고 나머지를 고정 시드로 추출). 재학습 직후처럼 최신 후보의 미학습 표본이 부족하면 되돌린 버전을 제외한 후보 중 미학습 표본이 최소 건수를 채운 가장 최근 후보를 평가하며, 건너뛴 후보와 사유를 `skipped_candidates` 와 감사 로그에 기록합니다. `trained_at` 은 UTC, `rl_openg_dt` 는 KST 무시간대 값이므로 UTC 기준 시각을 KST 로 변환해 비교합니다. 후보는 최소 표본에 이를 때까지 판정 보류(`held`)이며, 보류는 판정 파일을 쓰지 않습니다.

주 판정은 다음을 모두 만족해야 `approved` 입니다.

1. 용역 전체 미학습 낙찰 최소 1,000건에서 전체 절대오차 평균 차이(`challenger - base`)가 0 미만이고 쌍대 t 통계량 절댓값이 2.0 초과
2. 제곱오차가 유의하게 나빠지지 않음(양의 차이, 절댓값 t > 2.0 이면 기각)
3. 4개 업종(파견, 경비, 위생관리, 유료직업소개) 합산 표본이 100건 이상이고 합산 절대오차가 나빠지지 않음. 100건 이상 모인 업종은 업종별로도 유의하게 나빠지지 않아야 하며, 100건 미만 업종은 수치와 건수만 기록하고 보류 사유로 쓰지 않음
4. 기존 `src/ml/promotion.py::check_promotion_criteria` 통과

업종 판별은 `BID_INDUSTRY_GROUPS` 와 `license_match_clause` 를 재사용합니다. 표본을 고를 때 운영과 같은 판정 함수(`prediction_not_applicable`, 재분류 결과 포함)로 예측 비적용 공고(예: 규격가격동시입찰)를 먼저 제외하고 `not_applicable_excluded_count`, `not_applicable_exclusion_reasons`, `not_applicable_exclusion_ratio` 로 남깁니다. 그 뒤 실제 API 오류와 출처 제외 비율이 1% 이하이면 제외 건수를 기록하고 판정하며, 1%를 넘으면 판정 불가(`held`)입니다. 제외 비율 계산은 `excluded_count`, `exclusion_ratio` 로 남깁니다.

### 8.3 기준일 기관 이력 주입과 이중 판정

운영 예측의 `InstitutionWinRateStat` 사전집계 표는 평가 시점 이후 낙찰까지 반영하는 현재 스냅샷입니다. 과거 공고를 평가할 때 그대로 읽으면 평가 시점 뒤 정보가 섞입니다. 그래서 주 판정은 각 공고의 개찰일(`openg_dt`) 기준으로 `scripts/eval_servc_asof.py::asof_history` 를 재사용해 계산한 기관 이력(`inst_hist_rate`, `inst_sample_cnt`)과 같은 기준일의 지수감쇠 값(`inst_ewm_rate`, `calculate_institution_win_rate_training_parity`)만 `build_feature_dict` 입력 전에 주입합니다. 실제 재집계나 DB 쓰기는 하지 않습니다.

기준일 이력을 계산하지 못한 표본은 현재 집계 표 값으로 대체하지 않고 제외하며 `asof_excluded_count`, `asof_exclusion_ratio`, `asof_exclusion_reasons` 로 남깁니다. 제외 비율이 `MAX_ASOF_EXCLUSION_RATIO` 를 넘으면 판정 불가(`held`)로 승격하지 않습니다.

보조 판정은 현재 집계 표를 그대로 읽는 운영 경로로도 한 번 비교해, 도전 모델이 유의하게 나쁘면 승격하지 않습니다. 두 판정 값은 모두 `paired_verdict.json` 의 `judgment.primary`, `judgment.secondary` 와 감사 로그에 기록됩니다.

### 8.4 판정 기록과 감사 로그

- 기존 `paired_verdict.json` 이 있으면 생성 시점의 체크섬과 현재 아티팩트 체크섬을 비교하며, 불일치하면 덮어쓰지 않고 보류합니다. `rejected` 판정은 어떤 경로로도 덮어쓰거나 우회하지 않습니다.
- 매일 작업은 현재 모델이 낫다는 정상 판정을 `kept_current`(원래 엔진 상태는 `engine_status`)로 바꿔 성공 이력과 "현재 모델 유지" 알림으로 남깁니다. 같은 후보를 이미 거부했으면 다시 알리지 않습니다. 승격 실행 자체가 실패한 `promotion_failed` 만 실패로 남습니다.
- 판정이 처음 나면 `promotion.write_paired_verdict` 로 기록하고, `promotion.promote(..., force=False)`, `promotion.rollback`, `promotion.check_promotion_criteria` 를 그대로 호출합니다.
- 모든 판정·승격·스모크 검사·되돌리기·실패는 `data/promotion_audit.log` 의 기존 JSON Lines 형식에 append 됩니다(`append_promotion_audit`, `read_promotion_audit`).

### 8.5 자동 복구

1. 승격 직후 `ModelRegistry.load_all_models(force=True)` 로 새 모델을 다시 읽고 운영 예측 API 로 최근 20건(`SMOKE_TEST_SAMPLES`) 스모크 예측을 실행합니다. 로드 실패, 대체 모델 사용, 유효 범위(75~105%) 밖 값, 오류가 있으면 즉시 `rollback` 하되, 직전 백업 모델도 같은 공고에서 실패한 경우는 새 모델 실패로 세지 않습니다.
2. 이후 실행에서는 서빙 메타데이터의 `promoted_at` 이후 개찰 표본으로 직전 백업 모델과 현재 서빙 모델을 쌍대 비교합니다. 먼저 운영 판정 함수로 예측 비적용 표본을 제외하고 건수·사유를 지표에 남깁니다. 최소 표본 200건 전에는 `pending` 으로 두고, 남은 두 모델 공통 오류는 후보 판정과 같은 1% 이하면 집계에서 빼고 계속 판정하며 1%를 넘으면 `pending` 으로 처리합니다. 새 모델에서만 발생한 실패가 표본의 1%를 넘을 때만 `rollback` 하며, 그 밖에는 유의하게 나빠질 때 `rollback` 합니다.
3. 되돌린 버전은 감사 로그의 `rolled_back` 기록으로 차단되어 다시 자동 승격하지 않습니다.
4. `rollback` 자체가 실패하면 `status=rollback_failed` 와 `alert`(원인, 버전, `needs_attention=true`)를 돌려주고 실패로 끝냅니다.

### 8.6 운영 확인 사항

| 질문 | 판단 |
| --- | --- |
| 실행 중 앱이 재시작 없이 새 세대를 읽는가 | 읽는다. `resolve_serving_tree` 는 Git 이 무시하는 `LIVE.local` 을 먼저 읽고 없거나 깨졌으면 경고 뒤 추적 `LIVE` 로 폴백합니다. `ModelRegistry._sync_registry` 는 포인터 파일 stat 시그니처가 바뀌면 `load_all_models` 로 모든 모델을 새로 올려 원자적으로 교체하고, 하나라도 실패하면 기존 모델을 유지하며 경고를 남깁니다 |
| 승격이 git 추적 파일을 바꾸는가 | 바꾸지 않는다. 승격·복구는 `LIVE.local` 에만 쓰고 새 세대 폴더는 `.gitignore` 대상입니다. 세대 정리는 자동 승격 표식(`.auto_promoted`)이 있는 세대만 지우며 Git 추적 세대와 현재·직전 세대는 보존합니다 |
| 컨테이너에 `.git` 이 없어도 판정이 도는가 | 돈다. 감사 기록의 코드 커밋은 `unknown` 으로 남고 판정·승격·알림은 계속 진행합니다 |
| 기본 설정에서 파일을 쓰는가 | 쓰지 않는다. `ML_AUTO_PROMOTION_ENABLED` 기본값은 `false` 이며 꺼져 있으면 워커가 엔진을 호출하지 않고 `skipped(disabled)` 로 기록합니다 |

### 8.7 시험

`tests/test_ml_auto_promotion_20261222.py` 가 기준 통과 승격, 표본·4개 업종 합산 부족 보류, 100건 미만 업종 기록 전용, 제곱오차·업종 악화 기각, 기준일 이력의 동일 시각·이후 낙찰 제외, 제외 비율 상한, 보조 운영 경로 악화 차단, 기존 게이트 실패, 기존 판정 보존·체크섬 불일치, 예행 무변경, 활성화 거부, 스모크 실패 롤백, 롤백 실패 알림, 사후 악화 롤백과 재승격 차단, 최신 표본 부족 시 이전 후보 평가, 2건 표본 보류, 공통 오류 비율 상한 보류, 레거시 비교 스크립트 재수출을 검증합니다. `tests/test_ml_auto_promotion_wiring_20261223.py` 가 기본 꺼짐 무변경, 일일 크론 등록, 로컬 포인터 우선·폴백, Git 추적 파일 불변, 자동 세대만 정리, 앱 재로드·실패 유지, 예측 비적용 표본 제외와 경고/지표, 사후 감시 공통 실패 1% 규칙을 검증합니다.

### 8.8 특징 누출 점검 근거

| 특징 경로 | 코드 확인 | 판정 |
| --- | --- | --- |
| 재발주 이력 | `src/ml/repeat_history.py::lookup_repeat_history` 가 `t < reference_ts` 만 반영 | 안전 |
| 기관 이력 폴백 | `src/ml/institution_history.py::calculate_institution_win_rate` 가 `rl_openg_dt < reference_date` 만 집계 | 안전 |
| 기관 이력 집계 표 | `lookup_institution_stats` 가 `InstitutionWinRateStat` 현재 집계를 기준일 필터 없이 반환 | 과거 공고 평가에 미래 정보 누출. 자동 승격 주 판정은 8.3 의 기준일 주입으로 차단하고 보조 판정에만 운영 표를 씀 |
| 공고 특징 | `src/ml/features.py` 가 `openg_dt`/`bid_clse_dt`/`bid_ntce_dt` 기준으로 계산 | 안전 |
