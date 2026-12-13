# 웹 화면 AI 티 및 사용 방해 문제 진단 (1단계)

> **작성일**: 2026-12-13
> **단계**: 1단계 (진단)
> **대상**: 핵심 4개 업종(파견·경비·위생관리·유료직업소개) 사용자 주요 화면 9개
> **원칙**: 기능 문제 우선, 시각 문제 후순위. 브랜드색(`#0073E6`), 레이아웃 구조, 내비게이션은 유지.

---

## 1. 캡처 및 측정 범위 요약

9개 대상 경로를 너비 375·768·1280·1920px 및 1280px 200% 확대 조건으로 점검하였다.

- **실측 완료(비로그인 접근 가능)**: `/accounts/login/`, `/accounts/signup/` (운영 앱 및 격리 SQLite 인스턴스 `8100` 에서 동일 결과 확인, 375px 가로 넘침 없음).
- **미확인(로그인 필요 — 격리 인스턴스 리다이렉트)**: `/`, `/bids/`, `/bids/{pk}/`, `/bids/results/`, `/bids/compare/`, `/bids/dashboard/`, `/chatbot/` 은 격리 DB에 사전 로그인 계정이 없어 `/accounts/login/?next=...` 로 리다이렉트되었다. 해당 7개 화면은 템플릿·스크립트 정적 분석으로 대체하였다.
- **참고**: 운영 앱(`8000`)에서 `/chatbot/` 은 404 반환(`src/app/api/ui.py:804` 의 `require_chatbot_ui_access` 의존성 조건).

---

## 2. 화면별 문제 표 (기능 문제 우선)

| 화면 | 너비 | 구분 | 문제 | 근거 (파일:줄 또는 측정값) | 심각도 | 단계 |
| --- | --- | --- | --- | --- | --- | --- |
| `/`, `/bids/`, `/bids/{pk}/` | 전체 | 기능 | API/fetch 실패 시 원인·다음 행동 없는 막연한 오류 문구 또는 `alert()` 사용 | `src/app/templates/bids/detail.html:2736`, `src/app/static/js/doc-autofill.js:228` | 높음 | 3 |
| `/bids/compare/` | 전체 | 기능 | 비교 요청 실패 시 `HTTP {status}: 요청 처리에 실패했습니다.` 만 throw 하여 UI 복구 안내 부재 | `src/app/templates/bids/compare.html:266` | 높음 | 3 |
| `/chatbot/` | 전체 | 기능 | SSE/세션/승인 요청 실패 시 원인 코드·재시도 버튼 없이 일반 오류 문구만 출력 | `src/app/static/js/chat.js:1090,1096,1149,1184,1225,1278,1283` | 높음 | 3 |
| `/accounts/login/` | 전체 | 기능 | 대비 4.5:1 미만 글자 다수, 레이블 없는 아이콘 버튼 존재, `alert()` 오류 표시 | 실측: 대비 미달 9/22, 이름 없는 버튼 1, `src/app/templates/accounts/login.html:124,127` | 높음 | 3 |
| `/accounts/signup/` | 전체 | 기능 | 대비 4.5:1 미만 글자 다수, 레이블 없는 아이콘 버튼 2개, `alert()` 오류 표시 | 실측: 대비 미달 10/76, 이름 없는 버튼 2, `src/app/templates/accounts/signup.html:473,476` | 높음 | 3 |
| `/accounts/login/`, `/accounts/signup/` | 전체 | 기능 | 12px 미만 극소 글자 사용으로 가독성 저하 | 실측: 12px 미만 5개, `src/app/templates/accounts/signup.html:55,266` | 중간 | 2 |
| `/bids/{pk}/` | 전체 | 기능 | 12px 미만 극소 글자 다수 집중 (배지·주석·보조 라벨) | 정적 실측: `text-[8~11px]` 79건 (`src/app/templates/bids/detail.html:295,330,368` 등) | 중간 | 2 |
| `/`, `/bids/`, `/bids/results/`, `/bids/compare/`, `/bids/dashboard/` | 전체 | 기능 | 미확인(로그인 필요) — 정적 분석상 `base.html` 공통 내비게이션에 `text-[10px]` 및 `focus-visible` 미비 | `src/app/templates/base.html:75,103,120,155,183,199` | 중간 | 2 |
| `/`, `/chatbot/`, `/bids/{pk}/` | 전체 | 시각 | 브랜드색(`#0073E6`) 외 인디고·보라 강조색 혼용 | `src/app/templates/index.html:74`, `src/app/templates/chatbot/chat.html:609-610`, `frontend/src/App.tsx` | 낮음 | 2 |
| `/`, `/bids/{pk}/`, `/chatbot/` | 전체 | 시각 | 장식용 AI/별 아이콘(`fa-robot`, `fa-wand-magic-sparkles`, `fa-star`) 사용 | `src/app/templates/base.html:98,178`, `src/app/templates/bids/detail.html:657,750,791,860` | 낮음 | 2 |
| 전체 화면 | 전체 | 시각 | `transition-all` 남용(74건) 및 모서리·굵기 단계 파편화 | 정적 실측: `transition-all` 74건, `font-black/extrabold` 40건, `rounded-lg/xl/sm/md/2xl` 혼재 | 낮음 | 2 |
| 전체 화면 | 전체 | 시각 | Tailwind 4 + daisyUI 4 + Bootstrap 5 동시 적재로 스타일 충돌·번들 비대 | `src/app/templates/base.html:15`, `src/app/static/css/tailwind.input.css:8,72` | 낮음 | 4 |

---

## 3. 2단계: 디자인 토큰 통일안

### 3.1 글자 크기 단계 (12px 미만 194건 대응표)

기존 `text-[8~11px]` 194건(`detail.html` 79건, `signup.html` 19건, `mypage_edit.html` 19건, `base.html` 17건, `chat.html` 16건, `index.html` 15건, `result_detail.html` 13건, `compare.html` 6건, `list.html` 6건, `results.html` 4건)을 아래 4단계 토큰으로 치환한다. 12px 미만은 폐지한다.

| 기존 클래스 | 건수 | 제안 토큰 | 실제 크기 | 용도 |
| --- | --- | --- | --- | --- |
| `text-[8px]`, `text-[9px]`, `text-[10px]`, `text-[11px]` | 194 | `text-xs` | `12px` (0.75rem) | 배지, 보조 라벨, 폼 오류 메시지, 캡션 |
| (유지) | - | `text-sm` | `14px` (0.875rem) | 본문, 표 셀, 입력창, 버튼 |
| (유지) | - | `text-base` | `16px` (1rem) | 강조 본문, 카드 소제목 |
| (유지) | - | `text-lg` / `text-xl` | `18px` / `20px` | 섹션 제목, 페이지 제목 |

### 3.2 굵기·모서리·전환·강조색 규칙

| 항목 | 현재 상태 | 2단계 통일안 |
| --- | --- | --- |
| 글자 굵기 | `font-normal`, `font-medium`, `font-semibold`, `font-bold`, `font-extrabold`, `font-black` (40건) 혼재 | **2단계만 사용**: 본문 `font-normal`(400), 강조/제목 `font-semibold`(600) 또는 `font-bold`(700) |
| 모서리 (`rounded`) | `sm`(45), `md`(27), `lg`(161), `xl`(43), `2xl`(4) 혼재 | **2단계만 사용**: 입력/버튼/배지 `rounded-lg`(8px), 카드/모달 `rounded-xl`(12px) |
| 전환 (`transition`) | `transition-all` 74건 | `transition-colors` 또는 `transition-opacity` 로 제한 (레이아웃 속성 전환 금지) |
| 강조색 | `indigo-*`, `violet-*`, `purple-*` 그라디언트 10건 | 브랜드 `primary` (`#0073E6`, `var(--h-primary)`) 및 `primary-light` 로 일원화 |
| 장식 아이콘 | `fa-robot`, `fa-wand-magic-sparkles`, `fa-star` 6건 | 기능 의미가 없는 장식 아이콘 제거, 필요 시 상태 텍스트·단순 아이콘(`fa-circle-info` 등)으로 대체 |

---

## 4. 3단계: 문구·상태·접근성 수정 목록

| 위치 | 현재 문구 / 동작 | 제안 문구 / 동작 |
| --- | --- | --- |
| `src/app/templates/accounts/login.html:124,127` | `alert(err.detail \|\| '로그인에 실패했습니다.')` / `alert('서버 통신 오류가 발생했습니다.')` | 인라인 오류 배너에 원인(아이디·비밀번호 불일치 또는 서버 연결 실패)과 재시도 안내 표시 |
| `src/app/templates/accounts/signup.html:473,476` | `alert(err.detail \|\| '회원가입에 실패했습니다.')` / `alert('서버 통신 오류가 발생했습니다.')` | 인라인 오류 배너에 실패 필드·원인 및 수정 후 재제출 안내 표시 |
| `src/app/templates/bids/detail.html:2736` | `'추천가 계산 중 오류가 발생했습니다.'` | `'추천가 계산 요청이 실패했습니다. 입력값을 확인한 뒤 다시 시도해 주세요.'` + 재시도 버튼 |
| `src/app/static/js/doc-autofill.js:228` | `'문서를 읽는 중 문제가 생겼습니다. 잠시 후 다시 시도하십시오.'` | `'문서 파싱에 실패했습니다. 파일 형식(PDF/HWP)과 크기를 확인한 뒤 다시 올려 주세요.'` |
| `src/app/templates/bids/compare.html:266` | `throw new Error('HTTP ...: 요청 처리에 실패했습니다.')` | 비교 표 영역에 오류 상태 카드와 `다시 불러오기` 버튼 렌더링 |
| `src/app/static/js/chat.js:1090,1096,1149,1184,1225` | `'알 수 없는 오류'`, `'잠시 후 다시 시도해 주세요.'` | HTTP 상태/오류 코드 표시 + `새로고침` 또는 `재전송` 액션 버튼 제공 |
| `frontend/src/App.tsx:273,288,309` | `'응답 생성에 실패했습니다. 잠시 후 다시 시도해 주십시오.'` | 실패 원인(네트워크/서버 응답 지연) 구분 및 재시도 버튼 제공 |
| 로그인·회원가입 아이콘 버튼 | `aria-label` 없는 버튼 (로그인 1건, 회원가입 2건) | 모든 아이콘 전용 버튼에 한국어 `aria-label` 부여 (예: `비밀번호 보기`, `창 닫기`) |
| 대비 미달 텍스트 | 로그인 9/22건, 회원가입 10/76건 (4.5:1 미만) | `text-slate-400` 등 저대비 회색을 `text-slate-600` 이상으로 상향 (WCAG AA 4.5:1 충족) |

---

## 5. 4단계: daisyUI · Bootstrap 사용처 및 제거 순서안

### 5.1 주요 사용처

| 프레임워크 | 주요 클래스 / 컴포넌트 | 확인된 파일 |
| --- | --- | --- |
| daisyUI 4 | `vendor/daisyui/4.12.23/full.min.css`, `modal-box`, `modal-backdrop` | `src/app/templates/base.html:15,321,379` |
| daisyUI / 커스텀 혼용 | `badge`, `badge-gray`, `badge-blue`, `badge-green`, `badge-amber`, `badge-red`, `badge-indigo` | `src/app/templates/bids/list.html`, `detail.html`, `results.html` |
| Bootstrap 잔재 | 일부 폼/모달 유틸리티 | `src/app/templates/base.html` 및 하위 템플릿 |

### 5.2 제거 순서안

1. **1차**: `base.html:321,379` 의 daisyUI `modal-box` / `modal-backdrop` 을 순수 Tailwind + `<dialog>` 네이티브 스타일로 치환.
2. **2차**: `list.html`, `detail.html`, `results.html` 의 `.badge` 클래스를 `tailwind.input.css` 의 단일 컴포넌트 클래스(`.h-badge-*`)로 통합.
3. **3차**: `base.html:15` 의 `vendor/daisyui/4.12.23/full.min.css` 링크 제거 및 `tailwind.input.css:8,72` 의 daisyUI 호환 주석·우회 코드 정리.

---

## 6. 단계별 수용 검증 방법

| 단계 | 검증 대상 | 검증 방법 |
| --- | --- | --- |
| 2단계 (토큰) | `body *` 계산 스타일 (`fontSize`, `fontWeight`, `borderRadius`, `transitionProperty`) | Playwright 로 `fontSize < 12` 0건, `transitionProperty === 'all'` 0건, `indigo-*` 클래스 0건 확인 |
| 3단계 (문구·접근성) | 오류 배너, `button` / `a[role=button]`, 텍스트 대비 | Playwright 로 `unlabeledButtons === 0`, `lowContrast === 0`, API 500 모킹 시 인라인 오류·재시도 버튼 표시 확인 |
| 4단계 (프레임워크 정리) | `base.html` `<link>` 및 전체 템플릿 | `daisyui` / `bootstrap` 문자열 grep 0건, 기존 링크·폼·버튼(`h-btn`, `<dialog>`) 시각 회귀 없음 확인 |
