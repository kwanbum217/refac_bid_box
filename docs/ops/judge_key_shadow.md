# 적격심사 기준표 시험 모드 (judge key shadow)

> **작성일**: 2026-12-24
> **수정일**: 2026-12-25
> **버전**: v1.1.0
> **코드**: `src/app/services/judge/key_shadow.py`, `src/tasks/judge_key_shadow.py`, `src/tasks/judge_daily_task.py`, `scripts/judge_key_shadow_eval.py`
> **측정 기록**: `docs/analysis/judge_key_shadow_20261224.md`

적격심사로 판정됐지만 계산 기준표(`rule_key`)가 비어 낙찰하한율을 계산할 수 없는
4개 업종 공고를 매일 자동으로 모아, **이미 등록된 기준표 가운데 하나를 AI 투표로
고르게 하고 결과를 시험 기록으로만 남깁니다.** 화면·예측·운영 DB 는 바뀌지
않습니다. 배정 결과를 실제 판정 키로 쓰는 일은 이 문서 범위 밖이며, 별도 승격
과제로 다룹니다.

---

## 1. 왜 필요한가

`judge_daily` 는 판정 결과가 `undetermined` 인 공고만 `judge_llm_review` 로 다시
모읍니다. `qualification` 인데 `rule_key` 가 빈 공고는 어느 자동 고리도 집지
않아 사람이 하나씩 조사해 왔습니다. 이 시험 모드는 그 구멍을 메우되, 운영 판정을
흔들지 않도록 **읽기 전용 + 기록 전용**으로만 돕니다.

---

## 2. 도는 자리

```mermaid
flowchart LR
    A[judge_daily 판정·적재] --> B[키 커버리지 이력]
    B --> C{이 시험 단계}
    C -->|비활성| D[종료]
    C -->|활성| E[모집단 조회<br/>qualification + rule_key 없음]
    E --> F[텍스트 저장소에서 원문 읽기]
    F --> G[선택지 기계 축소]
    G --> H[두 AI 투표]
    H --> I[규칙·근거 검사]
    I --> J[배정 후보 / 사람 확인 필요]
    J --> K[data/judge_key_shadow 기록]
    K --> L[하루 한 번 알림]
```

| 항목 | 값 | 위치 |
| --- | --- | --- |
| 실행 시점 | `judge_daily` 판정·적재·커버리지 기록 **뒤** | `src/tasks/judge_daily_task.py` `_run_key_shadow_step` |
| 기본 상태 | 활성(사용자 결정 2026-12-24), 끄려면 false | `JUDGE_KEY_SHADOW_ENABLED=true` |
| 회차 상한 | 새로 묻는 공고 40건 | `JUDGE_KEY_SHADOW_MAX_NOTICES` |
| 회차 시간 예산 | 600초 | `JUDGE_KEY_SHADOW_TIME_BUDGET_SECONDS` |
| 일일 판정 대기 한도 | 900초 | `JUDGE_KEY_SHADOW_TIMEOUT_SECONDS` |
| 기록 위치 | `data/judge_key_shadow/` (커밋 제외) | `JUDGE_KEY_SHADOW_DIR` |

시험 단계의 예외·시간 초과·키 없음은 `judge_daily` 의 `status`·건수·알림을
바꾸지 않습니다. 결과 요약은 `judge_daily` 반환값의 `key_shadow` 키에만 붙습니다.

---

## 3. 모집단

- 정본은 `scripts/reclass_batch.py` 의 `iter_core4_candidates`(낙030001 또는
  낙찰방법명 적격심사)와 `iter_core4_extra_candidates`(낙030022·낙030004)입니다.
  모집단을 새로 정의하지 않습니다.
- 그 최신 차수 가운데 **현행 `RULE_VERSION` 판정 행이 `qualification` 이고
  `rule_key` 가 빈** 공고만 대상입니다.
- `config/core4_coverage_exclusions.yaml` 의 제외 공고는 뺍니다.
- 빈 키 행 전체(r23 기준 약 7,000건)에서 시작해 공고명·면허제한으로 4개 업종을
  먼저 거른 뒤 원문 필드를 읽습니다(`core4_targets`). 판정 함수는 위 두 함수가 쓰는
  것과 같습니다. 모집단에는 건수 상한을 두지 않고, 회차 상한은 AI 호출에만 겁니다.
- 처리 순서는 한 번도 묻지 않은 공고(최신순) 다음에 물은 지 오래된 공고입니다.

---

## 4. 선택지 축소 (기계)

AI 에 "등록된 규칙 전체" 를 주지 않습니다. 다음 순서로 좁힙니다.

| 축 | 방법 |
| --- | --- |
| 시·도 | 원문이 인용한 기준 이름의 시·도, 기관명·공고명의 시·도, 발주기관 소재지(`g2b_demand_institutions.rgn_nm`), 시·군 이름을 모두 모읍니다. 두 지역이 잡히면 둘 다 넣습니다. 지역을 못 찾으면 시·도 축을 열지 않고 `region_unknown` 을 남깁니다. 다만 원문이 조달청 기준만 인용하면 이 사유로 막지 않습니다. |
| 공고일 판 | 조달청 별표는 `_rules_for_announcement_date(공고일)` 이 고른 **한 개정 판**만 씁니다. 지난 고시 별표가 같은 목록에 나란히 놓이지 않습니다. |
| 업종 | 기술용역 축(조달청 기술용역·행안부 예규)은 공고명·업종이 기술용역 계열을 가리킬 때만 넣습니다. |
| 계산 가능성 | `_local_rule_for_reclass_key`·`_pps_rule_for_reclass_key`·`_pps_tech_rule_for_reclass_key`·`_mois_tech_rule_for_reclass_key` 가 그 공고일·추정가격에서 실제 규칙을 돌려주는 키만 남깁니다. |
| 상한 | 후보가 28개를 넘으면 정렬 순서대로 자르고 `options_truncated` 를 남깁니다. |
| 길이 | 지시문까지 3,200자 이내입니다. 선택지에는 출처 전문 대신 별표 번호와 시행일만 적고, 후보 문단은 기준 이름 주변 600자 이내로 최대 8개를 담습니다. 로컬 `gemma4:e2b` 의 문맥이 4,096 토큰이라서이며 `num_ctx` 는 바꾸지 않습니다. |

### 4.1 같은 지역·기관 안의 좁히기

일반·단순노무처럼 같은 지역에 별표가 여럿이면 판정 엔진의 조건으로 먼저 좁힙니다.

| 순서 | 조건 | 결과 |
| --- | --- | --- |
| 1 | 낙찰방법명 표기(`resolve_local_service_type`) | 그 세부유형 별표만 남김 |
| 2 | 원문이 시·도 기준 이름 뒤에 인용한 별표 번호 하나 | 그 별표만 남김 |
| 3 | 조달분류 표기 | 그 세부유형 별표만 남김 |
| 4 | 셋 다 없고 단순노무 별표가 없는 지역 | 일반 별표만 배정 가능 |

하나로 좁히지 못하면 선택지는 남기되 배정하지 않습니다(`service_type_ambiguous`).
부산·충북처럼 별표 1 하나에 일반과 단순노무가 함께 있는 지역은 별표 번호만으로는
가르지 못합니다.

- **판본**: 엔진이 문서 인용·공고일로 다른 판을 고르는 키는 배정하지 않습니다
  (`edition_conflict`).
- **기관 자체 기준**: 발주기관에 등록된 `SERVC_INST_*` 는 공고일 판과 가격 구간을
  통과하면 선택지에 넣고, 다른 기준은 배정하지 않습니다(`institution_rule_exists`).
  넣을 판이 없으면 아무것도 배정하지 않습니다(`institution_rule_unavailable`). 조달청
  대행 공고는 엔진과 같이 기관 기준을 뺍니다.

선택지 마지막에는 항상 **"해당 기준표 없음"**(`none`)을 넣습니다. AI 가 근거를
찾지 못하면 이 선택지를 고르도록 프롬프트에 적습니다.

---

## 5. 투표와 검증

| 투표자 | 호출 | 특징 |
| --- | --- | --- |
| `jev` | TypeSafe Jev `jev-1.14.0` (`/v1/systemone`, `TYPESAFE_API_KEY`) | 선택지별 확률을 돌려줍니다. 입력 토큰 단가로 비용을 셉니다. |
| 그 밖의 이름 | `src/rag/llm.py` 의 `build_backend(이름)` | Ollama 는 `generate_structured`(스키마 고정, 온도 0)로 답합니다. |

투표 AI 목록은 `JUDGE_KEY_SHADOW_VOTERS` 로 바꿉니다. `build_backend` 규약을
그대로 쓰므로 나중에 공급자를 갈아 끼울 때 이 모듈을 고치지 않습니다. 요청한 이름과
다른 백엔드가 만들어지면(지원하지 않는 이름, Ollama 중단 시 Gemini 폴백) 무응답으로
처리하고, 실제 백엔드와 모델이 같은 표는 하나로 셉니다.

**배정 후보가 되는 조건(모두 만족):**

1. 응답한 AI 가 둘 이상이고 모두 같은 선택지를 골랐다.
2. 고른 선택지가 "해당 기준표 없음" 이 아니다.
3. 각 AI 가 든 근거 문단이 **원문에 글자 그대로** 있다.
4. 근거 문단이 적격심사·기준표·배점표 낱말을 담고, 시·도 기준은 시·도 이름(발주기관명
   속 이름은 제외), 기관 기준은 기관 이름, 조달청·행정안전부 별표는 그 기준 이름이나
   별표 번호·이름을 함께 담는다.
5. 규칙 검사를 통과한다: 조회 함수가 규칙을 돌려주고, 공고일 판과 가격 구간이
   맞고, 공고에 적힌 낙찰하한율과 모순되지 않는다.

6. 위 4.1 의 차단 사유가 없다.
7. Jev 확신도가 `JUDGE_KEY_SHADOW_MIN_CONFIDENCE`(0.90) 이상이다. 확신도가 없으면
   미달입니다(`low_confidence`). 확신도를 내지 않는 투표자만 구성하면 배정 후보가
   나오지 않습니다.

하나라도 어긋나면 **사람 확인 필요**로 내려가며 이유 코드를 함께 남깁니다.

### 5.1 사유 코드

| 코드 | 뜻 |
| --- | --- |
| `text_missing` | 공고 원문 텍스트를 찾지 못함 |
| `region_unknown` | 발주기관 지역을 알아내지 못함 |
| `no_option` | 계산 가능한 등록 기준표가 없음 |
| `options_truncated` | 선택지 상한으로 일부를 잘랐음 |
| `voter_unavailable` | AI 하나가 응답하지 않음(다음 회차 재시도) |
| `input_too_long` | 입력이 AI 의 문맥 길이를 넘음 |
| `voters_answered_lt_2` | 응답한 AI 가 둘 미만 |
| `voter_disagreement` | AI 들의 답이 다름 |
| `no_standard_selected` | AI 가 "해당 기준표 없음" 을 고름 |
| `option_out_of_range` | 선택지 밖 답(버림) |
| `evidence_missing` | 근거 문단을 고르지 않음 |
| `evidence_not_in_source` | 근거가 원문에 글자 그대로 없음 |
| `evidence_weak` | 근거가 기준표 문구를 뒷받침하지 않음 |
| `not_computable` | 고른 키를 이 공고일·추정가격에서 계산할 수 없음 |
| `price_out_of_band` | 추정가격이 규칙의 구간 밖 |
| `regime_mismatch` | 규칙 시행일과 공고일 불일치 |
| `lwlt_mismatch` | 공고의 낙찰하한율과 규칙의 하한율 불일치 |
| `low_confidence` | Jev 확신도가 하한 미만이거나 없음 |
| `service_type_ambiguous` | 같은 지역·기관 안의 별표를 가르지 못함 |
| `edition_conflict` | 엔진의 판본 선택과 공고일 판이 다름 |
| `institution_rule_exists` | 발주기관 자체 기준이 있는데 다른 기준을 고름 |
| `institution_rule_unavailable` | 자체 기준이 있지만 선택지에 넣을 수 없음 |
| `option_filtered` | 재분류(`--replay`)에서 고른 키가 선택지에 없음 |
| `internal_error` | 처리 중 오류 |

---

## 6. 남기는 파일

| 파일 | 내용 |
| --- | --- |
| `records_YYYYMMDD.jsonl` | 공고별 한 줄: 공고 정보, 선택지, 문단 번호와 본문, 공고 하한율, 투표(확률·지연), 근거 문단, 규칙 검사, 분류, 비용 |
| `needs_human.jsonl` | 사람 확인 필요 목록(공고·사유 코드·사유 문장) |
| `ask_cache.json` | 같은 질문 재호출 방지 캐시. 키는 프롬프트 버전·규칙 버전·투표자·공고 요약·선택지·후보 문단의 해시. 응답하지 못한 AI 가 있는 회차는 저장하지 않음 |
| `state.json` | 마지막 회차 요약, 알림 날짜, 알린 공고(`notified_keys`). 알리지 못한 확인 필요 공고는 다음 알림에 묶습니다 |
| `attempts.json` | 공고별로 마지막으로 AI 에 물은 시각(처리 순서) |
| `eval_*.json` | 정확도 측정 결과(`scripts/judge_key_shadow_eval.py`), 추정 3건 답 포함 |
| `set_a.lock.json` | 고정한 세트 A 분할(조정 50 / 최종 100) |
| `measurements.jsonl` | 측정 이력(프롬프트 버전, 세트 이름) |

기록에는 API 키·비밀값을 넣지 않습니다. 투표자 예외는 예외 이름만 남기고
메시지는 버립니다.

---

## 7. 설정

| 변수 | 기본값 | 뜻 |
| --- | --- | --- |
| `JUDGE_KEY_SHADOW_ENABLED` | `true` | 시험 단계 활성화(끄려면 false) |
| `JUDGE_KEY_SHADOW_VOTERS` | `jev,ollama` | 투표자 목록 |
| `JUDGE_KEY_SHADOW_MAX_NOTICES` | `40` | 회차당 새로 묻는 공고 수 |
| `JUDGE_KEY_SHADOW_MIN_CONFIDENCE` | `0.90` | 배정 후보에 필요한 Jev 확신도 하한 |
| `JUDGE_KEY_SHADOW_TIME_BUDGET_SECONDS` | `600` | 회차 시간 예산 |
| `JUDGE_KEY_SHADOW_TIMEOUT_SECONDS` | `900` | 시험 단계를 기다리는 상한 |
| `JUDGE_KEY_SHADOW_DIR` | `data/judge_key_shadow` | 기록 위치 |
| `TYPESAFE_API_KEY` | (빈 값) | Jev 투표자 키 |

위 `JUDGE_KEY_SHADOW_*` 7개는 `Settings` 필드(`src/app/core/config.py`)이고 명세는
[`environment_variables.md`](environment_variables.md) 에 있습니다. 두 compose 의 app 과
worker 가 같은 키를 넘깁니다. `JUDGE_KEY_SHADOW_ENABLED` 기본값은 개발 compose 와 코드가
`true`, 운영 compose 가 `false` 입니다(운영에는 Ollama 가 없고 AI 목록이 정해지지 않음).
`TYPESAFE_API_KEY` 는 worker 에만 넘깁니다.

---

## 8. 실행과 측정

```bash
# 세트 A 분할 고정(처음 한 번) 뒤 조정용 50건만 측정. 고정한 분할은 다시 뽑지 않고,
# 최종 100건(--final)은 한 번 측정하면 다시 실행되지 않습니다(종료 코드 2).
uv run python scripts/judge_key_shadow_eval.py --set a --lock-set-a

# AI 를 부르지 않고 표본만 뽑아 고정
uv run python scripts/judge_key_shadow_eval.py --set a --lock-set-a --dry-run

# 세트 A(조정 50 / 최종 100)와 세트 B 정확도 측정
uv run python scripts/judge_key_shadow_eval.py --set both --final

# 기록(eval_*.json, records_*.jsonl)을 AI 호출 없이 지금의 분류 규칙으로 다시 채점
uv run python scripts/judge_key_shadow_eval.py --replay data/judge_key_shadow/eval_<시각>.json

# 특정 투표자 구성으로만 측정
uv run python scripts/judge_key_shadow_eval.py --set b --voters ollama
```

세트 B 22건은 배정 가능 11건, 확인 필요 8건, **추정 3건(채점 제외)** 으로 나뉩니다.
추정 3건은 r23 규칙이 기관·용역 종류만 보고 별표를 추정 배정했고 공고문에 별표 번호가
없는 건이라 정답이 없습니다. 채점 분모에서 빼고 AI 답만 `estimated_answers` 에
남깁니다(자세한 이유는 `docs/analysis/judge_key_shadow_20261224.md` 4.2).

채점은 정답과 선택을 둘 다 `resolve_shadow_rule` 로 푼 `rule_id` 로 비교합니다
(별표 19 는 고시금액 이상이면 별표 20). `assigned_accuracy` 는 배정 후보 가운데 맞은
비율입니다.

측정 도구는 **정답 키를 AI 입력에 넣지 않습니다.** 선택지는 공고 정보만 보고
좁히고, 정답은 채점 단계에서만 씁니다. 세트 B 는 코드에 고정되어 있어 DB 가 바뀌어도
정답이 흔들리지 않습니다. 세트 A 를 고정한 뒤 프롬프트 버전이 바뀌면 측정 기록에
`prompt_changed_after_lock` 을 남깁니다.

네트워크·키가 없는 작업 트리에서는 실제 호출을 하지 않습니다. 측정은 주 저장소의
워커 환경에서 돌립니다.

---

## 9. 한계와 하지 않는 일

- **운영 판정에 쓰지 않습니다.** 이 배정 후보를 `rule_key` 로 적재하는 일은 별도
  승격 과제이며, 이 모듈은 DB 쓰기 코드가 없습니다(시험 `test_shadow_module_never_writes_to_database`).
- 가격 띠 별표(`ATTACH_12~14`)의 적용 여부는 공고문 표기가 정본이라 선택지에서
  가격으로 미리 자르지 않습니다. 대신 최종 규칙 검사에서 낙찰하한율·구간 모순을
  잡습니다.
- 원문에서 기준표 문구를 못 찾는 공고는 계속 사람 확인 필요로 남습니다. 이것이
  정상 동작이며, 커버리지 개선은 첨부 추출 쪽 과제입니다.
- 회차 시간 예산을 넘긴 공고는 다음 회차로 넘어갑니다.
- 시험 단계는 일일 판정의 알림·상태 저장과 잠금 해제 뒤에 돕니다. 잡 제한(3600초)의
  남은 시간이 여유 120초를 빼고 180초 미만이면 `job_time_exhausted` 로 건너뜁니다.


---

## 10. 사람 확인 필요 처리 절차

1. `data/judge_key_shadow/needs_human.jsonl` 에서 `reasons` 를 봅니다. 사유 코드의
   뜻은 5.1 표에 있습니다.
2. `text_missing` 은 원문 추출 문제입니다. 첨부 수집·추출 쪽을 먼저 확인하고, 원문
   확보 뒤 다음 회차를 기다립니다(캐시 키가 원문 해시라 자동으로 다시 묻습니다).
3. `lwlt_mismatch`·`not_computable`·`price_out_of_band`·`regime_mismatch` 는 규칙
   등록부 문제입니다. 해당 공고 원문의 기준표 이름과 하한율을 확인해 규칙 추가·수정
   과제로 넘깁니다.
4. `voter_unavailable` 은 같은 공고가 다음 회차에 자동으로 다시 올라옵니다. 계속
   쌓이면 `TYPESAFE_API_KEY` 와 Ollama 상태를 봅니다.
5. `voter_disagreement`·`evidence_weak` 는 AI 판단이 갈린 경우입니다. 사람이 원문을
   확인해 정답을 확정하고, 필요하면 `scripts/judge_key_shadow_eval.py` 의 세트 B 에
   추가해 다음 측정에 반영합니다.
6. 배정 후보(`records_*.jsonl` 의 `classification=assigned`)는 **아직 운영 키가
   아닙니다.** 실제 `rule_key` 로 쓰는 일은 승격 과제에서 별도로 검증합니다.

---

## 11. 상시 서버로 옮길 때 필요한 것

| 항목 | 내용 |
| --- | --- |
| 프로세스 | worker 컨테이너. Orca·launchd·pi 에 기대지 않고 파이썬과 HTTP 호출만 씁니다. |
| 진입점 | `judge_daily_task` 판정·커버리지 뒤 `_run_key_shadow_step` 이 자동 호출 |
| 환경변수 | 7절 표. `TYPESAFE_API_KEY` 는 worker 서비스에만 |
| 네트워크 | Jev `https://api.type-safe.com`(기본 `JEV_BASE_URL`), 운영 서버에서는 Ollama 대신 API 모델(`JUDGE_KEY_SHADOW_VOTERS=jev,gemini` 등) |
| 저장소 | 공유 텍스트 저장소 읽기 경로와 `data/judge_key_shadow/` 쓰기 경로가 볼륨에 남아야 합니다 |
| 남은 작업 | 2026-12-25 최종 측정 불합격(91.7%, 합격선 98%). 배정 후보는 참고 기록으로만 쓰고, 운영에서 켜기 전에 새 표본 측정과 투표 AI 목록 결정이 필요 |

---

## 12. 시험

```bash
uv run pytest tests/test_judge_key_shadow_20261224.py -q
```

| 시험 | 확인하는 것 |
| --- | --- |
| `test_options_carry_regional_rule_and_none_sentinel` | 지역 별표 포함, "없음" 선택지 마지막 |
| `test_options_drop_other_region_and_uncomputable_keys` | 다른 시·도·계산 불가 키·지난 개정 판 제외 |
| `test_unknown_region_keeps_region_reason` | 지역 미확인 시 시·도 축을 열지 않음 |
| `test_rule_check_flags_lwlt_mismatch` | 하한율 모순 검출 |
| `test_rule_check_rejects_key_from_other_edition` | 계산 불가 키 거부 |
| `test_two_agreeing_voters_with_verbatim_evidence_assign` | 일치·근거·규칙 통과 시 배정 후보 |
| `test_silent_voter_blocks_assignment` | AI 하나 무응답 시 사람 확인 필요 |
| `test_disagreement_blocks_assignment` | 불일치 시 사람 확인 필요 |
| `test_answer_outside_options_is_dropped` | 선택지 밖 답 폐기 |
| `test_evidence_not_in_source_blocks_assignment` | 근거 없는 답 거부 |
| `test_evidence_paragraph_without_standard_wording_is_weak` | 약한 근거 거부 |
| `test_no_standard_answer_never_assigns` | "없음" 답은 배정하지 않음 |
| `test_run_writes_records_and_asks_once` | 기록 형식, 같은 질문 재호출 없음 |
| `test_needs_human_file_keeps_reason` | 사람 확인 목록에 사유 유지 |
| `test_missing_text_marks_needs_human_without_asking` | 원문 없으면 호출 없이 사람 확인 |
| `test_failing_voter_and_loader_do_not_raise` | 투표자·원문 실패 격리 |
| `test_records_never_contain_secret` | 기록에 키 값 없음 |
| `test_shadow_module_never_writes_to_database` | DB 쓰기 코드 없음 |
| `test_voter_prompt_has_no_answer_field` | 프롬프트에 정답 없음 |
| `test_daily_step_runs_by_default_and_can_be_turned_off` | 기본 활성·끄기 스위치, 판정 결과 불변 |
| `test_daily_step_absorbs_shadow_failure` | 시험 단계 실패가 판정을 깨지 않음 |
| `test_daily_step_needs_a_finished_judge_and_coverage_run` | 판정·커버리지 기록이 끝난 회차에만 실행 |
| `test_operating_path_marks_the_run_after_judge_and_coverage` | 운영 경로만 실행 표식을 남김 |
| `test_after_daily_marks_state_when_disabled` | 비활성 시 즉시 종료 |
| `test_shadow_switches_are_settings_fields` | 스위치가 `Settings` 필드, 중복 AI 는 한 표 |
| `test_prod_compose_keeps_shadow_off_and_key_on_worker_only` | 운영 compose 기본 꺼짐, 키는 worker 만 |
| `test_run_cost_is_summed_once_per_notice` | 비용을 공고별 증분으로 합산 |
| `test_silent_voter_is_asked_again_next_run` | 무응답은 저장하지 않고 다시 물음, 확인 필요 줄 중복 없음 |
| `test_cap_counts_only_new_questions` | 상한은 새 질문에만 적용 |
| `test_eval_final_set_runs_only_once` | 세트 A 최종 측정은 한 번 |
| `test_reason_codes_have_korean_text` | 사유 코드에 한국어 문장 |
| `test_eval_set_b_matches_hand_verified_22` | 세트 B 22건(배정 11 + 확인 필요 8 + 추정 3) 고정 |
| `test_eval_estimated_entries_are_excluded_from_scoring` | 추정 3건 채점 제외, 답만 기록 |
| `test_eval_stratified_sample_covers_rules_and_institutions` | 세트 A 층화 표본 |
| `test_eval_option_building_ignores_gold` | 선택지 축소에 정답 미사용 |
