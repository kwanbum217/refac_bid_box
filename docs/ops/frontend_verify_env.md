# 프런트 검증 환경: 시드 계정·직행 링크·증거 게이트 (frontend_verify_env)

> **작성일**: 2026-12-16
> **수정일**: 2026-12-25
> **버전**: v1.1.0
> **단일 진실 원천(SSOT)**: 본 문서는 에이전트가 사람 개입 없이 화면을 확인할 때 쓰는 검증용 시드 계정 절차, 주요 화면 직행 링크 표, 정량평가 원자료 확인 절차의 정본입니다. 실행 순서는 [`frontend-verify` 스킬](../../.agents/skills/frontend-verify/SKILL.md)을 따릅니다.

---

## 1. 검증용 사용자·시드 데이터

시연·검증용 계정은 `scripts/seed_demo_member.py` 하나로만 만듭니다. 이 스크립트는 운영 DB 오용을 막기 위해 다음 안전장치를 강제합니다.

| 안전장치 | 동작 | 실패 시 |
| --- | --- | --- |
| `ALLOW_DEMO_SEED=1` 명시 | 환경변수 값이 정확히 `"1"`일 때만 DB 세션을 엽니다. 미설정·다른 값이면 DB 접근 전에 종료합니다. | 종료 코드 1, `ALLOW_DEMO_SEED=1 이 없어 실행하지 않습니다` 출력 |
| 비밀번호 인자 필수 | `--password` 또는 `DEMO_MEMBER_PASSWORD` 환경변수 중 하나로만 받습니다. 스크립트에 비밀번호를 하드코딩하지 않습니다. | 종료 코드 1, `비밀번호가 필요합니다` 출력 |
| 공백 비밀번호 거부 | 비밀번호가 비었거나 공백 문자만 있으면 DB 세션을 열지 않고 종료합니다. | 종료 코드 1, `비밀번호가 필요합니다` 출력 |
| 실행 환경 한정 | 시연·검증 전용 DB에만 실행합니다. 운영 DB에는 실행하지 않으며 `.env`의 실제 값을 문서·시험·보고서에 남기지 않습니다. | - |

선택 인자는 `--username`(기본 `demo_member`, 환경변수 `DEMO_MEMBER_USERNAME`), `--email`(기본 `demo_member@example.com`, 환경변수 `DEMO_MEMBER_EMAIL`)입니다.

### 1.1 시드 실행 절차

저장소 루트에서 검증 DB가 떠 있는 상태로 실행합니다. 실제 비밀번호를 명령줄에 인라인으로 적으면 대화형 셸 기록(history)과 프로세스 인자에 그대로 남습니다. 실제 값은 대화형 셸에 직접 치지 말고, 권한을 제한한 비공개 파일(저장소 밖, 예: `chmod 600`)에서 읽거나 `read -s` 로 화면에 보이지 않게 입력받아 환경변수에 넣습니다. 문서·시험·보고서에는 실제 값을 적지 않습니다.

`read -s` 로 입력받아 환경변수로 넘기는 예:

```bash
read -r -s -p '검증용 비밀번호: ' DEMO_MEMBER_PASSWORD; echo
export DEMO_MEMBER_PASSWORD
ALLOW_DEMO_SEED=1 uv run python scripts/seed_demo_member.py
unset DEMO_MEMBER_PASSWORD
```

비공개 파일에서 읽는 예(파일은 저장소 밖에 두고 커밋하지 않습니다):

```bash
set -a
source "$HOME/.config/refac_bid_box/demo_seed.env"
set +a
ALLOW_DEMO_SEED=1 uv run python scripts/seed_demo_member.py
```

`--password` 로 넘길 때도 같은 안전장치가 적용되지만, 인자 값은 셸 기록과 프로세스 목록에 남으므로 실제 비밀번호를 명령줄에 적지 말고 위처럼 환경변수로 넘기는 방식을 씁니다.

성공하면 `시연 회원 준비 완료: demo_member (id=<번호>)` 가 출력되고 종료 코드 0으로 끝납니다. 스크립트는 같은 `username`이 있으면 비밀번호를 새 값으로 바꾸고, 회사 정보·정량평가 원자료를 새 값으로 교체하며, 약관·개인정보 동의 이벤트를 추가합니다.

### 1.2 정량평가 원자료가 채워진 상태 확인

시드 직후 저장된 원자료와 화면 표시가 일치하는지 다음 순서로 확인합니다. 이 확인은 "아직 입력하지 않았습니다" 문구가 보이지 않고 정량평가 원자료 값이 실제로 렌더링되는지를 봅니다.

| 단계 | 확인 대상 | 기대 값 |
| --- | --- | --- |
| 1 | DB `accounts_qualification_fact` 행 | `credit_grade=BBB0`, `credit_evaluated_on=2026-01-15`, `reputation_items`에 `sme_support`·`woman_company` 포함, `non_price_quant_score=40.00`, `version`은 `QUALIFICATION_FACTS_VERSION` |
| 2 | 로그인 후 `/accounts/mypage/` | `h2` 텍스트 `정량평가 원자료` 아래에 `경영상태 신용평가등급` 값 `BBB0`, `평가일` 값 `2026-01-15`, `신인도 항목` 행, `비가격 정량점수` 값 `40` 이 보임 |
| 3 | `/accounts/mypage/` 빈 상태 문구 | `정량평가 원자료` 영역에 `아직 입력하지 않았습니다` 가 없음 |
| 4 | `/bids/{pk}/` 공고 상세 | `#tab-price`, `#panel-price` 에서 시드 회원의 정량평가 원자료 기반 계산이 가능하고 자동 기입 값이 비어 있지 않음 |

DB 확인은 저장소 가상환경에서 다음 조회로 재현할 수 있습니다. 비밀번호 등 자격증명은 `.env`에서 읽고 출력하지 않습니다.

```bash
uv run python -c "from src.app.core.db import SessionLocal; from src.app.models.accounts import CustomUser; from src.app.models.company_profiles import AccountQualificationFact; s=SessionLocal(); u=s.query(CustomUser).filter_by(username='demo_member').one(); q=s.query(AccountQualificationFact).filter_by(user_id=u.id).one(); print(u.username, u.id, q.credit_grade, q.credit_evaluated_on, q.reputation_items, q.non_price_quant_score, q.version); s.close()"
```

---

## 2. 주요 화면 직행 링크 표

화면은 두 계층으로 나뉩니다. React SPA는 별도 정적 서버(`frontend/dist` 또는 Vite)가 단일 경로 `/`를 제공하고 화면 전환은 URL 라우트가 아니라 탭 버튼 상태로만 이뤄집니다. SSR 화면은 FastAPI `src/app/api/ui.py`의 라우트가 제공하며 로그인하지 않으면 `/accounts/login/?next=...`로 303 리다이렉트합니다.

### 2.1 React SPA (Vite + React 19, `frontend/src/App.tsx`)

React Router를 쓰지 않으므로 직행 URL은 진입점 `/` 하나뿐입니다. 탭 전환은 아래 버튼 텍스트를 가진 `button` 클릭으로 수행합니다.

| 화면 | 경로 | 필요한 로그인 상태 | 확인해야 할 DOM 요소 |
| --- | --- | --- | --- |
| SPA 진입·대시보드 탭(버튼 `입찰 공고 대시보드`) | `/` | 불필요(API 호출은 세션 쿠키 사용) | `header` 안 `FastAPI`·`DB:` 문구, `text=수집된 입찰 공고`, `text=낙찰 결과`, `text=평균 낙찰률`, `text=공고 대비 낙찰 매칭`, `placeholder="공고명 또는 수요기관명 검색..."`, `table` |
| 예측 시뮬레이터 탭 | `/` + 버튼 `AI 낙찰가 예측 시뮬레이터` | 불필요 | `h2` 텍스트 `AI 최적 사투가 예측 시뮬레이터`, `h3` 텍스트 `AI 최적 사투가 산출 결과` |
| RAG 챗봇 탭 | `/` + 버튼 `하이브리드 RAG 챗봇 (SSE 실시간)` | 불필요 | `h2` 텍스트 `하이브리드 RAG 챗봇 (Ollama gemma4:e4b + ChromaDB)`, `placeholder="예: 정량점수가 1점 모자라면 투찰률을 얼마나 올려야 하나요?"` |

### 2.1.1 React SPA dist 빌드 잠금

`tests/e2e/conftest.py` 의 `react_spa_url` 픽스처는 `ensure_react_dist` 로 `frontend/dist/index.html` 을 확보합니다. 이미 만들어진 dist 가 있으면 그대로 쓰고, 없으면 `frontend/.cache/react_dist_build.lock` 파일 잠금으로 한 프로세스만 `npm run build --prefix <프런트> -- --outDir <임시 폴더> --emptyOutDir` 을 수행합니다(`--` 뒤 인자는 vite 에 그대로 전달). 나머지 프로세스는 잠금이 해제될 때까지 기다렸다가 같은 dist 를 재사용하므로, 브라우저 시험을 병렬로 처음 돌릴 때 여러 프로세스가 동시에 dist 를 만들어 실패하던 문제가 사라집니다.

빌드는 `frontend/.cache/react-dist-build-<pid>-<타임스탬프>/` 임시 폴더에서 만든 뒤 완성되는 순간에만 `dist` 로 바꿔 끼우므로, 빌드 도중에 강제 종료되거나 실패해도 다음 실행이 다시 만들어 깨진 dist 를 읽지 않습니다. 기존 `dist` 에 `index.html` 이 없으면 불완전한 디렉터리를 제거하고 다시 빌드합니다. 제한 시간 초과 때는 표준 출력과 오류 출력을 UTF-8(`errors="replace"`)로 복구해 오류 끝부분을 보여주며, 자식 빌드 프로세스는 `subprocess.run` 이 종료합니다. `npm` 이 없거나 `frontend/node_modules` 가 없으면 건너뛰고, 그 외 빌드 실패는 오류 출력 끝부분과 함께 실패로 끝납니다(건너뛰거나 자동 재시도하지 않습니다). 빌드 제한 시간은 기본 300초이며 `E2E_REACT_DIST_BUILD_TIMEOUT` 환경변수로 바꿀 수 있습니다. 다른 프로세스의 빌드를 기다리는 시간은 그 두 배입니다.

### 2.2 SSR 화면 (`src/app/api/ui.py`)

| 화면 | 경로 | 필요한 로그인 상태 | 확인해야 할 DOM 요소 |
| --- | --- | --- | --- |
| 홈 대시보드 | `/` | 로그인 필요(미로그인 시 `/accounts/login/?next=/` 로 303) | `h1` 텍스트 `공공조달 용역 입찰을 데이터로 해석합니다`, 홈 지표 카드, Chart.js 캔버스 |
| 공고 탐색 | `/bids/` | 로그인 필요 | `h1` 텍스트 `공고 탐색`, `input[name="q"]`, `table.h-table.list-table` |
| 낙찰 결과 | `/bids/results/` | 로그인 필요 | `h1` 텍스트 `낙찰 결과`, `input[name="q"]`, `table.h-table.list-table` |
| 공고 상세 | `/bids/{pk}/` | 로그인 필요 | `h1` 공고명, `#tab-notice`, `#tab-price`, `#tab-strategy`, `#tab-attachments`, `#panel-notice`, `#panel-price` |
| 낙찰 상세 | `/bids/result/{pk}/` | 로그인 필요 | `h1` 텍스트(낙찰 공고명), `text=낙찰 결과`, `text=낙찰 업체`, `text=낙찰 금액` |
| 비교 분석 | `/bids/compare/` | 로그인 필요 | `h1` 텍스트 `입찰공고 vs 낙찰 비교 분석`, `#announceCount`, `#resultCount`, `#monthlyCompareChart`, `#agencyAnnounceChart` |
| 대시보드 호환 경로 | `/bids/dashboard/` | 로그인 필요 | DOM 없음, `/` 로 302 리다이렉트 |
| RAG 챗봇 | `/chatbot/` | 로그인 필요 + `CHATBOT_UI_ENABLED=true` 또는 `is_staff`(아니면 404) | `#welcome-state`, `#chat-messages`, `#chat-input`, `#btn-send` |
| 챗봇 호환 경로 | `/chat/` | 인증 검사 없음(단 `require_chatbot_ui_access` 의존성, 미충족 시 404) | DOM 없음, `/chatbot/` 로 307 리다이렉트 |
| 마이페이지 | `/accounts/mypage/` | 로그인 필요 | `h2` 텍스트 `정량평가 원자료`, 회원 닉네임 `h1`, `text=경영상태 신용평가등급`, `text=비가격 정량점수` |
| 보유 면허·공공 실적 | `/accounts/mypage/licenses/` | 로그인 필요 | `h1` 텍스트 `보유 면허·공공 실적`, `#license_code`, `#title` |
| 사업자등록번호 | `/accounts/mypage/business/` | 로그인 필요 | `h1` 텍스트 `사업자등록번호`, `#bizno` |
| 회원정보 수정 | `/accounts/mypage/edit/` | 로그인 필요 | `h1` 텍스트 `회원정보 수정`, `#id_nickname`, `#id_email` |
| 로그인 | `/accounts/login/` | 로그인 불필요(로그인 상태면 `/` 로 303) | `h1` 텍스트 `계정에 로그인하세요`, `#id_username`, `#id_password`, `#login-error` |
| 회원가입 | `/accounts/signup/` | 로그인 불필요(로그인 상태면 `/` 로 303) | `h1` 텍스트 `새로운 계정 만들기`, `name="csrf_token"`, `name="username"`, `name="password1"` |
| 결과 목록 호환 경로 | `/results/` | 인증 검사 없음 | DOM 없음, `/bids/results/` 로 307 리다이렉트 |
| 결과 상세 호환 경로 | `/results/{pk}/` | 인증 검사 없음 | DOM 없음, `/bids/result/{pk}/` 로 307 리다이렉트 |
| 대시보드 단축 경로 | `/dashboard/` | 인증 검사 없음 | DOM 없음, `/` 로 302 리다이렉트 |
| 비교 단축 경로 | `/compare/` | 인증 검사 없음 | DOM 없음, `/bids/compare/` 로 307 리다이렉트 |

인증이 필요한 화면은 세션 쿠키 `bidbox_session`이 없으면 303으로 로그인 페이지로 이동합니다. 시드 계정으로 사람이 로그인할 때는 `/accounts/login/`에서 `#id_username`·`#id_password`를 채우고 CSRF 토큰이 포함된 폼을 제출합니다.

---

## 3. 자동 검증과 증거 게이트

| 항목 | 정본 | 규칙 |
| --- | --- | --- |
| 브라우저 여정 실행기 | `scripts/frontend_verify.py` | `tests/e2e` 의 여정 전체를 한 번만 실행합니다. 새 여정 파일은 자동으로 포함됩니다. 재시도하지 않으며 결과를 `.orca/evidence/frontend_verify.json`에 `FRONTEND_VERIFY_V1` 스키마로 남깁니다. 직렬 실행과 `pytest-xdist` 병렬 실행 모두 같은 여정 목록과 결과를 기록합니다. |
| 결과 수집 | `scripts/frontend_verify.py` | 실행기가 pytest 플러그인(`-p scripts.frontend_verify`)으로 여정별 `nodeid`·`outcome`을 임시 JSON 결과 파일에 기록하게 하고 그 파일을 정본으로 읽습니다. xdist worker 결과는 컨트롤러가 모아 기록합니다. 결과 파일이 없을 때만 `-v` 출력(직렬·`[gwN]` 병렬 줄 포함)을 보조로 읽습니다. |
| 시작 전 점검 | `scripts/frontend_verify.py` | `frontend/package.json` 은 있는데 `frontend/node_modules` 가 없으면 pytest 를 시작하기 전에 `npm --prefix frontend ci` 를 먼저 실행하라고 안내하고 종료 코드 1로 끝냅니다. React 여정 5건이 건너뛰어진 채 병합 게이트에서 막히는 일을 막습니다. |
| 증거 필드 | `scripts/frontend_verify.py` | `commit`, `tree`, `worktree_clean`, `executed_at`, 여정별 `nodeid`·`outcome`, `failure_screenshots`, `exit_code` |
| 공통 증거 공유 | `scripts/frontend_verify.py --record` | `git rev-parse --git-common-dir` 기준 `.cache/frontend_verify_evidence.json`에도 같은 증거를 씁니다. 여러 워크트리의 main 병합 게이트가 같은 파일을 봅니다. |
| 병합 게이트 | `scripts/premerge_frontend_verify_gate.py` | `main` 대상에서 `MERGE_HEAD`가 있으면 commit source가 `merge`가 아니거나 누락돼도(예: `git commit -m`으로 병합 마무리) 병합으로 보고 검사합니다. 화면 경로(`frontend/`, `src/app/templates/`, `src/app/static/`, `src/app/api/ui.py`, `src/app/main.py`)가 바뀌면 공통 증거의 `tree`가 `MERGE_HEAD`의 tree와 정확히 같고 `exit_code`가 0이며 `worktree_clean`이 `true`이고 `journeys`가 비어 있지 않으며 모든 여정 `outcome`이 `passed`일 때만 통과합니다. 증거 없음·tree 불일치·비정상 종료·dirty 트리·빈 여정·`passed`가 아닌 여정은 거부합니다. `MERGE_HEAD`가 없는 일반 커밋은 즉시 통과합니다. |
| 실패 스크린샷 | `tests/e2e/conftest.py` | 실패한 여정은 `test-results/{안전화한 테스트 이름}.png`와 `_trace.zip`을 남기며 실행기가 그 경로를 `failure_screenshots`에 기록합니다. |

실행 예:

```bash
uv run python scripts/frontend_verify.py --record
```

화면을 바꾼 브랜치는 병합 전에 `--record`로 공통 증거를 남기고, `main`에 병합할 때 `prepare-commit-msg` 훅의 게이트가 같은 tree인지 자동으로 확인합니다.

### 3.1 실패 판정 기준과 스크린샷 저장 위치

| 항목 | 기준 |
| --- | --- |
| 스크린샷 저장 위치 | 실패한 여정마다 `test-results/{안전화한 테스트 이름}.png` 전체 페이지 스크린샷과 `test-results/{안전화한 테스트 이름}_trace.zip` 트레이스 |
| 성공 판정 | 대상 여정이 모두 `passed`이고 `exit_code`가 0이며 `worktree_clean`이 `true` |
| 실패 판정 | `failed` 또는 `error` 여정이 하나라도 있거나, `exit_code`가 0이 아니거나, `journeys`가 비어 있음(pytest 종료 코드가 0이어도 0건이면 실패, Chromium 부재로 실행 불가한 경우도 실패) |
| 결과 수 불일치 | `ERROR collecting` 같은 수집 오류가 있거나, 기록한 여정 수가 pytest 마지막 요약의 결과 수와 다르면 `exit_code`를 0이 아닌 값으로 기록 |
| 재시도 규칙 | 실패한 여정을 다시 실행해 통과로 바꾸지 않음. 실패 `outcome`과 스크린샷 경로를 증거에 그대로 기록 |

### 3.2 빌더 완료 조건과 리뷰어 확인

| 역할 | 완료 조건 |
| --- | --- |
| 화면을 바꾼 빌더 | `worker_done` 전에 `uv run python scripts/frontend_verify.py --record`를 실행하고 증거 경로와 여정별 결과를 `ORCA_WORKER_DONE_V2` 보고서에 남김 |
| 리뷰어 | 증거의 `tree`가 리뷰 대상 `HEAD`의 tree 해시와 같은지 확인하고 `worktree_clean`·`exit_code`·여정별 `outcome`을 함께 확인 |
| 모든 빌더 | 화면을 바꾸지 않았더라도 시험·문서·게이트 변경이 있으면 검증 명령 결과를 보고서에 남김 |
