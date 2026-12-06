# 세션 인수인계 (2026-12-06)

> **작성일**: 2026-12-06
> **선행 문서**: [`handoff_20261205_close.md`](handoff_20261205_close.md)
> **운영 상태 정본**: [`../context/CURRENT_STATE.md`](../context/CURRENT_STATE.md)
> **Orca Run**: run_edc8dc8dc18d

---

## 0. 다음 세션 첫 작업

| 순서 | 할 일 | 담당 | 근거 |
| ---: | --- | --- | --- |
| 1 | main CI 가 초록인지 확인(3db522a5 의 시간대 시험 실패를 ja-cleanup 병합으로 고쳤다) | 코디네이터 | 3절 |
| 2 | 2026-12-09(수) 05:00 이후 첫 자동 주기 결과 확인: `data/judge_autopilot/schedule.json`, `state.json`, `launchd.err.log` | 코디네이터 | 2절 |
| 3 | 자동 주기가 빌더 단계에 들어가면 Orca 에 빌더 워커 행이 생기는지, 승격 게이트 결과가 promoted 인지 확인 | 코디네이터 | 2절 |
| 4 | 크레딧 스모크 방식, 보류 검수 199건, 정답 세트 검수지, 운영 설정 5건 | 사용자 | 선행 문서 3절 |

---

## 1. 판정 엔진 자기 개선 고리 첫 무인 완주

수집, 합의 골드 투표, 후보 선정, 빌더 워커, 승격 게이트, 증거 커밋, 섀도 적재, 병합까지 실행기가 처음 끝까지 진행했다(r15-20261205, main `2d4ae1c2`).

| 항목 | 값 |
| --- | --- |
| 후보 | 합의 골드 인용 2건: `(적격심사)최저가 업체 우선협상` -> 적격, `별도의 이행능력 평가는 실시하지 않습니다` -> 비적격 |
| 빌더 | pi `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free` xhigh |
| 승격 게이트 | promoted. 골드 회귀 0, 대상 밖 변경 0, 확정 오판 증가 0 |
| 섀도 적재 | r15 13,773건(캐시 없는 18건은 첨부 재수집), 적용 범위 1.0 |
| r14 대비 판정 변화 | 7건. 보류->적격 3, 보류->비적격 3, 적격->비적격 1(R25BK00590803, 소액수의견적 낙찰자 결정 조항이 이행능력 평가 미실시를 명시해 r15 가 타당) |
| 배포 | 실행기 재검증이 코디네이터 병합(ja-deploy)이 덮어쓴 공유 전량 시험 증거 때문에 실패해, 코디네이터가 재시작·헬스 200·재색인(공고 4,974,885, 낙찰 3,479,691)을 마치고 `state.json` 을 done 으로 정리했다. 정리 전 상태는 `data/judge_autopilot/state_20261206_deploy_manual_before.json` |

완주 전까지 실행기 결함을 단계마다 고쳤다. 각 수정에 시험을 붙였다.

| 단계 | 결함 | 수정 커밋(병합) |
| --- | --- | --- |
| 공통 | Orca sender 부재(`no_active_sender_terminal`), 투표 완료 대기, Intent 형식 | b5263627, f6106070, 43662ecc, 903af560 |
| 후보 | 골드가 뒷받침하지 않는 LLM 후보 | f6bc976c(골드 인용 후보, 골드 근거 필터) |
| 빌더 | 스킬 영수증 검사, Capsule 위치, 실패 빌더 재대기, `--force` 금지 위반, 버전 고정 단언 시험 12개 | 6faed799, e3b98cb1, 51518d35 |
| 게이트 | 골드 형식, 빈 기대 목록, 보류 오답 건수, 잔여 증거, 증거 커밋 범위 | 81b224e4, 03acc305, 1c220255 |
| 섀도·배포 | 텍스트 캐시 경로, 첨부 재수집, 재시작 직후 헬스체크 1회 실패 | 1c220255, e448da2c |

### 1.1 운영 데이터 변경

- `notice_method_reclassifications` 에 r15-20261205 행 13,773건 추가(insert-only). 되돌리기는 `rule_version='r15-20261205'` 행 삭제와 RULE_VERSION 원복을 함께 해야 한다(조회가 현재 RULE_VERSION 행만 읽는다).
- Meilisearch 전체 재색인.

### 1.2 코디네이터 실수

사전 게이트 실행을 코디네이터 워크트리의 승격 도구로 돌려 거부 증거 파일이 생겼고, 변경 파일 전체를 스테이징해 main(81b224e4)에 들어갔다. 03acc305 로 지웠다. 승격 도구는 실행 경로의 저장소에 증거를 쓰므로 사전 실행은 후보 워크트리에서 하고, 코디네이터 커밋은 파일을 지정해 스테이징한다.

---

## 2. 정기 실행(launchd)

`~/Library/LaunchAgents/com.refacbidbox.judge-autopilot.plist` 설치(정본 `ops/launchd/`). 30분마다와 로그인 때 `--if-due` 로 부른다.

| 규칙 | 내용 |
| --- | --- |
| 실행 조건 | 가장 최근 수요일 05:00(한국 시간) 이후 주기를 아직 시도하지 않았고 Orca·Docker·앱 헬스가 모두 응답 |
| 준비 안 됨 | 대기만 기록하고 주기를 소비하지 않는다. 셋이 함께 켜진 뒤 30분 안에 실행된다 |
| 실패 주기 | 다음 주까지 다시 시도하지 않는다(워커 반복 Dispatch 방지, 사용자 승인 기본값) |
| 시도 기록 | `data/judge_autopilot/schedule.json`. 12-02 주기는 수동 완료로 기록해 첫 자동 실행은 12-09 05:00 이후 |
| 정리 | 배포 뒤 main 에 들어간 후보 워크트리·브랜치를 지운다(ja-cleanup) |

- 저장소가 `~/Documents` 아래라 launchd 의 `uv` 가 macOS TCC 에 막혀 `Current directory does not exist` 로 끝났다. 사용자가 `/opt/homebrew/bin/uv` 에 권한을 줬다. `brew upgrade uv` 뒤 같은 오류가 보이면 권한부터 확인한다.
- launchd 환경 점검(일회성 작업)으로 Orca·Docker·앱 준비, git, gh 인증을 확인했다.
- 실행기 병합과 배포 사이에 코디네이터 병합을 끼우지 않는다. 배포 재검증이 공유 전량 시험 증거 불일치로 실패한다.

---

## 3. CI

- 3db522a5 CI 실패: `latest_slot` 이 기기 현지 시간대로 계산해 UTC 러너에서 한국 시간 수요일 05:00 이 화요일 20:00 이 됐다. 정기 시각을 UTC+9 고정으로 바꾸고 시간대 무관 시험을 추가했다(ja-cleanup, e6f52001 CI 통과).
- `scripts/judge_autopilot.py`, `scripts/judge_vote_dispatch.py` 의 기존 mypy 오류 3건 정리(ja-mypy e4bdd3e0, 동작 변화 없음).

---

## 4. 기타 설정

- pi CLI 에 coarena 공급자 추가(`~/.pi/agent/models.json`, 백업 `models.json.bak-before-coarena-20261206`). 키는 kilo 와 같은 `~/.config/kilo/coarena.env` 에서 읽는다. 무료 4종: `deepseek-v4-1-flash-1017`, `gemini-3-8-flash`, `gpt-6-luna`, `ergo-1-0`.

- Jev 0단계 실측: TypeSafe 판정 API(`jev-1.14.0`)는 합의 골드 10/10 정답(재현율 0.91), 확정 대조군 정밀도 0.91, 확신도 0.85 이상 정확도 0.98, 지연 0.19초로 그림자 검토 1단계 후보를 통과했다. OpenRouter `typesafe/jev-router` 는 라우터라 채택하지 않았다. 키는 `.env` 의 `TYPESAFE_API_KEY`. 합의 골드 11건이라 운영 반영 전 정답 세트 30건 이상 필요. [`../analysis/jev_stage0_hold_review_20261206.md`](../analysis/jev_stage0_hold_review_20261206.md)

---

## 5. 남은 과제

| 과제 | 상태 |
| --- | --- |
| 승격 CLI 시험 5·6·10 보강, 후보 HEAD 변경 재개 시험 | 미착수 |
| 차트 라벨 배경 | 미착수 |
| 업종 on 모드에서 R26BK01875446 누락 | 미착수 |
| 실행기 배포 재검증이 공유 전량 시험 증거에 의존 | 운용 규칙(2절)으로 회피 중. 근본 수정은 병합 시점 증거를 실행기 작업 디렉터리에 따로 보관하는 것 |
| 보류 검토 정답 세트 30건 이상 확보, 후보 문단에 결정 문장 포함 | Jev 실측에서 드러남(분석 문서 5절) |
| R25BK01162721 r15 비적격 판정 의심(2.5항 "적격심사 대상") | 다음 합의 골드 투표 후보 |
| 자동 주기 실패 알림 | `JUDGE_AUTOPILOT_WEBHOOK_URL` 미설정이면 알림이 가지 않는다. 결과는 `schedule.json`·`state.json` 으로 확인 |
