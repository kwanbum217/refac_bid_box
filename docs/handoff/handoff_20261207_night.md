# 세션 인수인계 (2026-12-07 야간)

> **작성일**: 2026-12-07
> **선행 문서**: [`handoff_20261207_close.md`](handoff_20261207_close.md)
> **운영 상태 정본**: [`../context/CURRENT_STATE.md`](../context/CURRENT_STATE.md)
> **Orca Run**: run_83eecd474fcf
> **종료 사유**: 사용자 지시로 진행 워커 완료 후 종료(컴퓨터 종료). main `cdd72df1` 기준, Docker 내림

---

## 0. 다음 세션 첫 작업

| 순서 | 할 일 | 근거 |
| ---: | --- | --- |
| 1 | Docker 기동, `curl localhost:8000/api/v1/health/ready` 200, app 컨테이너 `MANUAL_EVAL_RECLASS_PIN_ENABLED=true` 확인 | 5절 |
| 2 | main CI(`cdd72df1`) 초록 확인 | 1절 |
| 3 | 판정 자동 고리 확인. 2026-12-09 05:00 launchd 실행은 Docker 가 내려가 있으면 DB 연결 실패로 끝난다. 서버 기동 뒤 `--if-due` 로 다시 돌리고 결과를 본다 | 5절 |
| 4 | K2(`dacc41b7`) 5차 리뷰 Dispatch. pass 면 전량 단독 재실행, Level 1 strict, 병합 | 2절 |
| 5 | G2(`e9ffcddd`)에 K2 `dacc41b7` 병합 뒤 리뷰, K2 다음에 병합 | 2절 |
| 6 | K2·G2 병합 뒤 재판정·적재(`scripts/load_method_reclass.py --execute`, 빈 키로 기존 키 덮어쓰기 금지)와 `scripts/measure_manual_eval_pin.py` 재측정 | 4절 |
| 7 | G3 경북 1568 판본 선택 17건과 GB_ATTACH_05 번호 정정. 근거는 R2 문서와 S2 원문 | 4절 |

---

## 1. 오늘 main 에 들어간 것

| 병합 | 내용 |
| --- | --- |
| 21e1e0b1 | Q4 적격심사 기관별 기준 인용 빈도 문서 |
| e66b21b7 | R1 공고분석 보고서 실기 결함 4건 |
| 586bb088 | M1 경북·인천 구판 단순노무 별표 등록. 판정 비교에서 의도 밖 변경 0 |
| f2a2605c | U1 수기심사 고정 공고 상세 문구·배지. 화면 확인 완료(R26BK01881574 "첨부 근거로 적격심사 재분류") |
| af557e15 | H2 독소조항 스캐너 미탐 보정 |
| fc6760be | I2 인천 일반용역 하한율 불일치 6건 조사 문서 |
| 826a53d1 | R2 시·도 별표 판본 매핑 조사 문서(81개 중 일치 60, 부분 15, 불일치 4, 조건부 2) |
| ff911d3a | T1 판정 승격 CLI 거부 분기 시험 42건과 후보 HEAD 변경 재개 시험 13건. `judge_promote.py` 문장·분기 100% |
| cdd72df1 | P1 독소조항 대가 삭감 오탐 유형 제외. 표본 오탐 39 -> 0, 정답 세트 정밀도 1.00, 전체 탐지 3,923 -> 3,046 |

R1 화면·PDF 실기 확인은 하지 못했다. 다음에 공고분석 보고서를 열어 본다.

---

## 2. 대기 브랜치

| 브랜치 | 커밋 | 상태 | 남은 일 |
| --- | --- | --- | --- |
| `kwanbum217/k2-keyrecall` | dacc41b7 | rule_key 회수 확장. 리뷰 4회 반려(별표 대조, 문장 분할, 첨부 규정 문서 내부 행 오탐, 배제 과다)를 차례로 고침. 코디네이터 재판정 3,110건: main 키 2,543건 변경 0, 키 보유 2,845건. 빌더 측정: 회수 3건 유지, 3차 오탐 재현 6건 null, 배제 44건 중 12건 복원 | 5차 리뷰(같은 체크리스트에 split_over_pruned 재확인). 12-07 K2C 게이트 6 실패 6건은 동시 시험 간섭으로 추정, 병합 전 전량 단독 재실행 필수 |
| `kwanbum217/g2-incheon` | e9ffcddd | 인천 단순노무 표지·예규 판본 키. K2 `f76a30ba` 병합 포함. 판정 함수에 `notice_date` 선택 인자, `scripts/reclass_batch.py` 와 그림자 적재가 공고일을 넘김. 인천 43건 키 변경(외 시·도 0), 2025-12 무인용 13건은 20241204 판 | K2 `dacc41b7` 병합, 리뷰 Dispatch, K2 다음 병합. Level 1 게이트 2 가 K2 유입 시험 2건을 범위 초과로 표시하나 K2 병합 뒤 사라진다 |

리뷰 Intent 는 `.orca/intents/manual_eval_rule_key_recall_rereview3_20261208.yaml`(K2), `.orca/intents/incheon_simple_labor_marker_key_rework_20261208.yaml` 의 review_checklist(G2)를 근거로 새로 만든다.

---

## 3. 후속 과제 후보(관찰 기록)

| 항목 | 출처 |
| --- | --- |
| 대가 삭감: 서로 다른 절의 이의 제한 결합 오탐 1건(R26BK01348960_000#11), 마커 절과 이의 제한이 다른 절이면 미탐지, `위반` 표지 단독 오탐 가능성 | P1 재리뷰 missing_tests |
| `scripts/eval_method_reclass_rules.py` 와 판정 엔진 스냅샷 경로는 `notice_date` 를 넘기지 않는다(정답 세트 평가는 날짜 없는 동작) | G2 보고 |
| I2 문서의 인천 484호 하한율 표 문구 정정: S2 원문상 484호 별표 1 은 하한율 표를 인쇄하지 않고 값이 계산식이다 | S2 |
| Q2 예규 조건 교차검증기는 12-07 사용자 결정으로 중단, 결과 `.cache/q2/`(미검증). R2 로 대체되어 재개 계획 없음 | 12-07 |

---

## 4. 데이터·원문

- S2 원문 22개(경북 1568, 인천 484, 충남 2019-2047, 광주 377, 전남 1075): `data/sources/qualification/files/{gb,inan,chungnam,jn,gj}/`(gitignore), 목록 `.cache/s2/manifest.tsv`.
- G3 근거: 경북 1568 인용 17건 중 14건 키 변경, 3건은 정보통신 새 규칙 필요. 경기·강원 불일치는 공고 자체의 구 별표 번호. GB_20241212_ATTACH_05(폐기물)는 별표 4.
- K2 재판정 도구: 세션 스크래치의 `rekey.py`, `k2e_rekey.sh` 를 `.cache/session_20261208/scripts/(세션 스크래치 사본)` 에 보존했다. 실행 전 `.env` 를 읽어야 한다(`set -a; . ./.env; set +a`).

---

## 5. 종료 상태

- 워커 0, 배경 병합 체인 0, 남은 워크트리: `k2-keyrecall`, `g2-incheon`.
- Docker compose 내림, Docker Desktop CLI 종료.
- 정리한 Task: 고아 `task_f260bc6c7e56`, `task_9466e6089918`, `task_5d9dfdbea314` 는 blocked 로 두고 사유를 적었다(Orca 에 취소 상태 없음).
