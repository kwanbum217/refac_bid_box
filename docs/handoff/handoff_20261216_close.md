# 2026-12-16 세션 종료 인수인계

> **작성일**: 2026-12-16
> **작성자**: 코디네이터(Claude Opus 5.5, 주간 토큰 98% 소진으로 종료)
> **Run**: `run_cee81021662d`
> **이전 문서**: [`handoff_20261215_close.md`](handoff_20261215_close.md)

---

## 1. 목표

판정 엔진 100%: 4개 업종 적격심사 공고 키 커버리지 100%(정본 정의 유지, 분모 제외는 사용자 결정분만). 아울러 사용자가 승인한 개발 원칙 10가지(`AGENTS.md` 10장, `docs/ops/dev_principles.md`)를 저장소 전체에 적용하는 개선 과업을 차례로 진행한다.

---

## 2. 오늘 병합된 것

| 커밋 | 내용 |
| --- | --- |
| `3874ed4b` | 12-15 등록분 83건 수집. 커버리지 97.50%(2,186/2,242) |
| `7e4210b5` | 4개 업종 일일 판정 고리(03:30·21:40 KST), 판정 지연 리포트 |
| `18854c77` | 키 없음 24건 원인 분류, 배구협회 파견 항공권 업종 오분류 차단(R8) |
| `185383c4` | 첨부 누락 8건 재수집(판정 변화 없음) |
| `57a0ab42` | 개발 원칙 10가지와 영역별 대응표, 영역별 Intent 5건 |
| `75a781f6` | 원문 미확보 8건 조사, 대구 예규 제223호 기관 규칙(안광학) |

보고서 정정 기록: C(remain22) 보고서의 시험 건수와 전량 결과 문구를 코디네이터가 실제 실행 결과로 고쳐 게이트 6 을 통과시켰다(`.orca/evidence/wt_core4-remain22/`).

---

## 3. 사용자 결정(오늘)

| 결정 | 내용 |
| --- | --- |
| 일일 판정 고리 | 권장안 1~6 승인(A안+B3, 하루 2회, 기존 웹훅) |
| 분모 제외 | 태재대 R26BK01680099·R26BK01726855, 한양사이버대 R26BK01783484·R26BK01809122 원문 미지목 제외. 거제경찰서 R26BK01277917 원문상 최저가라 적격심사 모집단 제외. 기존 울산 동구 R26BK01882137 |
| 개발 원칙 | 10가지 원칙은 판정엔진만이 아니라 프로젝트 전체 원칙 |
| 개선 과업 | 아래 4절 순서대로 앞 과업 병합 뒤 차례로 Dispatch |

---

## 4. 진행 중·대기 Task

| Task | 상태 | 다음 할 일 |
| --- | --- | --- |
| 조율 도구 개선(브랜치 kwanbum217/orca-ops-hardening, 커밋 0d3666dc·9e05e9da·87ff04a9, 미병합) | 리뷰 3라운드 모두 fail, 상한 도달로 중단 | 원칙 6 에 따라 접근 재검토. 3차 결함: 87ff04a9 의 review_target_missing 거부가 CLI `create --deps` 를 보지 않아 코디네이터 정상 경로(Intent 본문 deps 없음)를 거부한다. 영수증 세션 분리·검증 실행기 허용 목록·게이트 1~11 무회귀·미러 일치는 리뷰 통과. 권장: 87ff04a9 를 되돌리고(또는 CLI deps 를 Capsule 대상에 반영) 새 Task 로 한 번에 고친 뒤 새 리뷰 계보로 검토. 리뷰 보고 `.orca/evidence/wt_orca-ops-hardening/`(정리 시 보관) |
| `task_e7a68e29f232` B 마무리 | 병합 완료 `1b2895e9` | - |
| `task_5510cb3ecece` r18 후보 수정 | 빌더 진행 중(워크트리 `judge-r18-fix`, 브랜치 kwanbum217/judge-r18-fix, dispatch ctx_c42ba2474506) | worker_done 뒤 리뷰(위험 high), 5절 |
| `task_264490c28518` → `task_0d300ff8878c` → `task_0c1733ae99f3` → `task_f58fe6d38d8d` | 등록됨(직렬) | 조율 도구 병합 뒤 차례로. 수작업 자동화, 시험 보호 게이트+일일 커버리지 기록(분모 제외 목록 포함), judge_verify 단일 명령, 세션 NOTES 생성기 |
| `task_debc84493676` → `task_b9f0214496d4` → `task_ee631132bc91` → `task_bae74115f635` → `task_6f6f53979ca3` | 등록됨(직렬) | 프런트 검증 환경, ML 시드·특징 게이트, MySQL 방언 게이트, 운영 감시 게이트, RAG 회귀 명령 |

Intent 는 `.orca/intents/` 에 같은 이름으로 있다. 워커 모델: 빌더 `clinepass/cline-pass/deepseek-v4.1-flash-1017` high, 리뷰어 `clinepass/cline-pass/glm-5.3-flash` low.

---

## 5. 판정 자동 고리 r18 실패

- 실행 `judge-20261216-034949-a576ae`, 후보 브랜치 `judge/autopilot/judge-20261216-034949-a576ae`(rebase 뒤 `b30573c0`), 상태 `failed merge`.
- 1차 실패: 섀도 적재 2시간 동안 코디네이터가 main 에 병합해 후보가 main 후손이 아니게 됨. 재실행 경로가 완료된 게이트를 다시 rebase 하지 않아 같은 오류. 상태 파일을 백업(`/private/tmp/claude-501/s/662881632564/scratchpad/autopilot_state_backup_*.json`)하고 gate·shadow·merge 를 pending 으로 되돌려 재실행.
- 2차 실패: premerge 전량 시험 20 failed. 유력 원인은 후보 규칙 `negative_heading_decision_method`(match `\.낙찰자결정방법` -> 부정)가 거의 모든 공고의 절 제목에 걸림. 서빙은 코드의 RULE_VERSION(r17) 행만 읽어 운영 영향 없음. 섀도 r18 행은 DB 에 있음.
- 다음: `task_5510cb3ecece` 빌더가 kwanbum217/judge-r18-fix(시작 `b30573c0`)에서 B 병합 뒤 main 으로 rebase, 문제 규칙을 좁히거나 빼고 전량 시험·전체 판정 비교. 그 뒤 자동 고리 후보 브랜치를 수정 브랜치로 맞추고 gate·shadow·merge 를 pending 으로 되돌려 재실행(섀도는 r18 행이 이미 있으면 다시 적재해야 하는지 `judge_shadow_load.py` 동작 확인).
- 결함 2건(개선 과업 후보): 재실행 시 완료된 게이트가 main 이동을 감지해 rebase 하지 않음, 섀도 단계 동안 main 병합을 막는 장치 없음.

---

## 6. 실패한 시도와 교훈

| 사례 | 교훈 |
| --- | --- |
| 섀도 적재 중 main 병합 4건 | 자동 고리 shadow~merge 동안 main 병합 금지(게이트로 강제할 것) |
| rework 도구가 report_path 를 Capsule 안으로 잡음 | `.orca/reports/` 로 고쳐 Dispatch(게이트 6) |
| 워커 쓰기 범위 밖 시험·미러 | Capsule allowed_write_files 를 4사본(주·워크트리 x task id·intent 이름)과 Intent 에 함께 추가해야 하네스가 허용 |
| 개발 원칙 병합 뒤 source_commit 6커밋 뒤처짐 | 다음 병합 커밋 안에서 갱신(병합 `--no-commit` 뒤 4행 수정) |

---

## 7. 다음 할 일 순서

1. 조율 도구 재작업·B 마무리 worker_done 처리와 병합(병합은 직렬, 병합 커밋에서 CURRENT_STATE source_commit 갱신).
2. r18 후보 수정 Dispatch, 병합 뒤 자동 고리 재개.
3. 판정 엔진 병합 뒤 app·worker 컨테이너 재시작, 일일 고리 백필(`--since 2026-12-07`, 636건), 커버리지 재측정(분모 제외 반영).
4. 판정 규칙 후속 과업: 가격 규칙 오탐 9건(P1), 인천 기준 귀속 2건(P2), 안광학 conflict, B 잔여 충돌 R26BK01288812·R26BK01415804, 금호 no_signal·광기술원 price_only 적격심사 확정.
5. 개선 과업 9건 직렬 진행. 후속: JUDGE_DAILY_ENABLED 설정 필드, schedule_catchup 12-11~15 실패, 자동 고리 투표 워커 자동 회수 누락.
