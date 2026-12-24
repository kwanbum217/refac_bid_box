# 적격심사 기준표 시험 모드 도입과 측정 계획

> **작성일**: 2026-12-24
> **수정일**: 2026-12-24
> **버전**: v1.0.0
> **코드**: `src/app/services/judge/key_shadow.py`, `src/tasks/judge_key_shadow.py`, `scripts/judge_key_shadow_eval.py`
> **운영 문서**: `docs/ops/judge_key_shadow.md`

---

## 1. 문제

4개 업종(파견·경비·위생관리·유료직업소개) 낙찰하한율 계산은 `rule_key` 가 있어야
가능합니다. 2026-01-01 이후 최신 차수 650건 가운데 495건이 적격심사였고, 그중
2건이 기준표를 끝내 못 받았습니다. 이 2건은 자동 고리 어디에도 걸리지 않습니다.

| 고리 | 모집단 | 이 2건을 집는가 |
| --- | --- | --- |
| `judge_daily` | 최근 3일 새 공고 | 아님(이미 판정됨) |
| `judge_autopilot` 주간 자가 수정 | `judge_llm_review` 의 `undetermined` | 아님(`qualification`) |
| 사람 손 조사 | 전부 | 예 |

즉 `qualification` 인데 키가 빈 상태는 **조용한 사각**입니다. 이 과제는 그 사각을
자동으로 훑되, 운영 판정을 건드리지 않는 시험 단계로 만듭니다.

---

## 2. 이번에 만든 것

| 산출물 | 역할 |
| --- | --- |
| `src/app/services/judge/key_shadow.py` | 선택지 기계 축소, 두 AI 투표, 규칙·근거 검사, 분류, 회차 실행, 기록·캐시 |
| `src/tasks/judge_key_shadow.py` | 텍스트 저장소 읽기, DB 세션, 일일 판정 뒤 진입점, 하루 한 번 알림, 상태 파일 |
| `src/tasks/judge_daily_task.py` | 판정 뒤 `_run_key_shadow_step` 호출(예외·시간 초과 격리) |
| `src/app/services/judge/key_shadow.py` 의 환경변수 6개 | `JUDGE_KEY_SHADOW_*` 설정(설정 정본은 코드, 문서는 운영 문서 7절) |
| `scripts/judge_key_shadow_eval.py` | 정답 세트 A(조정 50 / 최종 100)·B(22) 정확도 측정 |
| `tests/test_judge_key_shadow_20261224.py` | 27개 시험 |
| `docker-compose.yml`, `.env.example`, `.gitignore` | 워커에 `TYPESAFE_API_KEY` 전달, 설정 안내, 런타임 산출물 제외 |

운영 DB·화면·예측 경로는 바꾸지 않았습니다. `key_shadow` 모듈에는 DB 쓰기 코드가
없고, 시험이 그 사실을 고정합니다.

---

## 3. 채택한 설계와 이유

1. **읽기 전용 + 기록 전용.** 배정 후보를 곧바로 `rule_key` 로 적재하면 판정·예측이
   조용히 바뀝니다. 이번 단계는 후보와 사유만 남기고, 승격은 별도 판단으로 둡니다.
2. **선택지는 기계로 좁힌다.** AI 에 등록 규칙 전체(수백 개)를 주면 고르지 못하고,
   정답을 프롬프트에 넣으면 측정이 무의미해집니다. 지역·공고일 판·업종·계산
   가능성으로 좁히고 정답은 채점에만 씁니다.
3. **두 AI 합의 + 근거 원문 일치 + 규칙 검사.** 한 AI 만 쓰면 확률이 높아도 틀리는
   경우를 거르지 못합니다. 세 조건을 모두 요구하고, 하나라도 어긋나면 사람 확인
   필요로 내립니다.
4. **일일 판정을 깨지 않는다.** 시험 단계는 시간 예산(600초)과 대기 상한(900초)을
   두고, 예외는 전부 흡수합니다. 키가 없으면 그 투표자는 `missing_api_key` 실패
   투표가 되어 사람 확인 필요로 내려갑니다.
5. **같은 질문은 다시 하지 않는다.** 캐시 키에 프롬프트·규칙 버전과 후보 문단
   해시를 넣어, 원문·규칙이 그대로면 재호출하지 않습니다.

---

## 4. 합격 기준 (사용자 결정 2026-12-24)

| 기준 | 값 | 판정 방법 |
| --- | --- | --- |
| 배정 후보 정확도 | 세트 A 최종 100건에서 **98% 이상** | `--set a --final` 의 `accuracy` |
| 세트 B 오배정 | 확인 필요 **8건**에 **잘못 배정 0건** | `--set b` 의 `false_assign`·`wrong_assignments` |
| 세트 B 추정 3건 | 채점 제외, AI 답만 기록 | `estimated_answers` |
| 정답이 선택지에 있음 | 세트 A 최종 100건 **95% 이상** | `gold_in_options_rate` |
| 화면·예측·운영 DB 무변경 | 시험 + 코드 검사 | `test_shadow_module_never_writes_to_database`, 변경 파일 목록 |
| 일일 판정 영향 | 판정 결과·소요 불변 | `test_daily_step_absorbs_shadow_failure` |
| 비밀값 노출 | 기록·로그에 없음 | `test_records_never_contain_secret` |

기준을 결과에 맞춰 바꾸지 않습니다. 못 미치면 수치를 그대로 적습니다.

## 4.1 정답 세트

- **세트 A(150건)** = 조정용 50건 + 최종 측정용 100건. 현행 규칙으로 `rule_key` 가
  정해진 판정 행에서 (기준표, 기관) 층화 표본을 뽑고, 분할은 처음 한 번
  `data/judge_key_shadow/set_a.lock.json` 에 굳힙니다. 최종 100건은 `--final` 로
  한 번만 씁니다. **세트 A 정답은 규칙이 만든 것**이라 사람이 확인한 정답이
  아니며, 규칙이 틀린 공고에서는 정답도 틀릴 수 있습니다.
- **세트 B(22건)** = 사람이 원문을 조사해 확정한 정답입니다. 2026-12-24 코디네이터
  정정으로 세 갈래로 나눴습니다.
  - **배정 가능 11건**: R26BK01311488·R26BK01293386·R26BK01339539
    (`SERVC_QUAL_PRE_20250901_ATTACH_01`), R26BK01619052·R26BK01659497
    (`SERVC_QUAL_POST_20260526_ATTACH_19`), R26BK01268757
    (`SERVC_LOCAL_SEOUL_20240812_ATTACH_01`), R26BK01816486
    (`SERVC_LOCAL_JNGJ_20260716_ATTACH_01`), R26BK01879162
    (`SERVC_LOCAL_CB_20231020_ATTACH_01`), R26BK01907765·R26BK01916466·R26BK01823373
    (`SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01`).
  - **확인 필요 8건**: R26BK01395091·R26BK01395099·R26BK01296892·R26BK01402792·
    R26BK01396247·R26BK01378902(근거 부족), R26BK01719384(기준 이름 없음),
    R26BK01892432(등록 규칙과 하한율 불일치).
  - **추정 3건(채점 제외)**: R26BK01304229·R26BK01396197·R26BK01378792. r23 규칙
    (`inferred_pps_facility_rate`, `docs/analysis/key29_fix_a_20261224.md` 1.4)이
    `SERVC_QUAL_PRE_20250901_ATTACH_01` 로 **추정** 배정했을 뿐 공고문에 별표 번호가
    없어 정답도 오답도 아닙니다. 채점 분모에서 빼고 AI 가 고른 답과 사유만
    `estimated_answers` 에 남겨, 나중에 사람이 확인할 근거로 씁니다.
  이 목록은 코드(`scripts/judge_key_shadow_eval.py` 의 `SET_B`)에 고정되어 있습니다.

### 4.2 왜 추정 3건을 채점에서 뺐는가

세트 B 를 처음 만들 때 이 3건은 "기준 이름 없음" 쪽(사람 확인 필요)에 넣었습니다.
그 뒤 r23 규칙이 기관·용역 종류만 보고 `SERVC_QUAL_PRE_20250901_ATTACH_01` 를 추정
배정했는데, 공고문에는 별표 번호가 없어 **사람이 확인한 정답이 아닙니다.** 이걸
정답으로 채점하면 규칙의 추정을 정답으로 굳히는 자기충족이 되고, 오답으로 채점하면
규칙이 맞았을 수도 있는 건을 틀렸다고 세게 됩니다. 그래서 정답을 비우고(`gold: null`)
채점에서 제외하되 AI 답은 버리지 않고 따로 남깁니다. 확인 필요 8건 기준의
"오배정 0건" 합격 기준은 그대로 유지됩니다.

## 5. 측정 상태

| 항목 | 상태 | 비고 |
| --- | --- | --- |
| 코드·시험 | 완료 | `tests/test_judge_key_shadow_20261224.py` 27개 통과 |
| 세트 A 분할 고정 | **대기** | 주 저장소에서 `--set a` 1회(운영 DB 읽기) |
| 세트 A·B 정확도 | **대기** | Jev 키(`TYPESAFE_API_KEY`)와 Ollama(`gemma4:e2b`) 필요 |
| 일일 판정 회차 실측 | **대기** | 기본 활성이므로 다음 `judge_daily` 회차에서 자동 실행 |

이 작업 트리에는 운영 DB 와 Jev 키가 없어 실제 호출 측정을 하지 않았습니다.
측정 도구와 고정 절차는 위 2·3절대로 준비되어 있고, 주 저장소에서 아래 두 줄로
끝납니다.

```bash
uv run python scripts/judge_key_shadow_eval.py --set b
uv run python scripts/judge_key_shadow_eval.py --set both --final
```

세트 B 결과는 채점 19건(배정 가능 11 · 확인 필요 8)과 추정 3건을 나눠서 읽습니다.
정확도·오배정은 19건 기준이고, 추정 3건은 `estimated_answers` 에 AI 답만 남습니다.

측정 결과는 `data/judge_key_shadow/eval_*.json` 에 남고, 요약을 이 문서 5절 표에
덧붙입니다(측정 전에는 값을 적지 않습니다).

---

## 6. 기각한 대안

| 대안 | 기각 이유 |
| --- | --- |
| AI 한 곳만 쓰기 | 확률이 높아도 틀린 근거를 거르지 못함 |
| 선택지에 등록 규칙 전체 넣기 | 수백 개 중 고르기 어렵고 비용·지연이 커짐 |
| 정답 키를 프롬프트에 힌트로 넣기 | 측정이 자기충족이 됨 |
| 결과를 바로 `rule_key` 로 적재 | 판정·예측이 조용히 바뀌어 무손실 원칙 위반 |
| `judge_daily` 판정 창을 넓혀 잔량까지 다시 판정 | 원문 재내려받기 비용이 크고 판정 결과도 흔들림 |
| 하한율로 선택지를 미리 자르기 | 키가 빈 이유가 하한율 불일치인 경우가 있어 정답을 지움 |

---

## 7. 남은 일

1. 주 저장소에서 세트 A 분할 고정과 세트 A·B 정확도 측정을 실행하고 결과를 5절에 채웁니다.
2. 오배정이 0건이 아니면 선택지 축소 규칙(특히 가격 띠 별표)을 다시 봅니다.
3. 배정 후보를 실제 `rule_key` 로 승격하려면 별도 승격 과제에서
   `key_coverage` 지표와 함께 검증합니다.

---

## 8. 범위 밖이라 남긴 설정 등록

`JUDGE_KEY_SHADOW_*` 6개를 `Settings` 필드로 두면 `docs/ops/environment_variables.md`
표와 `docker-compose.prod.yml` 을 함께 고쳐야 합니다. 두 파일이 이번 과제 쓰기 범위
밖이라, 설정은 `os.environ` 으로 읽고 문서는 `docs/ops/judge_key_shadow.md` 7절로
대신했습니다. 같은 이유로 `docker-compose.yml` worker 에 넣은 `TYPESAFE_API_KEY` 는
`docker-compose.prod.yml` 에 대응 줄이 없어
`tests/test_prod_ready_20261225.py::test_prod_compose_env_keys_do_not_silently_drop_dev_settings`
1건이 실패합니다. prod compose 한 줄(`- TYPESAFE_API_KEY=${TYPESAFE_API_KEY:-}`)을
추가하면 해소되며, 그 줄을 빼면 시험은 통과하지만 워커에서 Jev 투표가 불가능해집니다.
