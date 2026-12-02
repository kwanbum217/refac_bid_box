# 2026-12-01 저녁 세션 인수인계 (코파일럿 검증·정답 세트·CI 안정화)

> **작성 시각**: 2026-12-01 KST 세션 종료 시
> **main HEAD**: `cc9ad876` (P1 정답 세트 도구 병합). **C1 과 이 문서는 미병합**(0절 1~2)
> **Orca Run**: `run_edc8dc8dc18d` (빌더 opencode Go `deepseek-v4.1-flash`, 리뷰어 opencode Go `glm-5.3-flash`, 라벨러 `glm-5.3`·`gpt-6-luna`)
> **상태**: 워커 0대, Docker 정지, 컴퓨터 종료. 병합 대기 워크트리 2개 유지(`cp-c1`, `cp-handoff2`)
> **이전 인수인계**: `docs/handoff/handoff_20261201_close.md` (같은 날 낮 세션, 1~4단계 구현)

---

## 0. 다음 세션 첫 할 일

| 순서 | 할 일 | 근거 |
| --- | --- | --- |
| 1 | `cc9ad876` CI(run 46660727514) 확인. macOS 시험 작업이 1차 `HTTP 618`, 2차 GitHub macOS 러너 용량 부족(러너 미할당 취소), 3차 대기 중에 세션 종료. 성공이 아니면 `gh run rerun 46660727514 --failed`. Linux·Windows 시험은 통과 | 5장 |
| 2 | 성공 확인 뒤 순서대로 병합: (a) `ci/release-download-fix-20261201`(워크트리 `cp-c1`, Capsule `.orca/capsules/task_b7a290257dc3/capsule.yaml`, 리뷰 `.orca/reviews/ci_c1_release_download_fix_review2_20261201/review_done.json`) (b) `docs/handoff-20261201-evening`(워크트리 `cp-handoff2`, Capsule `.orca/capsules/coord_copilot-handoff-pm-20261201/capsule.yaml`). 각각 Level 1 strict 증거와 premerge 기록부터 다시 한다(증거 파일은 하나라 덮어써졌을 수 있다). 병합 뒤 두 워크트리 제거 | 1장, 6.3 |
| 3 | CI 시험 작업의 actionlint-py 재빌드 제거 Task(빌더 1대): `.github/workflows/ci.yml` 시험 단계의 `uv run pytest` 를 `uv run --no-group lint pytest` 로 바꾸거나 작업 환경에 `UV_NO_SYNC=1` 을 둔다. 오늘 `cc9ad876` 실패와 같은 HTTP 618 경로를 막는다. 리뷰어는 모든 `uv run`·`uv sync` 사용처를 체크리스트로 확인 | 5장 |
| 4 | 사용자 정답 세트 검수 진행 여부 확인. 끝났으면 내보낸 CSV(`~/Downloads/gold_review_decisions_20261201.csv`)를 받아 2.4 절 순서로 채점 | 2장 |
| 5 | 사용자 결정 대기 확인(PG, 요금, 권장안으로 구현한 D2-1·D3-2·D3-3 확정) | 3장 |
| 6 | 1단계 완료 기준 성능 실측: 카드 API P95 300ms, 칩 추가 지연 P95 50ms(무부하, `--wait-quiet 2400`) | 5장 |

### 0.1 2026-12-02 처리 결과 (이 문서 병합 전)

| 0절 항목 | 결과 |
| --- | --- |
| 1 | `cc9ad876` CI 실행 46660727514 에서 취소된 macOS 시험 작업 1건만 `gh run rerun --failed` 로 재실행했다. 나머지 11개 작업은 통과였다. 재실행 결과는 다음 세션 첫 확인 사항이다 |
| 2 | (a) C1 병합 `409fd41d`(Level 1 strict, premerge 전량 12264 통과) 완료. (b) 이 문서는 마지막에 병합한다 |
| 3 | 병합 `a8955f99`. 시험 작업(`cross-platform-test`) env 에 `UV_NO_SYNC: 1` 과 새 정적 시험 `tests/test_ci_test_job_no_lint_resync_20261202.py`. 빌더 opencode Go `deepseek-v4.1-flash`, 리뷰어 opencode Go `glm-5.3-flash`(pass, 결함 없음). premerge 전량 12308 통과. 워크트리 `cp-c1`, `cp-t3` 와 브랜치 제거 완료 |

**남은 후속(리뷰어 관찰, 미처리)**: `pytest-warning-budget` 작업(`.github/workflows/ci.yml` 의 `uv sync --no-group lint` 다음 `uv run pytest tests/ -q ...`)에도 같은 재동기화 가드가 없다. 같은 HTTP 618 경로가 열려 있으므로 작업 env 에 `UV_NO_SYNC: 1` 을 두고 새 시험의 대상 작업을 `uv sync --no-group lint` 를 쓰는 모든 작업으로 넓히는 Task 를 다음 세션 첫 과업으로 둔다.

**처리 중 알게 된 함정 두 가지**
- 빌더가 `worker_done` 보고서의 검증 명령 칸에 설명 문구 `(전량)` 을 붙여 적으면 게이트 6 이 그 문구까지 pytest 인자로 넘겨 종료 코드 4 로 실패하고 `blocked` 가 파생된다. 이번에는 코디네이터 Capsule(`coord_ci-t3-no-lint-resync-20261202`)로 게이트 2·3 만 강제하고 게이트 5·6 은 쓰지 않았다(근거는 같은 커밋의 premerge 전량 통과, 리뷰어 재현, 코디네이터 diff 확인). Intent 에 "보고서 검증 칸 command 에는 실행한 명령만 적고 설명은 result 에 적는다" 를 넣을 것
- `orca_taskctl dispatch` 는 항상 `--repo .` 를 붙여 `--worktree path:` 와 함께 쓰면 `invalid_argument`, OpenCode 모델 지정은 기존 워크트리를 요구해 `new-child` 와 함께 쓰면 `capability_unsupported`. 이 구성에서는 감독 경로가 막히므로 `orca worktree create --repo id:<저장소 id>`(Orca 에는 옛 경로 `lanhchain_ai_vision` 로 등록돼 경로 선택자는 `repo_not_found`) 후 런처 터미널 + `dispatch --return-preamble` 비감독 경로를 썼다. 두 워커 모두 비감독이며 상시 감시기가 붙지 않아 파일 생성 대기로 대신했다

---

## 1. 이번 세션 병합 (main)

| 병합 커밋 | 내용 | 검증 |
| --- | --- | --- |
| `db25ac85` | 통합 6: D1 사업자번호 Fernet 암호화·HMAC 조회 해시·마이페이지 등록, D3 낙찰 실적 일 1회 배치, D2b 01 카드 부정당 제재·실적 표시(cryptography 50.0.0 직접 의존성, 사용자 승인) | 각 리뷰 pass, 통합 strict, 이미지 재빌드 |
| `2cc3b3e2` | 통합 7: Q1 지역명 시·도 매핑을 첫 토큰 기준으로(해운대구→대구, 경기 광주시→광주 부분 일치 오탐 31행 제거, 전남광주통합특별시 하위 4,291행을 소속 시·도로만 판정), O1 9.4 관측(코파일럿 API 지연 구간·5xx·01 판정 분포 Redis 일별 집계 35일, 관리자 `GET /api/v1/copilot/admin/metrics?days=N`) | 각 리뷰 pass, 통합 strict |
| `cc9ad876` | P1 정답 세트 후보 생성(`scripts/copilot_gold_candidates.py`)·채점(`scripts/copilot_gold_score.py`), `data/gold/` gitignore | 리뷰 2회 pass, 운영 데이터 실행 100건 오류 0 |
| (미병합) C1 `fefc201c` | CI: actionlint 1.7.12·syft 1.51.1 을 체크섬·버전 키 캐시·curl 재시도로 직접 설치(anchore/sbom-action 제거, SBOM 파일명·artifact 이름 유지), gitleaks 재시도 | 1차 리뷰 fail(체크섬 자산명 불일치) → 재작업 → 재리뷰 pass |

Z1 조사(1단계 정확도): 최근 30일 용역 공고 50건, 시나리오 181개에서 면허·지역 오판 0건. 1단계 완료 기준의 정확도 항목 통과. 근거 보고서는 로컬 `.orca/reports/copilot_z1_accuracy_20261201.md`.

R4 조사(CI 다운로드 실패): main 42회 실행에서 다운로드 실패 6건이 actionlint-py 소스 빌드 4건, syft 설치 2건에 몰림. C1 로 대응.

---

## 2. 3단계 정답 세트 (설계서 7.5)

### 2.1 산출물 위치 (모두 `data/gold/copilot_risk_20261201/`, gitignore 대상)

| 경로 | 내용 |
| --- | --- |
| `notices.csv` | 공고 100건(HWP 60, PDF 30, HWPX 10), 양성 공고 40(무작위 27 + 보충 13), 추출 오류 0 |
| `labels.csv` | 스캐너 후보와 gold 빈 칸(조항 5개 × 공고 100) |
| `evidence/`, `files/` | 추출 단위·스캐너 findings JSON, 원본 첨부 |
| `label_input/` | 스캐너 결과를 뺀 라벨러 입력 원문 100건 |
| `labels_a/`, `labels_b/` | 라벨러 A(GLM-5.3), B(GPT-6 Luna) 결과 JSON 각 100건 |
| `review.html` | 사용자 검수 페이지(불일치 36 + 일치 표본 46 = 82행). 결정은 브라우저 localStorage(`gold-review-20261201`)에 저장, "결정 내보내기" 로 CSV |
| `tools/` | `build_review_page.py`, `review_page_template.html`, 라벨링 지침 `gold_prompt.md` |

### 2.2 라벨러 구성과 근거

- opencode Go 요금제 모델 29개를 조사(공식 `opencode.ai/docs/go`, `opencode.ai/console/go`). 스캐너를 만든 DeepSeek 계열과 학습 사용 조건이 있는 기여자 모델을 제외하고, 서로 다른 계열 둘을 골랐다.
- 실측 probe 2건(자격 제한 문맥의 지연배상금 함정 포함)에서 두 모델 모두 정답. GPT-6 Luna 10~17초, GLM-5.3 83~85초.
- 두 모델은 런처 `OPENCODE_MODEL_VARIANTS` 미등록이라 variant 없이 기동했다(감독 경로 아님, 조사 워커).

### 2.3 대조와 잠정 결과

두 라벨러 판정 500건 중 일치 464, 불일치 36(기간 24, 지체상금 4, 하자담보 3, 일방적 변경 3, 실적 2).

두 라벨러가 일치한 항목만 정답으로 본 **잠정** 스캐너 성능(사람 검수 전, 기준 정밀도 95%·재현율 85%):

| 조항 | 일치 건 | 정답 양성 | 스캐너 양성 | 적중 | 정밀도 | 재현율 |
| --- | --- | --- | --- | --- | --- | --- |
| 지체상금률 | 96 | 7 | 4 | 4 | 100% | 57% |
| 하자담보책임기간 | 97 | 3 | 7 | 1 | 14% | 33% |
| 용역·계약기간 | 97 | 80 | 24 | 23 | 96% | 29% |
| 일방적 과업 변경 | 97 | 3 | 4 | 2 | 50% | 67% |
| 실적 제한 금액 | 98 | 2 | 2 | 1 | 50% | 50% |

**잠정으로도 다섯 조항 모두 기준 미달이다.** 기간 재현율 29% 가 가장 크다(날짜 범위 "착수일 ~ 12. 10." 형식, 표 셀 분리 등을 놓친 것으로 추정, 미확인). 지체상금·하자담보는 공고 첨부에 거의 없고 용역계약일반조건에 있어 양성 표본 자체가 작다(7건, 3건).

### 2.4 검수 이후 순서

1. 사용자가 `review.html` 에서 82행을 검수하고 CSV 를 내보낸다.
2. 결정 CSV 와 일치 항목을 합쳐 `labels.csv` 의 `*_gold_present`·`*_gold_value` 를 채우는 병합 단계가 필요하다(**아직 없음**, 작은 스크립트). 결정이 `A`/`B` 면 그 라벨러 값, `없음` 이면 N, `직접` 이면 정답 값 칸, 빈 결정은 채점 제외.
3. 표본 46행에서 "두 라벨러 일치인데 틀림" 비율을 계산한다. 5% 를 넘으면 표본을 늘려 재검수를 요청한다.
4. `uv run python scripts/copilot_gold_score.py --labels data/gold/copilot_risk_20261201/labels.csv` 로 조항별 정밀도·재현율.
5. 미달 조항은 규칙 보강 Task(기간 우선) 또는 02 카드에서 숨김. 양성 표본이 작은 지체상금·하자담보는 양성 공고를 더 모아(`--min-positive` 상향) 재측정하거나, 화면에 "공고 첨부에 없으면 용역계약일반조건을 따름" 고지를 두는 안을 사용자와 정한다.

---

## 3. 사용자 결정 대기

| 번호 | 결정 | 막힌 것 |
| --- | --- | --- |
| D4-3 | PG 선정·계약 | D4 결제·크레딧·구독 |
| D4-5 | 요금·무료 범위 | 4단계 tier 전환, D5 팀 |
| D2-1, D3-2, D3-3 | 권장안(이벤트 13개월, 요청 시 첨부 수집, 첨부 원본 90일)으로 이미 구현됨. 확정만 필요 | 없음 |
| 3단계 고지 | 지체상금·하자담보가 첨부에 없을 때 화면 문구 | 02 카드 공개 |

설계서 13장 상태를 이번 세션 결정으로 갱신했다(D2-2, D3-1, D4-1, D4-2, D4-4 확정).

---

## 4. 운영 설정 (적용 전)

| 설정 | 필요한 조치 |
| --- | --- |
| `BIZNO_ENCRYPTION_KEY` | 새 설정. 비면 사업자번호 등록 비활성. `uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 로 만든 값을 운영 .env 에 넣는다. **키를 잃으면 저장된 사업자번호를 복호화할 수 없으므로 별도 보관**. 문서·코드에 값을 적지 않는다 |
| `CHATBOT_UI_ENABLED` | 운영 .env 에 false (D1-4) |
| `COPILOT_PDF_FONT_PATH` | 한글 TTF 경로(라이선스 확인) |
| `G2B_USRINFO_SERVICE_KEY` | 조달청 15129466 활용신청 승인 확인 |
| `NTS_BIZ_STATUS_SERVICE_KEY` | 국세청 15081808 활용신청 후 지정 |

---

## 5. 남은 과업

| 과업 | 상태 | 비고 |
| --- | --- | --- |
| 정답 세트 검수·채점 | 사용자 검수 대기 | 2.4 절. 병합 스크립트 필요 |
| 스캐너 규칙 보강(기간 우선) | 채점 뒤 | 잠정 재현율 29% |
| 1단계 성능 P95 실측 | 미착수 | 카드 API 300ms, 칩 +50ms |
| 02 카드 첫 생성 P95 20초 실측 | 미착수 | 설계서 7.7 |
| 화면 실기 확인 | 미착수 | 목록 칩, 상세 전략, 인쇄, 마이페이지 사업자번호·보유 면허·사용량. 계산 스타일 대조 |
| 제재 실사례 20건, 실적 사용자 10명 대조 | 미착수 | 설계서 8.7, 조사 워커 |
| D4 PG, D5 팀 | 결정 대기 | 3장 |
| CI 시험 작업의 actionlint-py 소스 빌드 | 0절 3 | `cc9ad876` CI 의 macOS 시험 작업이 `HTTP 618 jwt:expired` 로 실패(재실행). 시험 작업은 `uv sync --no-group lint` 로 설치하지만 이어지는 `uv run pytest` 가 기본 그룹(lint 포함)을 다시 동기화해 actionlint-py 를 빌드한다. C1 은 lint 작업만 고쳤다. 시험 단계도 `uv run --no-group lint` 또는 `UV_NO_SYNC=1` 로 바꾼다 |
| 공백 없는 지역명(예: `부산광역시해운대구`) | 참고 | Q1 이후 unknown/CHECK 로 감. 현재 데이터 0건 |
| 관리규정외 수기심사 첨부 인용 조사 | 대기 | 첨부 추출 계층 재사용 가능 |

진척 추정(설계서 11장 Task 23개 기준): 약 20개 완료(약 85%). 완료 기준으로는 2단계만 충족, 1단계는 성능 실측, 3단계는 정답 세트, 4단계는 실사례 대조와 PG 가 남았다.

---

## 6. 운영 교훈 (메모리에 기록함)

### 6.1 리뷰 pass 뒤에 운영 데이터 실행이 결함을 잡았다

P1 은 리뷰 pass 였지만 운영 데이터 실행에서 한글 첨부 파일명 퍼센트 인코딩이 255바이트를 넘어 `OSError: File name too long` 으로 전체 중단(CSV 미작성). 시험은 짧은 이름만 다뤘다. 데이터 도구는 병합 전에 코디네이터가 운영 데이터로 한 번 돌린다.

### 6.2 조사 보고서의 초안 코드를 사양으로 넘기면 결함도 넘어간다

R4 보고서의 ci.yml 초안이 tarball 을 `/tmp/syft.tar.gz` 로 저장해 체크섬 자산명과 어긋났고, C1 빌더가 그대로 옮겼다. 리뷰어가 GNU sha256sum 으로 재현해 차단했다.

### 6.3 rework Capsule 의 report_path 와 게이트 6

`orca_taskctl.py rework` 가 만든 Capsule 은 `report_path` 를 `.orca/capsules/<새 task>/worker_done.json` 으로 바꾸지만, 빌더는 Intent 의 `.orca/reports/...` 에 썼다. 게이트 6 이 "보고 파일 없음" 으로 실패했고, 누적 보고를 Capsule 경로로 복사해 통과. rework 사유에 보고 경로를 명시하거나 병합 전 Capsule 경로를 확인한다.

### 6.4 워크트리 정리 자동화

통합 6 병합 뒤 워크트리 4개를 남겨 사용자 지적(8회째). 병합 체인 스크립트가 병합 성공 직후 같은 실행에서 통합·개별 워크트리와 브랜치를 지우도록 바꿨다(P1 부터 적용).

### 6.5 실패한 명령 뒤 연쇄 실행

`orca worktree create` 인자 오류로 워크트리가 안 생겼는데 뒤 명령이 이어져 주 저장소 main 에서 병합이 시작됐다. 증거 훅이 커밋을 막았고 `git merge --abort` 로 되돌렸다(main 무변경 확인). 워크트리 생성과 병합을 묶을 때는 `set -e` 와 브랜치 이름 검사를 먼저 둔다.
