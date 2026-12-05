# 세션 인수인계 (2026-12-05)

> **작성일**: 2026-12-05
> **선행 문서**: [`handoff_20261204_close.md`](handoff_20261204_close.md)
> **운영 상태 정본**: [`../context/CURRENT_STATE.md`](../context/CURRENT_STATE.md)
> **Orca Run**: run_edc8dc8dc18d

---

## 0. 다음 세션 첫 작업

| 순서 | 할 일 | 담당 | 근거 |
| ---: | --- | --- | --- |
| 1 | app·worker 가 최신 main 으로 떠 있는지 `/api/v1/health/ready` 확인 | 코디네이터 | 이 세션 마지막 병합 뒤 재시작함 |
| 2 | 판정 드리프트 감시 첫 실행 확인(화요일 04:20 KST). 첫 창은 `DRIFT_PENDING` 이 정상 | 코디네이터 | 2절 |
| 3 | 공고분석 보고서 화면 실기 확인(3줄 요약이 운영 LLM 으로 나오는지, 한도 초과 안내 화면) | 코디네이터 | 1절 W9 |
| 4 | 크레딧 스모크 방식, 보류 검수 199건·정답 세트 검수지, 운영 설정 5건 | 사용자 | 3절 |

---

## 1. 이번 세션 병합

| 커밋 | 내용 | 검증 |
| --- | --- | --- |
| 651597ce | 독소조항 비교 도구 입력 오류 시험 5건 | 전량 13,235 |
| 97061361 | 공고분석 보고서 3줄 요약 운영 LLM 연결, 웹 한도 초과 403 HTML 안내, 시험의 실제 LLM 호출 차단 autouse 픽스처 | 리뷰 1차 fail(시험이 실제 LLM 호출 가능) -> 재작업 pass, 전량 13,240 |
| 3ebfce3f | 판정 엔진 2-1단계: 적격심사 재분류 조회를 승격 버전(RULE_VERSION) 행만 읽게 전환, 읽기 전용 비교 스크립트 | 리뷰 1차 fail(시험 고유 제약 제거, 보고 필드 누락) -> 재작업, 전량 13,245 |
| eb939e6e | 판정 엔진 3a: 적격심사 STANDARD_RULES·PATTERN_RULES 를 RuleSpec 표로 | 전수 판정 차이 0(servc 76,262, cnstwk 59,794), 혼동행렬 동일, 리뷰 pass |
| e99e7384 | 판정 엔진 3b: 적격심사 특수 함수 19개 플러그인 이동 | 같은 비교 차이 0, 리뷰 pass |
| 1f12e692 | 독소조항 비교 도구 `--industry-clauses off` 가 적용되지 않던 결함(문자열 "off" 가 참) | 시험 추가, 전량 13,249 |
| f055805c | 판정 엔진 4단계: 독소조항 함수 20개 플러그인 이동, CLAUSE_SPECS 표 기반 실행 | 업종 on(522행)·off(137행) 스냅샷 바이트 동일, 리뷰 pass |
| 9eb5c52a | 독소조항 비교 도구 비교 키에 위치 추가(같은 인용이 여러 문단에 있으면 중복 키로 거부하던 결함) | 시험 추가, 전량 13,250 |
| 9f6c8e90 | 판정 엔진 5단계: 주간 드리프트 감시(2절) | 리뷰 fail 1건 코디네이터 수용, 전량 13,261, worker 크론 등록 확인 |

### 1.1 운영 데이터 변경

- 2-1단계 병합 전, r14 판정이 없던 73건(Servc)을 재판정해 적재했다. 텍스트 캐시가 있던 1건은 `--rejudge`, 나머지 72건은 `--refetch`(첨부 135개). 결과 qualification 18, not_qualification 32, undetermined 23. 새 행 73행만 추가(id 126,727~126,799). 되돌리기는 id > 126726 행 삭제. 산출물 `.cache/keep/rejudge73_20261205/`.
- Meilisearch 전체 재색인(공고 4,974,827, 낙찰 3,479,691), 작업 대기열 비움 확인.

### 1.2 RULE_VERSION 을 올리지 않은 이유

설계 6.4 는 3단계에서 버전을 올린다고 적었지만, 2-1단계 이후 적격심사·독소조항 조회가 모두 현재 RULE_VERSION 행만 읽는다. 재판정 없이 버전만 올리면 모든 판정이 화면에서 사라지므로 동작 보존 이관(3a·3b·4)에서는 버전을 유지했다. 규칙을 실제로 바꾸는 다음 변경에서 버전을 올리고 전량 재판정·적재를 함께 해야 한다.

---

## 2. 판정 엔진 5단계(드리프트 감시)

- 새 모듈 `src/app/services/judge/drift.py`, 예약 작업 `judge_drift_monitor_task`(화요일 04:20, `run_at_startup=False`). 평가 창 [끝-7일, 끝), 기준선 [끝-35일, 끝-7일). 적격심사 verdict·rule_key 분포 PSI >= 0.2 또는 undetermined 5%p 증가, 독소조항 조항별 high+caution 5%p 증가. 표본 100 미만은 insufficient. 2개 창 연속일 때만 알림.
- 창 이력은 DB 가 아니라 `data/judge_drift/windows.json`(gitignore). 플래그 `JUDGE_DRIFT_MONITOR_ENABLED`(기본 true), 경로 `JUDGE_DRIFT_STATE_PATH`.
- 리뷰 fail 1건을 코디네이터가 수용하고 병합했다: Redis 선점 실패 시 선점 없이 진행(기존 ML 드리프트·메인 예열과 같은 패턴), 알림 전송 뒤 상태 기록 전 프로세스 종료 시 재실행에서 같은 창 알림이 한 번 더 갈 수 있음. 순서를 바꾸면 알림 유실이 생기므로 감시 경보는 중복을 택했다. 주 1회 작업이라 실제 발생은 수동 재실행과 비정상 종료가 겹칠 때뿐이다.
- 첫 실행은 직전 창 기록이 없어 `DRIFT_PENDING`(알림 없음)이 정상이다.

---

### 2.1 승격 계층의 남은 빈틈

| 항목 | 상태 |
| --- | --- |
| 게이트 일괄 실행 CLI | `src/app/services/judge/evaluate.py` 는 라이브러리만 있다. 세 도구 결과를 손으로 `evaluate()` 에 넣어야 한다 |
| 증거 보관 | `artifacts/judge_promotion/` 미생성(버전을 올린 승격이 아직 없음) |
| 병합 훅 증거 확인 | 미구현. 사람이 버전·커밋·promoted 를 확인한다 |
| 섀도 적재 순서 | 강제 장치 없음. 버전을 올리는 병합 전에 새 버전 행을 적재하지 않으면 병합 순간 판정이 화면에서 사라진다 |
| 독소조항 섀도 적재 | `copilot_risk_reanalyze.py` 는 병합 뒤 도구라 그 사이 빈 화면이 생긴다 |

---

## 3. 결정 대기와 운영 메모

- 크레딧 스모크 방식(가: 관리자 지정 후 지급 API 까지, 나: 플래그만 켜고 화면 확인), 보류 검수 199건, 4개 업종 정답 세트 검수지, 운영 설정 5건은 [`handoff_20261204_close.md`](handoff_20261204_close.md) 3절 그대로다.
- 02 카드 v1 결과만 남은 공고는 2건이며, `needs_rescan` 판정 경로가 재분석 대상으로 골라내므로 일괄 재스캔은 하지 않았다.
- 워커 운용: 빌더 1순위 pi `xai/grok-4.7` medium(SuperGrok 구독 무료 한도), 소진 확인 뒤 pi `openrouter/minimax/minimax-m3.1-flash`(2026-12-05 사용자 지시), 리뷰어 codex `gpt-6-luna` high(감독 경로 `worker-start --agent codex`). 승인 생략 플래그로 codex 터미널을 직접 여는 방식은 권한 분류기가 막는다. codex 리뷰어는 지시문의 Capsule 경로를 Intent 이름으로 받아 묻는 일이 잦아, 리뷰 Intent ground_truth 에 "Capsule 은 Task ID 경로" 를 적는다.
- pi 워커 하네스는 Capsule 을 시작 때 한 번만 읽는다. 쓰기 범위를 넓히면 Capsule 두 곳(주 저장소·워크트리)을 고친 뒤 worker-stop -> task-update ready -> worker-start 로 재기동한다(미커밋 산출물은 보존된다).
- Orca 에는 이 저장소가 옛 경로(lanhchain)로 등록돼 있어 `orca worktree create --repo path:` 가 실패한다. `--repo id:5e5adcaa-f18e-4582-adf8-2f0df100f331` 을 쓴다. `--branch <기존 브랜치>` 는 기존 브랜치를 쓰지 않고 `-2` 접미 새 브랜치를 만든다.
- 독소조항 비교 도구로 비교할 때는 업종 on/off 두 번 돌린다. 기준선은 `.cache/keep/judge_baseline_20261205/` (BASELINE.md 참조).
