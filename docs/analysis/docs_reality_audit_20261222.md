# 문서 실재성 대조 검사 도구 구축 및 어긋남 목록

> **작성일**: 2026-12-22
> **수정일**: 2026-12-23
> **작성자**: Orca Worker `term_a609f22a-fa50-4ebb-b59e-e4b14a227fb1`
> **Task ID**: `task_d7257bbc5da6` (재작업 `task_46707b4debb7`)
> **검사 도구**: `scripts/validate_doc_reality.py`
> **기준 목록**: `config/doc_reality_baseline.json`
> **회귀 시험**: `tests/test_validate_doc_reality_20261222.py`

---

## 1. 요약

문서 인라인 코드가 가리키는 저장소 경로, make 대상, 환경변수 이름, docker compose 서비스 이름이 실제 저장소에 있는지 대조하는 결정론적 검사 도구를 추가했습니다. 현재 유효 문서 237개를 검사했고, 문서:라인 단위 어긋남 67건(고유 문서·대상 43건)을 찾았습니다. 이 43건은 `config/doc_reality_baseline.json` 에 기준 목록으로 저장했으며, 지금 상태에서 검사 도구는 종료 코드 0으로 통과합니다. 새 어긋남이 추가되면 종료 코드 1로 실패합니다.

| 구분 | 문서:라인 건수 | 고유 기준 항목 | 대표 사례 |
| --- | --- | --- | --- |
| `path` | 57 | 37 | `docs/design/employer_disclosure_leads_design_20261130.md` 의 아직 없는 신규 모듈 경로 |
| `compose_service` | 6 | 2 | `docs/ops/secret_rotation_runbook.md` 의 `web`, `meili` |
| `env_var` | 3 | 3 | `AUTH_PASSWORD_VALIDATORS`, `BIDBOX_DB_BACKEND`, `GC_MODE` |
| `make_target` | 1 | 1 | `docs/ops/uvicorn_worker_scaling_candidate_20260813.md` 의 `make run` |
| 합계 | 67 | 43 | 운영 조치 필요 3건, 문서 상태 정리 권고 다수 |

실제 저장소 검사 소요 시간은 `uv run python scripts/validate_doc_reality.py --json` 기준 1초 미만(uv 기동 포함 약 0.6초)이었습니다. 60초 제한을 크게 밑돌며, 회귀 시험에서도 60초 이내 통과를 단언합니다.

---

## 2. 검사 도구

### 2.1 검사 대상과 제외 범위

| 구분 | 내용 |
| --- | --- |
| 검사 문서 | `README.md`, `AGENTS.md`, `SKILLS.md`, `docs/ops/**/*.md`, `docs/design/**/*.md`, `docs/context/**/*.md`, `.agents/skills/**/*.md` |
| 제외 문서 | `docs/analysis`, `docs/handoff`, `docs/archive` (당시 기록이므로 현재 정합성 검사 대상에서 제외) |
| 검사 위치 | 펜스 코드 블록은 제외하고 인라인 코드 스팬만 검사 |
| 무시 표식 | 해당 줄 또는 바로 이전 줄에 `command-reality-ignore` 가 있으면 검사에서 제외 |
| 런타임 경로 | 존재하지 않는 경로가 `git check-ignore` 에 걸리면 런타임·gitignore 산출물로 보아 어긋남에서 제외 (예: `.orca/`, `data/feature_store/`, `frontend/dist/`, `docker/secrets/`). git 정보가 없는 사본에서는 저장소 루트 `.gitignore` 를 직접 읽어 같은 판정을 수행하고, `.gitignore` 도 읽을 수 없으면 경로 누락을 신고하지 않고 건너뛴 수를 보고 |
| 경고 표시 | compose YAML 을 읽거나 해석하지 못하거나, 문서가 참조한 compose 파일이 없거나, 문서 파일을 읽지 못하면 표준오류로 경고를 출력하고 `warnings` 와 `skipped_*` 통계에 남김 |

### 2.2 검사 규칙

```mermaid
flowchart LR
    A["유효 문서 인라인 코드"] --> B["저장소 경로"]
    A --> C["make 대상"]
    A --> D["환경변수 이름"]
    A --> E["docker compose 서비스"]
    B --> F{"실재 대조"}
    C --> F
    D --> F
    E --> F
    F -->|존재| G["통과"]
    F -->|부재| H{"기준 목록에 있는가"}
    H -->|있음| I["면제, 경고 없음"]
    H -->|없음| J["실패, 종료 코드 1"]
```

1. **저장소 경로**: 인라인 코드에서 `scripts/`, `src/`, `tests/`, `docs/`, `config/`, `frontend/`, `ops/`, `deploy/`, `docker/`, `migrations/`, `artifacts/`, `benchmarks/`, `ml_registry/`, `data/`, `.agents/`, `.orca/` 로 시작하는 경로를 뽑아 실제 파일·디렉터리 존재를 확인합니다. `<...>`, `{...}`, `*`, `...`, `YYYYMMDD` 같은 자리표시자와 `x.py`, `src/file` 같은 예시 토큰은 오탐 방지를 위해 건너뜁니다. 줄 번호·`#anchor`·모듈 속성 접미사(`scripts/foo.bar` 의 `.bar`)는 제거한 뒤 경로 본체를 봅니다.
2. **make 대상**: 인라인 코드의 `make <대상>` 토큰을 `Makefile` 의 실제 대상 집합과 대조합니다. `-C`, `-f` 등 값을 받는 옵션은 건너뜁니다.
3. **환경변수 이름**: `.env.example`, compose 파일, `BaseSettings` 필드, `os.getenv`/`os.environ`, `scripts/`, `src/`, `tests/`, `.github/workflows` 등 저장소 코드와 설정에 등장하는 대문자 식별자를 실제 이름으로 인정합니다. 문서에서는 `NAME=값`, `${NAME}`, `export NAME`, 환경변수 문맥의 대문자 토큰을 검사합니다. `FOO`, `VAR` 같은 자리표시자와 `ORCA_`, `CLINE_`, `GITHUB_`, `PYTHON` 등 외부 런타임 접두사는 오탐 방지를 위해 허용합니다.
4. **docker compose 서비스**: `docker compose`/`docker-compose` 명령의 `-f` 로 지정된 compose 파일(기본 `docker-compose.yml`)을 찾아 해당 파일의 `services` 키와 대조합니다. `up`, `logs`, `exec`, `run`, `ps` 등 서비스를 받는 하위 명령만 해석하고, 옵션 값과 셸 구분자를 건너뜁니다.
5. **판정 불가와 경고**: git 을 사용할 수 없으면 루트 `.gitignore` 패턴(디렉터리 패턴, `**`, 부정 패턴 `!`, 문자 클래스 포함)을 같은 규칙으로 적용합니다. git 과 `.gitignore` 를 모두 사용할 수 없으면 존재하지 않는 경로를 어긋남으로 신고하지 않고 `skipped_path_checks` 로 건너뛴 수를 셉니다. compose YAML 파싱 실패·누락, 문서 읽기 실패도 같은 방식으로 경고를 출력하고 `skipped_compose_refs`, `skipped_docs` 에 집계합니다.

### 2.3 실행 방법과 종료 코드

```sh
# 사람용 요약
uv run python scripts/validate_doc_reality.py

# JSON 결과(회귀 시험과 자동화용)
uv run python scripts/validate_doc_reality.py --json

# 현재 어긋남을 기준 목록으로 저장
uv run python scripts/validate_doc_reality.py --write-baseline
```

| 옵션 | 기능 |
| --- | --- |
| `--root PATH` | 저장소 루트 지정(기본값: 스크립트 상위 디렉터리) |
| `--baseline PATH` | 기준 목록 JSON 경로 지정(기본값: `config/doc_reality_baseline.json`) |
| `--json` | JSON 결과만 표준출력으로 출력 |
| `--write-baseline` | 현재 검출 결과를 기준 목록으로 저장 |
| `--quiet` | 사람용 요약 출력 생략 |

종료 코드는 0이면 새 어긋남 없음, 1이면 새 어긋남 있음, 2이면 저장소 루트나 기준 목록을 읽지 못한 도구 오류입니다. 기준 목록은 `(분류, 문서 경로, 대상)` 키의 집합이며 줄 번호를 포함하지 않습니다. 문서 편집으로 줄 번호가 밀려도 기존 기준 항목이 새 어긋남으로 오인되지 않습니다. 기준 목록에 있으나 현재는 사라진 항목은 `stale_baseline` 으로만 보고하며 실패 사유로 삼지 않습니다. JSON 결과에는 `ignore_source`(`git`, `gitignore`, `unavailable`, `not_needed`), `warnings`, `stats.skipped_docs`, `stats.skipped_path_checks`, `stats.skipped_compose_refs`, `stats.skipped_total` 이 포함되며, 사람용 요약에도 `건너뜀 N건` 이 표시됩니다.

### 2.4 검증

`tests/test_validate_doc_reality_20261222.py` 에서 다음 8가지를 검증했고 모두 통과했습니다.

1. 임시 저장소 픽스처에서 4개 분류의 어긋남을 모두 검출하고 정상 참조·제외 문서·`docs/analysis` 는 검출하지 않으며 종료 코드 1로 실패한다.
2. 기준 목록을 쓰면 기존 어긋남은 면제되어 종료 코드 0이 되고, 새 어긋남이 추가되면 그 항목만 `new_findings` 에 담겨 종료 코드 1이 된다.
3. `command-reality-ignore` 가 같은 줄과 바로 이전 줄에서 동작하고, 두 줄 위의 표식은 적용되지 않는다.
4. git 저장소가 아닌 사본에서 루트 `.gitignore` 의 디렉터리·부정·`**` 패턴을 적용해 무시 경로는 신고하지 않고 실제 누락만 신고한다.
5. `.gitignore` 를 읽을 수 없는 사본에서는 존재하지 않는 경로를 신고하지 않고 `skipped_path_checks` 와 사람용 `건너뜀` 건수로 보고한다.
6. compose YAML 파싱 실패 시 조용히 넘어가지 않고 표준오류 경고와 `skipped_compose_refs` 를 남긴다.
7. `git archive` 로 푼 사본과 일반 작업 트리의 검사 결과(`findings`, `new_findings`, `stale_baseline`, `scanned_docs`, `categories`, `skipped_total`)가 같다.
8. 실제 저장소 전체 문서 검사가 60초 이내에 끝나고 기준 목록 대비 새 어긋남이 없다.

### 2.5 2026-12-23 재작업 보강

- git 정보가 없는 `git archive` 사본에서 `.gitignore` 대상 경로를 없는 경로로 신고하던 문제를 루트 `.gitignore` 직접 해석으로 고쳤습니다. 실제 저장소 경로 판정 결과는 git 판정과 동일하며, `git archive` 사본과 일반 작업 트리의 결과 일치를 시험으로 고정했습니다.
- compose YAML 파싱 실패와 문서 읽기 실패, compose 파일 누락을 경고와 건너뜀 건수로 드러내 조용한 통과를 없앴습니다.
- 새 라이브러리 없이 표준 라이브러리만 사용하며, `main` 병합 뒤 검증 명령을 다시 실행했습니다.

---

## 3. 어긋남 목록

아래 43개 고유 항목은 2026-12-22 감사 당시 기록입니다. `문서:행` 은 실제 인라인 코드가 있는 줄 번호이며, 경로·명령·이름은 모두 이 저장소에서 실제로 존재하지 않는 것을 직접 확인했습니다.

> **2026-12-23 정리**: [고침] 18건은 문서를 고쳐 해소하고 [보관 이동] 18건은 문서를 `docs/archive/ops/` 로 옮겨 기준 목록에서 제거했습니다. 현재 기준 목록(`config/doc_reality_baseline.json`)에는 [그대로 둠] 7건만 남아 있습니다. 처리 내역은 [`docs_cleanup_20261223.md`](docs_cleanup_20261223.md) 에 있습니다. 아래 표의 [보관 이동] 문서 경로는 이동 후 위치로 표기하며, 인용한 줄 번호는 이동 전 원문 기준입니다.

### 3.1 운영 문서 — 즉시 수정 권장

| 구분 | 문서:행 | 대상 | 권장 조치 및 내용 |
| --- | --- | --- | --- |
| `compose_service` | `docs/ops/secret_rotation_runbook.md:49,61,69,77,92` | `web` | **[고침]** `docker-compose.prod.yml` 에 `web` 서비스가 없고 앱 서비스 이름은 `app` 입니다. 회전 절차 재시작 명령을 `app` 으로 정정해야 실제 실행에서 실패하지 않습니다. 같은 문서 본문의 "web, worker" 서술도 함께 정정하는 것이 좋습니다. |
| `compose_service` | `docs/ops/secret_rotation_runbook.md:69` | `meili` | **[고침]** `docker-compose.prod.yml` 의 검색 서비스 이름은 `meilisearch` 입니다. `meili` 를 `meilisearch` 로 정정해야 합니다. 본문의 "meili 컨테이너" 표현도 함께 정리하는 것이 좋습니다. |
| `make_target` | `docs/ops/uvicorn_worker_scaling_candidate_20260813.md:64` | `run` | **[고침]** `Makefile` 에 `run` 대상이 없습니다. `--reload` 로컬 실행 대상은 `Makefile:71` 의 `dev` 이므로 `make dev` 로 정정하거나, `run` 별칭이 필요하면 `Makefile` 에 추가해야 합니다. |

### 3.2 역사·회고 문장 — 문서 성격 확인 후 유지 또는 표기 정리

| 구분 | 문서:행 | 대상 | 권장 조치 및 내용 |
| --- | --- | --- | --- |
| `env_var` | `docs/context/current_state_history.md:357` | `GC_MODE` | **[그대로 둠]** 기각된 성능 실험 기록입니다. 현재 코드와 compose 가 읽는 이름은 `PREDICTION_GC_MODE` 이므로, 역사 기록으로 유지하려면 현행 변수명과 구분되는 옛 실험 표기임을 명확히 하고, 현행 설정 설명이면 `PREDICTION_GC_MODE` 로 정정해야 합니다. |
| `env_var` | `docs/design/REFACTORING_DESIGN.md:59` | `AUTH_PASSWORD_VALIDATORS` | **[그대로 둠]** 리팩토링 전 Django `.env` 문제점을 회고하는 문장입니다. 현행 코드에는 해당 설정이 없으므로 레거시 서술임을 표시하거나 그대로 역사 기록으로 두는 것이 적절합니다. |
| `env_var` | `docs/ops/environment_variables.md:113` | `BIDBOX_DB_BACKEND` | **[그대로 둠]** 이중화 제거 이력에서 폐지한 fallback 변수로 명시한 문장입니다. 폐지 사실을 설명하는 문맥이므로 문서 오류는 아니며 그대로 두어도 됩니다. |
| `path` | `docs/design/lwlt_missing_investigation_20260806.md:115` | `src/ml/lwlt_imputation.py` | **[그대로 둠]** 문서가 "구현했던 파일과 배선을 되돌렸다"고 명시한 대상입니다. 삭제된 파일을 회고하는 문맥이므로 그대로 두는 것이 적절합니다. |
| `path` | `docs/archive/ops/arq_branch_file_triage_20260814.md:28,87,185,198` | `docs/ops/harness_ci_guide.md` | **[보관 이동]** triage 문서가 폐기 권고한 문서입니다. 역사 기록으로 유지하거나, 현행 문서 목록에서 완전히 빠졌음을 상태로 표시하는 것이 좋습니다. |
| `path` | `docs/archive/ops/arq_worker_cutover_branch_verdict_20260826.md:42` | `docs/ops/harness_ci_guide.md` | **[보관 이동]** 폐기 권고된 과거 가이드 문서 참조입니다. 역사 판정 기록 문맥이므로 유지하거나 대체 문서 링크로 갱신합니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:32,114` | `docs/ops/harness_ci_guide.md` | **[보관 이동]** 위와 같은 폐기 문서 참조입니다. 판정 기록 문맥이므로 유지 가능합니다. |
| `path` | `docs/archive/ops/phase7_gate_and_stale_branch_audit_20260814.md:195` | `docs/ops/harness_ci_guide.md` | **[보관 이동]** 감사 기록의 폐기 문서 참조입니다. 유지 가능합니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:46,49,52` | `.agents/skills/codex-task-router/SKILL.md` | **[보관 이동]** 현재 제거된 스킬 디렉터리를 가리키는 과거 판정 기록입니다. 역사 기록으로 유지하거나 archive 표시를 권합니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:47,50,53` | `.agents/skills/codex-task-router/agents/openai.yaml` | **[보관 이동]** 위와 동일한 제거된 스킬 파일 참조입니다. 역사 기록 문맥입니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:48,51,54` | `.agents/skills/codex-task-router/references/routing-matrix.md` | **[보관 이동]** 위와 동일한 제거된 스킬 참조입니다. 역사 기록 문맥입니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:73,112` | `.agents/skills/codex-task-router/` | **[보관 이동]** 위와 동일한 제거된 스킬 디렉터리 참조입니다. 역사 기록 문맥입니다. |
| `path` | `docs/archive/ops/phase7_gate_and_stale_branch_audit_20260814.md:81` | `.agents/skills/codex-task-router/` | **[보관 이동]** 감사 기록의 제거된 스킬 디렉터리 참조입니다. 유지 가능합니다. |
| `path` | `docs/archive/ops/orca_v2_reviewer_sensitivity_20260815.md:23,174` | `scripts/_seeded_review_probe.py` | **[보관 이동]** 과거 리뷰 민감도 실험 스크립트가 현재 저장소에 없습니다. 실험 기록 문맥이면 유지하고, 재현 가능해야 한다면 스크립트 복원 여부를 결정해야 합니다. |

### 3.3 설계 문서 — 미구현 파일 또는 이전 구조 참조

| 구분 | 문서:행 | 대상 | 권장 조치 및 내용 |
| --- | --- | --- | --- |
| `path` | `docs/design/FRONTEND_DECISION.md:78` | `src/app/templates/bids/dashboard.html` | **[고침]** 현재 `src/app/templates/bids/` 에 `dashboard.html` 이 없습니다. 화면 구조가 바뀌었으면 실제 템플릿·React 구성으로 갱신해야 합니다. |
| `path` | `docs/design/FRONTEND_DECISION.md:146` | `config/urls.py` | **[고침]** FastAPI 전환 전 Django 라우팅 파일 경로입니다. 현행 라우터 구조(`src/app/api/`) 기준으로 갱신하거나 역사 설계 문서임을 표시하는 것이 좋습니다. |
| `path` | `docs/design/copilot_credit_plan_20261203.md:56,245,312,404` | `src/app/templates/bids/strategy_print.html` | **[고침]** 설계 문서가 기대하는 인쇄 템플릿이 저장소에 없습니다. 구현 예정 파일이면 문서에 미구현 상태를 표시하고, 구현 완료라면 파일 누락 여부를 확인해야 합니다. |
| `path` | `docs/design/copilot_credit_plan_20261203.md:322,404,406` | `tests/test_copilot_pdf_report_20261201.py` | **[고침]** 설계 문서가 인용하는 테스트 파일이 저장소에 없습니다. 실제 테스트 파일명으로 갱신하거나 미구현·삭제 상태를 표시해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:108` | `src/app/models/employer_disclosures.py` | **[고침]** 설계 문서의 신규 ORM 모델 파일이 아직 없습니다. 구현 전 설계 문서라면 예정 파일임을 명시하고, 구현됐다면 파일 누락 여부를 확인해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:110` | `src/app/services/employer_disclosure_loader.py` | **[고침]** 같은 설계 문서의 신규 적재 서비스 파일이 없습니다. 구현 상태를 문서에 반영해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:110` | `scripts/load_employer_disclosures.py` | **[고침]** 같은 설계 문서의 신규 적재 스크립트가 없습니다. 구현 상태를 문서에 반영해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:111` | `src/app/services/employer_leads_linker.py` | **[고침]** 같은 설계 문서의 신규 연결 서비스 파일이 없습니다. 구현 상태를 문서에 반영해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:112` | `src/app/services/employer_leads.py` | **[고침]** 같은 설계 문서의 신규 조회 서비스 파일이 없습니다. 구현 상태를 문서에 반영해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:113` | `src/app/templates/leads/list.html` | **[고침]** 같은 설계 문서의 신규 화면 템플릿과 `templates/leads/` 디렉터리가 없습니다. 구현 상태를 문서에 반영해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:114` | `src/app/api/v1/leads.py` | **[고침]** 같은 설계 문서의 신규 API 라우터 파일이 없습니다. 구현 상태를 문서에 반영해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:211` | `data/external/employer_disclosures/` | **[고침]** 설계 문서가 정한 외부 공시 데이터 적재 디렉터리가 없습니다. 적재 전 데이터 경로라면 생성·보관 절차를 명시해야 합니다. |
| `path` | `docs/design/employer_disclosure_leads_design_20261130.md:269` | `data/reference/employer_aliases.csv` | **[고침]** 설계 문서가 참조하는 기관 별칭 기준 데이터 파일이 없습니다. 기준 데이터가 없다면 설계 문서의 전제를 갱신해야 합니다. |
| `path` | `docs/design/rag_embedding_korean_20260806.md:82` | `data/backups/chroma_source` | **[그대로 둠]** 문서가 원본 스냅샷 보존 위치로 적은 경로가 현재 워크트리에 없습니다. `data/backups` 자산은 gitignore·런타임 보관 대상일 수 있으므로 실제 백업 위치와 복원 절차를 확인해야 합니다. |

### 3.4 모델·데이터 자산 및 테스트 경로

| 구분 | 문서:행 | 대상 | 권장 조치 및 내용 |
| --- | --- | --- | --- |
| `path` | `docs/archive/ops/arq_branch_file_triage_20260814.md:26,35` | `data/model_files/quantum_leap_v25_pro/champion_summary.json` | **[보관 이동]** 구형 모델 번들의 추적되지 않은 산출물 경로가 없습니다. 과거 triage 기록이면 유지하고, 현행 안내라면 현재 모델 디렉터리 기준으로 갱신해야 합니다. |
| `path` | `docs/archive/ops/arq_branch_file_triage_20260814.md:18` | `data/model_files/quantum_leap_v25_pro/preprocess.py` | **[보관 이동]** 같은 구형 모델 번들 파일이 없습니다. 역사 기록 문맥이면 유지 가능합니다. |
| `path` | `docs/archive/ops/arq_worker_cutover_branch_verdict_20260826.md:40` | `data/model_files/quantum_leap_v25_pro/champion_summary.json` | **[보관 이동]** 과거 판정 기록의 구형 모델 산출물 경로입니다. 역사 기록 문맥이면 유지 가능합니다. |
| `path` | `docs/archive/ops/arq_worker_cutover_branch_verdict_20260826.md:39` | `data/model_files/quantum_leap_v25_pro/preprocess.py` | **[보관 이동]** 과거 판정 기록의 구형 모델 파일 경로입니다. 역사 기록 문맥이면 유지 가능합니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:34,115` | `data/model_files/quantum_leap_v25_pro/champion_summary.json` | **[보관 이동]** 과거 판정 기록의 구형 모델 산출물 경로입니다. 유지 가능합니다. |
| `path` | `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md:33,115` | `data/model_files/quantum_leap_v25_pro/preprocess.py` | **[보관 이동]** 과거 판정 기록의 구형 모델 파일 경로입니다. 유지 가능합니다. |
| `path` | `docs/archive/ops/phase7_gate_and_stale_branch_audit_20260814.md:193` | `data/model_files/quantum_leap_v25_pro/champion_summary.json` | **[보관 이동]** 과거 감사 기록의 구형 모델 산출물 경로입니다. 유지 가능합니다. |
| `path` | `docs/archive/ops/phase7_gate_and_stale_branch_audit_20260814.md:192` | `data/model_files/quantum_leap_v25_pro/preprocess.py` | **[보관 이동]** 과거 감사 기록의 구형 모델 파일 경로입니다. 유지 가능합니다. |
| `path` | `docs/ops/e2e_browser_testing.md:126` | `tests/e2e/test_ssr_dashboard.py` | **[고침]** `tests/e2e/` 에 해당 대시보드 테스트 파일이 없습니다. 실제 테스트 파일명과 대조해 문서 표를 갱신하거나, 테스트가 누락됐다면 파일을 복원·추가해야 합니다. |
| `path` | `docs/ops/g1_baseline_procedure.md:66` | `data/benchmarks/g1_runs/` | **[그대로 둠]** 문서가 "증적을 만들 때만 생성하며 미리 만들지 않는다"고 명시한 런타임 증적 디렉터리입니다. 문서 오류는 아니므로 유지해도 됩니다. |
| `path` | `docs/ops/phase7_cutover_report_20260804.md:70` | `data/backups/chroma_source/` | **[그대로 둠]** 컷오버 당시 백업 자산 경로가 현재 워크트리에 없습니다. 백업 보관 위치가 바뀌었으면 문서를 갱신하고, 런타임 보관 자산이면 그대로 둡니다. |
| `path` | `docs/ops/production_rollout_checklist_20260916.md:35` | `data/model_files/servc_institution_v1/generations/v_20260915_133523_756_20260915_135842_a4470852/` | **[고침]** 운영 롤아웃 문서가 Git 커밋됐다고 적은 세대 디렉터리가 현재 저장소에 없습니다. 현재 추적 중인 세대는 `v_20261109_052528_446_20261114_020407_8daaf9cb`, `v_20261116_043445_683_20261116_051442_573f4105` 이므로 문서를 역사 기록으로 표시하거나 경로를 갱신해야 합니다. |

---

## 4. 기준 목록 운영 절차

1. 새 어긋남이 생기면 먼저 문서를 사실에 맞게 고치는 것을 원칙으로 합니다.
2. 역사 기록·폐기 문서·런타임 산출물처럼 고치지 않는 참조라면 변경 사유를 검토한 뒤 `uv run python scripts/validate_doc_reality.py --write-baseline --quiet` 로 기준 목록을 재생성합니다.
3. 기준 목록 재생성 시 기존 목록에 없던 항목이 우연히 함께 늘어나지 않았는지 `git diff config/doc_reality_baseline.json` 으로 확인합니다.
4. `uv run python scripts/validate_doc_reality.py --json` 이 종료 코드 0인지 확인하고 `uv run pytest tests/test_validate_doc_reality_20261222.py -q` 로 회귀 시험을 실행합니다.
5. 기준 목록에서 해소된 항목은 다음 `--write-baseline` 실행 때 자동으로 제거되며, 검사 시에는 `stale_baseline` 으로만 보고됩니다.
