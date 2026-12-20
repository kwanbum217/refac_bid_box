---
name: frontend-verify
description: 에이전트가 사람 개입 없이 시드 계정으로 로그인해 주요 SSR·React 화면과 정량평가 원자료 표시를 확인하고, 브라우저 E2E 증거를 남길 때 호출됩니다.
---

# frontend-verify 스킬 지침

사람이 브라우저를 열지 않아도 에이전트가 검증용 계정을 준비하고 주요 화면을 직행 링크로 확인한 뒤 증거를 남기는 절차입니다. 안전장치와 직행 링크 표의 정본은 [`docs/ops/frontend_verify_env.md`](../../../docs/ops/frontend_verify_env.md)이며, 모든 명령은 저장소 루트에서 실행합니다.

## 0. 안전 규칙

| 규칙 | 내용 |
| --- | --- |
| 시드 환경 | `scripts/seed_demo_member.py`는 `ALLOW_DEMO_SEED=1`과 `--password` 또는 `DEMO_MEMBER_PASSWORD`가 모두 있어야 실행됩니다. 운영 DB에는 실행하지 않습니다. |
| 비밀값 | 비밀번호와 `.env` 실제 값을 문서·시험·보고서·커밋에 남기지 않습니다. |
| 데이터 보존 | `docker compose down -v`, DB 초기화, 기존 행 삭제를 하지 않습니다. |
| 증거 무결성 | 실행기 `scripts/frontend_verify.py`는 실패한 여정을 재시도해 통과로 바꾸지 않습니다. 실패는 실패로 기록합니다. |

## 1. 서버 기동과 준비 대기

Docker 스택을 올리고 준비 상태를 확인합니다. 상세 명령은 [`web-platform-launch` 스킬](../web-platform-launch/SKILL.md) 2~3장을 따릅니다.

```bash
docker compose up -d
docker compose ps
```

`/api/v1/health/ready`가 `ready` 또는 `degraded`를 돌려주면 화면을 열 수 있습니다. `frontend/`가 바뀐 뒤에는 `frontend/dist`가 낡지 않도록 빌드합니다.

```bash
npm --prefix frontend ci
npm --prefix frontend run build
```

React SPA는 SSR 앱과 별도 정적 서버(`frontend/dist` 또는 Vite)가 단일 경로 `/`를 제공합니다. SSR 화면은 `http://localhost:8000`에서 엽니다.

## 2. 검증용 계정 시드

시드 스크립트의 안전장치를 지켜 실행합니다. 실제 비밀번호를 명령줄에 인라인으로 적으면 대화형 셸 기록과 프로세스 인자에 남으므로, 대화형 셸에 직접 치지 말고 `read -s`로 입력받거나 저장소 밖 비공개 파일에서 읽어 환경변수로 넘깁니다. 자세한 절차는 [`docs/ops/frontend_verify_env.md`](../../../docs/ops/frontend_verify_env.md) 1.1절이 정본입니다.

```bash
read -r -s -p '검증용 비밀번호: ' DEMO_MEMBER_PASSWORD; echo
export DEMO_MEMBER_PASSWORD
ALLOW_DEMO_SEED=1 uv run python scripts/seed_demo_member.py
unset DEMO_MEMBER_PASSWORD
```

- `ALLOW_DEMO_SEED=1`이 없으면 DB 세션을 열기 전에 종료 코드 1로 멈춥니다.
- `--password` 또는 `DEMO_MEMBER_PASSWORD`가 없거나 공백만 있으면 종료 코드 1로 멈춥니다.
- 성공하면 `시연 회원 준비 완료: demo_member (id=...)`가 출력됩니다.

### 2.1 정량평가 원자료 확인

시드 직후 저장된 정량평가 원자료가 화면에 보이는지 확인합니다.

1. 로그인 세션을 만든 뒤 `/accounts/mypage/`로 직행합니다.
2. `h2` 텍스트 `정량평가 원자료` 아래에서 `경영상태 신용평가등급` 값 `BBB0`, `평가일` 값 `2026-01-15`, `신인도 항목` 행, `비가격 정량점수` 값 `40`이 보이는지 확인합니다.
3. 같은 영역에 `아직 입력하지 않았습니다`가 없어야 합니다.
4. DB 원자료(`accounts_qualification_fact`의 `credit_grade`, `credit_evaluated_on`, `reputation_items`, `non_price_quant_score`, `version`)와 화면 값이 같아야 합니다.

## 3. 주요 화면 직행 링크

전체 표와 DOM 요소는 [`docs/ops/frontend_verify_env.md`](../../../docs/ops/frontend_verify_env.md) 2장이 정본입니다. 확인 우선순위는 다음과 같습니다.

| 화면 | 경로 | 로그인 상태 | 핵심 확인 요소 |
| --- | --- | --- | --- |
| 홈 대시보드 | `/` | 로그인 필요 | `h1` 텍스트 `공공조달 용역 입찰을 데이터로 해석합니다` |
| 공고 탐색 | `/bids/` | 로그인 필요 | `h1` 텍스트 `공고 탐색`, `input[name="q"]`, `table.h-table.list-table` |
| 공고 상세 | `/bids/{pk}/` | 로그인 필요 | `#tab-notice`, `#tab-price`, `#panel-price` |
| 낙찰 결과 | `/bids/results/` | 로그인 필요 | `h1` 텍스트 `낙찰 결과`, `table.h-table.list-table` |
| 비교 분석 | `/bids/compare/` | 로그인 필요 | `h1` 텍스트 `입찰공고 vs 낙찰 비교 분석`, `#monthlyCompareChart` |
| RAG 챗봇 | `/chatbot/` | 로그인 필요 + `CHATBOT_UI_ENABLED=true` 또는 `is_staff` | `#chat-messages`, `#chat-input`, `#btn-send` |
| 마이페이지 | `/accounts/mypage/` | 로그인 필요 | `h2` 텍스트 `정량평가 원자료`, `text=비가격 정량점수` |
| React SPA | `/` | 불필요 | `header`의 `FastAPI`·`DB:`, `placeholder="공고명 또는 수요기관명 검색..."` |

- React SPA는 React Router를 쓰지 않으므로 탭은 URL이 아니라 `AI 낙찰가 예측 시뮬레이터`·`하이브리드 RAG 챗봇 (SSE 실시간)` 버튼 클릭으로 전환합니다.
- 로그인 전에는 보호 화면이 `/accounts/login/?next=...`로 303 리다이렉트되는지 먼저 확인합니다.

## 4. 자동 여정 실행과 증거

```bash
uv run python scripts/frontend_verify.py
```

- `tests/e2e/test_core4_journey.py`와 `tests/e2e/test_react_spa.py`를 정확히 한 번 실행하고 `.orca/evidence/frontend_verify.json`에 `FRONTEND_VERIFY_V1` 증거를 남깁니다.
- 각 여정의 `nodeid`와 `outcome`, 실패 스크린샷 경로, `commit`, `tree`, `worktree_clean`, `executed_at`, `exit_code`가 기록됩니다.
- 실패를 재시도하지 않습니다. 실패한 여정이 있으면 `exit_code`는 0이 아니며 증거에는 실패 `outcome`이 그대로 남습니다.

### 4.1 스크린샷 저장 위치와 실패 판정 기준

| 항목 | 정본 |
| --- | --- |
| 스크린샷 저장 위치 | 실패한 여정마다 `test-results/{안전화한 테스트 이름}.png` 전체 페이지 스크린샷과 `test-results/{안전화한 테스트 이름}_trace.zip` 트레이스를 남깁니다. 실행기는 그 `png` 경로를 증거의 `failure_screenshots`에 기록합니다. |
| 성공 판정 | 대상 여정이 모두 `passed`이고 `exit_code`가 0이며 `worktree_clean`이 `true`일 때만 성공으로 봅니다. |
| 실패 판정 | `outcome`이 `failed` 또는 `error`인 여정이 하나라도 있거나 `exit_code`가 0이 아니거나 `journeys`가 비어 있으면 실패입니다. Chromium 이 없어 여정이 실행되지 못한 경우도 실패로 기록합니다. |
| 실패 시 조치 | 실패 스크린샷과 `_trace.zip`, pytest 출력을 확인해 원인을 고친 뒤 같은 명령을 다시 실행합니다. 실패를 지우거나 재시도로 덮어쓰지 않습니다. |

### 4.1 main 병합 전 증거 공유

화면 경로(`frontend/`, `src/app/templates/`, `src/app/static/`, `src/app/api/ui.py`, `src/app/main.py`)를 바꾼 브랜치는 main 병합 전에 공통 증거를 남깁니다.

```bash
uv run python scripts/frontend_verify.py --record
```

`--record`는 `git rev-parse --git-common-dir` 기준 `.cache/frontend_verify_evidence.json`에도 증거를 씁니다. `scripts/premerge_frontend_verify_gate.py`는 main 대상에서 `MERGE_HEAD`가 있으면 commit source가 `merge`가 아니거나 누락돼도 병합으로 보고, 화면 변경이 있을 때 공통 증거의 `tree`가 `MERGE_HEAD` tree와 정확히 같고 `exit_code`가 0이며 `worktree_clean`이 `true`이고 `journeys`가 비어 있지 않으며 모든 여정 `outcome`이 `passed`일 때만 통과시킵니다. 증거가 없거나 tree가 다르거나 실패·dirty 트리·빈 여정·`passed`가 아닌 여정이 기록됐으면 거부합니다. `MERGE_HEAD`가 없는 일반 커밋은 즉시 통과합니다.

### 4.2 빌더 완료 조건과 리뷰어 확인

| 역할 | 완료 조건 |
| --- | --- |
| 화면을 바꾼 빌더 | `worker_done` 전에 `uv run python scripts/frontend_verify.py --record`를 실행하고, 증거 파일 경로와 여정별 결과를 `ORCA_WORKER_DONE_V2` 보고서에 남깁니다. |
| 리뷰어 | 증거의 `tree`가 리뷰 대상 `HEAD`의 tree 해시와 같은지 확인하고, `worktree_clean`·`exit_code`·여정별 `outcome`을 함께 확인합니다. |
| 모든 빌더 | 화면을 바꾸지 않았더라도 시험·문서·게이트 변경이 있으면 검증 명령 결과를 보고서에 남깁니다. |

## 5. 막혔을 때

| 증상 | 확인 | 조치 |
| --- | --- | --- |
| 시드가 종료 코드 1 | 출력 문구 | `ALLOW_DEMO_SEED=1`과 비밀번호 인자를 확인합니다. |
| 로그인 화면으로 303 | 쿠키 `bidbox_session` | 보호 화면은 세션 쿠키가 필요합니다. `/accounts/login/`에서 다시 로그인합니다. |
| 챗봇 404 | `CHATBOT_UI_ENABLED` 설정 | 검증 환경에서 `CHATBOT_UI_ENABLED=true`인지 확인합니다. |
| SPA가 옛 화면 | `frontend/dist` 빌드 시각 | `npm --prefix frontend run build`로 다시 빌드합니다. |
| `/bids/`가 503 | Meilisearch 색인 상태 | `web-platform-launch`와 `windows-onboarding` 4장 재색인 절차를 따릅니다. |
| 병합 게이트 거부 | 공통 증거의 `tree`·`exit_code`·`worktree_clean`·여정 `outcome` | 브랜치 tip에서 `uv run python scripts/frontend_verify.py --record`를 다시 실행합니다. |
