# refac_bid_box — Agent Guidelines (정본)

> **작성일**: 2026-07-31
> **수정일**: 2026-12-30
> **버전**: v0.3.1
> 에이전트 공유 **단일 진실 원천**.
> 규칙 편집은 이 파일만, 상세는 `docs/ops/multi_agent_setup.md` 참조.

---

## 0. 에이전트 부트스트랩 모드

모든 에이전트는 본 `AGENTS.md`를 단일 진실 원천으로 자동 로드한 후, 자신의 역할(Role)에 맞는 최소 문맥만 선택하여 시작합니다. 상세 절차는 [`docs/ops/multi_agent_setup.md`](docs/ops/multi_agent_setup.md#311-에이전트-부트스트랩-모드-상세-절차)를 참조하십시오.

### 0.1 Coordinator 모드
- [`docs/context/CURRENT_STATE.md`](docs/context/CURRENT_STATE.md)와 작업에 필요한 스킬 1개만 로드합니다.

### 0.2 Orca Worker 모드
- 코디네이터가 주입한 **`ORCA_TASK_CAPSULE_V2`가 해당 작업 문맥의 정본**입니다. Capsule 외 문서 재독을 금지하며 허용 파일 범위만 다룹니다.

### 0.3 Reviewer 모드
- Task Capsule, 변경 파일 목록, `git diff`, acceptance criteria, 테스트 결과 요약만 좁게 검토하며 전체를 탐색하지 않습니다.

### 0.4 Standalone 모드
- Orca 조율 외 단독 에이전트로 전체 프로젝트 작업을 수행할 때만 선택형 컨텍스트 인덱스인 [`SKILLS.md`](SKILLS.md)를 참조합니다.

---

## 1. 프로젝트 개요

refac_bid_box는 기존 `bid_box`(Django 5.1.6 모놀리식)를 리팩토링하는 저장소입니다. 공공조달 입찰 데이터 수집·분석, 하이브리드 RAG 챗봇, AI 낙찰가 예측, 재학습 MLOps를 통합합니다.

본 저장소는 **완성도 있는 서비스**를 목표로 하며, 학습·발표 목적이 아니라 실제 서비스 품질이 판단 기준입니다. **최적화와 고도화가 최우선 사항**이며 상세는 [`SKILLS.md`](SKILLS.md)를 따릅니다.

**3대 리팩토링 목표:**

| 목표 | 핵심 |
| --- | --- |
| G1. 데이터 무손실 | DB 행 수·스키마 100% 보존, 모델 가중치·벡터DB 무결성 |
| G2. 크로스 플랫폼 | macOS/Windows 동일 환경 (Docker + Makefile) |
| G3. 스택 최적화 | 레이턴시·정합성 개선, 비동기화, train/serve skew 해결 |

G3 는 상시 과제이며, 기능 동작만으로 완료가 아니라 실측으로 성능을 확인해야 완료입니다.

**핵심 업종 우선**: 서비스 대상은 파견·경비·위생관리·유료직업소개·시설관리 5개 업종입니다. 순위는 이 업종 공고 효과로 정하고, 그 밖 계열만의 과업은 사용자 승인 후 착수합니다(`industry_scope` 게이트).

---

## 2. 기술 스택 (확정)

| 영역 | 기술 | 비고 |
| --- | --- | --- |
| 백엔드 | FastAPI (ASGI) | 비동기 I/O, Pydantic v2 |
| DB | MySQL 8 (Docker) | 이중화 제거, 스키마 100% 보존 |
| 캐시 | Redis | 파일/locmem 캐시 대체 |
| 검색 엔진 | Meilisearch | Compose 필수. `MEILI_ENABLED` 제어, 목록 읽기 모델 전용 |
| 태스크 큐 | Arq (asyncio + Redis) | 경량 비동기 큐 |
| ML | LightGBM, CatBoost, sklearn | 기존 스택 유지 |
| 벡터DB | ChromaDB, bge-m3 임베딩 | `bidding_kb` 스냅샷 보존 |
| LLM | Ollama gemma4:e2b, Google Gemini (대체) | 의도 분류, 요약, RAG |
| 프런트엔드 | React 19 + Vite 6 (npm) | `frontend/` |
| 패키지 관리 | uv + pyproject.toml | pip 대체 |
| 컨테이너 | Docker + docker-compose | 크로스 플랫폼 표준 |


---

## 3. 코딩 규칙

1. **언어**: 응답·아티팩트는 한국어 존댓말, 코드·변수·환경변수명은 영어.
2. **이모지 금지**: 코드 주석·커밋 메시지·문서에 금지.
3. **경로**: 파일 참조는 **프로젝트 루트 기준** 상대 경로.
4. **의존성**: 새 라이브러리는 사전 합의 후 `pyproject.toml` 기록.
5. **데이터 보존**: 기존 DB 테이블명·컬럼명·타입 변경 금지.
6. **특징 단일화**: 학습·추론 특징은 `src/ml/features.py` 단일 함수만.
7. **간결한 코드**: 불필요한 주석 없이 의도를 드러내게 작성.
8. **TDD 순서**: 동작 변경은 Red(구현 전 실제 진입점 최소 반례 시험의 의도한 단언 실패, 기존 시험 재사용 가능) → Green(최소 구현 뒤 같은 시험 통과) → Refactor(정리 뒤 같은 시험·회귀 재검증). 환경·수집·import 오류는 증거 아님.
9. **TDD 증거**: 기준 커밋·시험명·명령·시각·실패 이유·통과 결과의 실행 로그를 남김. 예외는 `tdd: exempt(사유)`로 사전 기록.

---

## 4. Orca 다중 섹션 조율 규칙

같은 파일·브랜치·작업 트리나 병합·검증·공유 자원 의존 작업은 `orca-section-coordination` 스킬을 먼저 씁니다. 격리 작업 트리 독립 작업은 제외, 상세는 `docs/ops/multi_agent_setup.md`.

1. 작업은 Orca Run에 바인딩하고 섹션을 Task로 등록합니다.
2. 선행 작업·병합·검증·공유 자원(Docker/DB/색인/ML 학습)은 Task 의존성으로 명시.
3. 후속 섹션은 선행 Task의 검증된 `worker_done` 전 시작 금지. 터미널 출력·구두 보고로 완료·병합·시작 선언 불가.
4. 워커는 검증 결과·변경 파일·차단 사유를 담은 `worker_done`으로 종료. 코디네이터는 기록 확인 뒤에만 후속 Task Dispatch.
5. 한 브랜치·작업 트리·공유 자원 동시 쓰기 금지, 독립 작업만 병렬 Dispatch.
5.1. **동시 쓰기 워커는 3대 이하**(읽기 전용 제외). 상한 도구·예외는 위 문서를 따릅니다.
6. **완료 세션은 즉시 회수합니다.** Task 완료 시 병합 대기 없이 워커 터미널을 회수, 절차·감사 도구는 위 문서를 따릅니다.
7. Orca 런타임을 못 쓰면 조율을 시작하지 말고 차단 원인을 사용자에게 보고. 진행 중 작업은 중단하지 않되 상태 선언은 멈춤.
8. **검증은 완료 순서대로 병렬 실행**: 워커 종료 즉시 Level 1 게이트·리뷰어 Dispatch를 시작, `main` 병합만 직렬.
9. **Dispatch 워커는 감시 대상**. 보고 전 감시 도구로 확인하고 사람 개입 차단 시 후속 Dispatch를 중단.
10. **품질 신호**: main CI 장기 실패 중 병합 중지(`CI_REPAIR_REASON`만 복구), 핵심 경로 `risk: high`, 리뷰어 교체 전 eval, 개선은 `scripts/flow_metrics.py` 최장 대기.
11. **TDD 책임**: 코디네이터는 발급 전 Intent에 `tdd: required`를 명시하고 Capsule에 순서·반례·증거·수락 기준을 확인. 예외는 `tdd: exempt(사유)` 사전 기록·검토.
12. 리뷰어·코디네이터는 실행 로그·변경 순서를 사후 대조하고 `worker_done`은 기존 형식으로 증거 위치를 참조. 사후 비교는 별도 기록하며, 게이트 11은 기준 실패·수정 통과만 검사하므로 선실패 증명 누락 시 완료 판정을 보류.

## 5. 커뮤니케이션 규칙

- 응답은 한국어 존댓말로 작성.
- 복잡한 변경이나 설계 결정은 사전에 제안하고 합의 후 진행.
- 파일 경로는 `file_path:line_number` 형식으로 참조 (클릭 가능).
- 코디네이터 모델: 기본값은 Codex `gpt-5.6-terra` + `medium`이며, 변경 시 `MODEL_CHANGE_NOTICE`가 필요합니다 (`gpt-5.6-sol` + `high`는 사용자 사전 승인 필수). 상세는 [`docs/ops/multi_agent_setup.md`](docs/ops/multi_agent_setup.md)를 따릅니다.
- 워커 모델 배정: 실행 정본은 [`scripts/orca_model_router.py`](scripts/orca_model_router.py)의 `TIER_POLICY`를 따르며(리뷰어-빌더 계열 분리), 기본값 이탈 시 `WORKER_MODEL_NOTICE`를 남깁니다. 상세는 [`docs/ops/multi_agent_setup.md`](docs/ops/multi_agent_setup.md)를 참조하십시오.

---

## 6. Git 규칙

본 저장소는 **1인 작업**입니다. 리뷰어가 없으므로 Pull Request 절차를 두지 않습니다.

- **Pull Request 를 만들지 않습니다.** 작업 브랜치에서 커밋·푸시한 뒤 담당자 확인을 거쳐 `main` 에 직접 병합합니다.
- `main` 에 곧바로 커밋하지 않습니다. 변경은 항상 작업 브랜치에서 시작합니다.
- 병합은 `git merge --no-ff` 로 수행해 작업 단위를 이력에 남깁니다.
- 병합 전 필수 확인: 테스트 전량 통과, `python scripts/validate_agent_rules.py` 통과.
- 커밋 메시지: `type: subject` 형식 (예: `feat: 재학습 트레이너 추가`).
  - type: `feat`, `fix`, `docs`, `refactor`, `chore`, `test`, `ci`, `merge`
  - subject 는 한국어 필수입니다. `scripts/validate_commit_message.py` 가 기계로 검사합니다.
- 상세는 [`docs/ops/git_branching_strategy.md`](docs/ops/git_branching_strategy.md).

---

## 7. 금지 행위 (절대)

1. 코드 주석, 커밋 메시지, 문서 내 이모지 사용
2. 영어로 대화 응답이나 아티팩트 작성 (코드/변수명 제외)
3. 사전 허가 없이 새로운 Python 라이브러리 추가
4. `.env` 파일의 실제 값을 코드나 문서에 노출
5. 기존 DB 테이블/컬럼명·타입 변경 (데이터 무손실 원칙 위반)
6. 학습·추론 특징 생성 로직을 분리하여 작성 (train/serve skew 유발)
7. `main` 브랜치에서 직접 작업·커밋 (병합은 작업 브랜치를 거칠 것)
8. Pull Request 생성 (1인 작업이므로 불필요)
9. 마이그레이션 검증 없이 다음 Phase 진행
10. **4장 적용 대상인** 섹션 작업을 Run·Task·`worker_done` 기록 없이 완료·병합·인수인계되었다고 표현 (겹치는 파일·자원·순서가 없는 독립 작업은 대상이 아님)
11. `completed` Task 의 워커 터미널·하위 세션을 회수하지 않은 채 다음 작업을 진행하거나 조율이 끝났다고 보고 (병합 대기는 회수 보류 사유가 아님)

---

## 8. 문서화 표준

마크다운 위계(`#`/`##`/`###`), 구분선(`---`), 표 우선, Mermaid 다이어그램, 메타데이터 블록(`>`)을 준수합니다. 상세는 [`SKILLS.md`](SKILLS.md)의 DOCUMENTATION & FORMATTING RULES 섹션을 참조하십시오.

---

## 9. 스킬 인덱스 (Phase 0~7)

| 스킬명 | Phase | globs / 경로 | 핵심 기능 |
| --- | --- | --- | --- |
| `foundation-setup` | Phase 0 | `.agents/skills/foundation-setup/` | uv, Makefile, Docker, CI, 린터 설정 |
| `data-preservation` | Phase 1 | `.agents/skills/data-preservation/` | DB 덤프, 가중치 체크섬, ChromaDB 백업 |
| `infrastructure-setup` | Phase 2 | `.agents/skills/infrastructure-setup/` | DB ORM 이식, Redis 캐시, 비동기 큐 |
| `application-migration` | Phase 3 | `.agents/skills/application-migration/` | 백엔드 API 이식, 거대 모듈 분할, async/await |
| `inference-rag-opt` | Phase 4 | `.agents/skills/inference-rag-opt/` | 싱글톤·가중치 외부화·RAG 캐싱 |
| `retraining-pipeline` | Phase 5 | `.agents/skills/retraining-pipeline/` | 단일 특징 features.py, trainer, ml_registry, PSI 모니터링 |
| `servc-model-tuning` | 상시 | `.agents/skills/servc-model-tuning/` | 용역 모델 성능 개선. 기각 목록·쌍대 검정·측정 함정 |
| `frontend-streaming` | Phase 6 | `.agents/skills/frontend-streaming/` | SSE/WebSocket 스트리밍, React UI |
| `frontend-verify` | 공통 | `.agents/skills/frontend-verify/` | 시드·링크·증거 게이트 |
| `validation-cutover` | Phase 7 | `.agents/skills/validation-cutover/` | E2E·P95·컷오버 |
| `project-orchestrator` | 운영 | `.agents/skills/project-orchestrator/` | 도커 시동·헬스체크·무손실·벤치마크 |
| `platform-health-checklist` | 운영 | `.agents/skills/platform-health-checklist/` | 기능·성능·무손실 점검표 |
| `windows-onboarding` | 공통 | `.agents/skills/windows-onboarding/` | Windows 설치 점검·데이터 확보·웹 실행 |
| `web-platform-launch` | 공통 | `.agents/skills/web-platform-launch/` | Docker 서버 기동·준비 대기·브라우저 열기·종료 |
| `git-workflow` | 공통 | `.agents/skills/git-workflow/` | 커밋 규약, pre-commit, 브랜치 병합 |
| `orca-section-coordination` | 공통 | `.agents/skills/orca-section-coordination/` | Orca Run·Task 의존성·공유 자원·완료 검증 |

---

## 10. 개발 원칙 10가지 (상세 [`docs/ops/dev_principles.md`](docs/ops/dev_principles.md))
1. 큰 일을 통째로 맡기고 목표와 우선순위를 문단으로 적는다.
2. 조율자 하나가 나머지를 돌리고 사람 호출 조건을 적는다.
3. 스스로 검증할 앱: 시드 고정·시드 DB·테스트 사용자·직행 링크·verify 스킬.
4. 측정 가능한 목표·증거·불변 조건(시험은 워커가 못 고침).
5. 취향은 직접 써보는 아티팩트로 결정한다.
6. 맥락 없는 리뷰어가 반박, 3라운드 초과면 접근 재검토.
7. 상태 머신은 TLA+, 성질은 Lean, 부담되면 속성 기반 시험.
8. 완료 기준이 서면 CI·무인 실행으로 넘기고 필수 검사와 비밀 키 최소화.
9. 압축 뒤에도 이어지게 목표·결정 이유·실패한 시도·다음 할 일 기록.
10. 같은 문제 두 번이면 린트·게이트로, 반복 프롬프트는 예약 작업으로.
