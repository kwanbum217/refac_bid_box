# 인수인계 2026-12-14 오후 종료

> **작성일**: 2026-12-14
> **작성자**: Claude 코디네이터 (12-14 오후, 17:30 컴퓨터 종료 대비)
> **Run**: `run_83eecd474fcf`
> **결론**: r17 판정 규칙을 운영에 적재했고 근거 화면 한국어 표기를 병합했다. 4개 업종 기관 규칙 4건(서울 폐기물, 해운조합, 공항공사, 주택관리공단)은 브랜치에 구현이 있으나 병합 전이다. 다음 세션은 4절 순서대로 병합을 이어 가면 된다.

> **선행 문서**: `docs/handoff/handoff_20261214_close.md` (오전 종료, 커버리지 99.35%)

---

## 1. 이번 세션 병합 (모두 원격 반영)

| 병합 커밋 | 내용 |
| --- | --- |
| `f2d99fc1` | ClinePass 빌더·리뷰어 모델 라우터 등록 |
| `f383252c` | 리뷰어 명시 지정 시 같은 공급자라도 모델 계열이 다르면 허용 |
| `15a161f2` | 판정 규칙 r17 승격, 운영 DB 적재, app 재빌드 후 화면 확인 |
| `2095ed50` | 4개 업종 R 8건 기관 적용 기준 원문 manifest 등록 |
| `d5c7a022` | 코파일럿 근거 목록의 내부 열 이름을 한국어 표기로 |

종료 직전 병합 대기열(배경 실행)에 별표 9 인쇄값(`kwanbum217/core4-annex9-printed`)과 근거 위치 표기(`kwanbum217/ui-evidence-loc`, `para:N` 을 "문단 N" 으로)가 있었다. 둘이 `main` 에 없으면 2절 표대로 다시 병합한다.

## 2. 미병합 브랜치 (워크트리 유지, 모두 원격 푸시)

| 브랜치 | HEAD | 상태 | 다음 할 일 |
| --- | --- | --- | --- |
| `kwanbum217/core4-annex9-printed` | `6e41490c` | 리뷰 pass, 게이트 pass | 병합 대기열에서 끝나지 않았으면 `merge_one` 절차로 병합(verify 포함) |
| `kwanbum217/ui-evidence-loc` | `07dabc94` | 코디네이터 작성, 시험 4건 통과 | 위와 같음. Capsule `coord_ui-evidence-loc` |
| `kwanbum217/core4-seoulwaste-rule` | `bcdba00c` | 리뷰 pass, 게이트 pass, 전체 판정 비교 완료 | 3절 판정 차이를 사용자 확인 후 병합 |
| `kwanbum217/core4-t3-resource` | `81bb4ad8` | 문서만, 인용 정정 rework 완료 | 게이트·전량 기록 후 병합(Capsule `task_dcbcc43fee0c`) |
| `kwanbum217/core4-kss-rule` | `5cd86ef2` | 리뷰 fail(지문 회피) 뒤 지문 시험 추가 커밋 | Level 1 게이트, 재리뷰(fingerprint_evasion 한 항목), 병합 |
| `kwanbum217/core4-kac-777` | `c3ac13a0` | 리뷰 fail(타기관 오탐) 뒤 기관 결합 가드 커밋, 전량 14,416 통과 | Level 1 게이트, 재리뷰(bare_citation_false_positive), 병합 |
| `kwanbum217/core4-housing-rank` | 커밋 없음 | 구현 완료, 미커밋 9파일. pre-commit ruff B905 실패 | 4절 참조 |

워커 창은 모두 닫았다. 위 Task(`task_dae887abb226`, `task_1f55e550cc73`, `task_96711db70144`)는 종료 시점에 `failed` 로 표시했으며 실패가 아니라 시간 종료다. 재개할 때는 새 Task 로 만든다.

## 3. 서울 폐기물 규칙 전체 판정 비교

캐시 공고 59,616건을 `main`(r17) 과 브랜치로 각각 판정했다. 오전 예상은 2건 변경이었으나 실제 차이는 105건이다.

| 변경 | 건수 |
| --- | --- |
| 키 없음 -> `SERVC_LOCAL_SEOUL_20210106_ATTACH_01` | 102 |
| 키 없음 -> `SERVC_LOCAL_SEOUL_20210106_ATTACH_01_HOUSEHOLD` | 3 |

방향은 모두 "키 없음 -> 서울 첨부 규칙" 이고 키가 바뀌거나 사라진 공고는 없다. 그래도 예상 2건과 크게 달라 **병합 전에 표본 10건을 원문으로 확인해야 한다.** 차이 목록은 `.orca/evidence/handoff_20261214b/seoulwaste_diff_105.tsv`(gitignore 대상, 주 저장소)다. 덤프 스크립트도 같은 폴더에 있다. 두 덤프 모두 41,139건이 `ValueError` 로 판정되지 않았다(메타 없는 캐시 키). 양쪽이 같으므로 비교에는 영향이 없다.

## 4. 주택관리공단 A안 (최고점자 선정형 신설)

빌더 보고 요지입니다.

- 새 규칙 `SERVC_INST_KOHOM_20240411_RANK` 등록, 5건에 키 부여(기관 축과 부산울산지사 `D305054`).
- `RANK_PRICE_SCORES` 로 하한율 계산을 막고 순위별 가격점수 안내 카드를 만들었다.
- 새 시험 9건과 기존 R9 4건이 통과(13건).
- 남은 일:
  - `src/app/services/evaluation_rules_core.py` 261행 `zip(scores, scores[1:])` 를 `itertools.pairwise` 로 고친다.
  - ruff format 후 커밋한다.
  - 분석 문서와 `docs/analysis/index.yaml` 을 추가한다.
  - 전량 시험, mypy, 규칙 검증, build:css, 판정 비교를 돌린다.
  - 리뷰어를 Dispatch 한다.

미커밋 변경은 워크트리 `core4-housing-rank` 에만 있다. **이 워크트리를 지우지 말 것.**

## 5. 후속 과제

1. 2절 병합을 직렬로 진행한다.
   - 순서: annex9 -> ui-evidence-loc -> t3-resource -> seoulwaste(3절 확인 후) -> kss -> kac -> housing
2. 기관 규칙 병합이 끝나면 RULE_VERSION 을 r18 로 승격하고 운영 적재 후 app 을 재시작한다.
   - 12-12 이후 새 공고(예: 대전 `R26BK01889880`)는 재분류 행이 없으므로 새 공고 재판정도 함께 한다.
3. 근거 화면의 남은 표기를 점검한다.
   - 이번에 바꾼 것: 출처, 키, 위치.
   - 다른 카드의 내부 값 노출 여부를 화면으로 다시 확인한다.
   - 기존 브라우저 탭은 강력 새로고침해야 새 JS 를 받는다.
4. 충남 키 유실 2건(`R25BK00562672`, `R25BK00565801`)은 4개 업종 밖이라 보류한다.
5. 커버리지 표를 갱신한다(기관 규칙 4건 반영 후).
6. 메모리 색인 MEMORY.md 가 200줄을 넘었다. 정리가 필요하다.

## 6. 운영 교훈

- **Cline 워커의 `worker_done` 신원 혼동:** 여러 대를 함께 띄우면 `worker_done` 이 다른 Cline 터미널 신원으로 해석돼 거부된다(5회).
  - 우회: Capsule 에 `--type handoff` 로 보내라고 적고, 코디네이터가 `task-update` 로 수동 완료한다.
- **Cline 의 `sleep` 정체:** Cline 은 `sleep N && grep` 진행률 명령에서 응답을 못 받고 멈춘다.
  - Capsule 에 금지 조항을 넣었는데도 재발했다.
  - 결과를 터미널에 직접 보내 주면 바로 진행한다.
- **리뷰어의 실결함 적발:** 리뷰어 2대가 실제 결함을 잡았다.
  - 해운조합: 지문 회피.
  - 공항공사: 타기관 오탐을 판정기로 재현했다.
  - 위험도 medium 규칙 변경은 리뷰를 생략하지 않는다.
- **전체 판정 비교:** 예상 2건이 실제 105건이었다. 규칙 병합 전 비교를 건너뛰면 안 된다.
- **gitignore 원문 유실:** 회수한 워크트리의 원문 22건이 사라졌다. 병합 스크립트는 이제 `rm` 전에 `data/sources` 를 rsync 한다.

## 7. 정리 상태

| 항목 | 상태 |
| --- | --- |
| 워커 창 | 전부 닫음 |
| 워크트리 | 2절 표의 미병합 브랜치만 남김(병합된 것은 회수) |
| 배경 작업 | 병합 대기열 외 없음. 종료 시 중단 |
| Docker | 종료 시 `docker compose stop` 후 Docker Desktop 종료 |
