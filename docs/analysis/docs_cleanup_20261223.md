# 문서 정리 및 보관 이동 보고서 (2026-12-23)

> **작성일**: 2026-12-23
> **상태**: 완료
> **근거 감사**: [`docs_reality_audit_20261222.md`](docs_reality_audit_20261222.md)
> **범위**: 코드와 어긋난 문서 정정, 지난 문서의 `docs/archive/` 보관 이동, AI 도구 기본 검색 제외(`.ignore`)

---

## 1. 요약

| 구분 | 수 | 처리 |
| --- | --- | --- |
| [고침] 기준 목록 항목 | 18 | 문서 7건 정정, 기준 목록에서 제거 |
| [보관 이동] 기준 목록 항목 | 18 | 문서 5건을 `docs/archive/ops/` 로 이동, 기준 목록에서 제거 |
| [그대로 둠] 기준 목록 항목 | 7 | 현행 문서에 역사 기록임을 유지, 기준 목록에 보존 |
| 이동한 문서 전체 | 37 | `docs/archive/ops/` 5건, `docs/archive/handoff/YYYY-MM/` 32건 |
| 이동하지 않은 이전 인수인계 | 58 | 현행 문서·설정이 참조하므로 `docs/handoff/` 에 유지 |
| 기준 목록(`config/doc_reality_baseline.json`) | 43 -> 7 | 고친 항목과 이동한 문서 항목 36건 제거, 새 면제 추가 없음 |

- 모든 이동은 `git mv` 로 수행했으며 문서를 삭제하지 않았다.
- 옮긴 문서의 본문 내용은 보존했고, 새 위치에 맞춰 문서 간 링크와 저장소 기준 경로만 갱신했다.
- 문서 링크 검사는 1344개 파일 전부 통과하고, 문서 실재성 검사의 새 어긋남은 0건이다.
- 저장소 루트 `.ignore` 에 `docs/archive/` 를 추가해 ripgrep 계열 AI 도구의 기본 검색에서 보관 문서를 제외했다. Git 추적은 유지한다.

---

## 2. [고침] 문서 정정

| 문서 | 정정 내용 | 처리 항목 |
| --- | --- | --- |
| `docs/ops/secret_rotation_runbook.md` | `docker-compose.prod.yml` 실제 서비스 이름에 맞춰 `web` 을 `app` 으로, `meili` 를 `meilisearch` 로 정정(표·본문·재시작·검증 명령 포함) | 2 |
| `docs/ops/uvicorn_worker_scaling_candidate_20260813.md` | 존재하지 않는 `make run` 을 `Makefile` 의 `dev` 대상에 맞춰 `make dev` 로 정정 | 1 |
| `docs/design/FRONTEND_DECISION.md` | 제거된 SSR 대시보드 템플릿 행을 React SPA `/` 대시보드와 `/bids/dashboard/` -> `/` 리다이렉트로 정정. 리팩토링 전 Django `config/urls.py` 는 역사 경로임을 표시하고 현행 라우터 `src/app/api/ui.py` 를 안내 | 2 |
| `docs/design/copilot_credit_plan_20261203.md` | 존재하지 않는 템플릿·시험 이름을 실제 `src/app/templates/bids/notice_report_blocked.html`, `tests/test_copilot_credit_wiring_20261203.py`, `tests/test_copilot_credit_e2e_20261203.py` 로 정정 | 2 |
| `docs/design/employer_disclosure_leads_design_20261130.md` | 구현 전 설계 문서임을 헤더에 명시(`구현 상태: 미구현`). 신규 예정 파일·경로 9종에 `command-reality-ignore` 를 붙여 미구현 예정 항목임을 표시 | 9 |
| `docs/ops/e2e_browser_testing.md` | 제거된 SSR 대시보드 시험 참조를 실제 `tests/e2e/test_react_spa.py` 기준으로 정정하고 대시보드가 React SPA `/` 로 통합된 사실을 반영 | 1 |
| `docs/ops/production_rollout_checklist_20260916.md` | 2026-09-16 시점 역사 기록임을 헤더에 표시. 현행 저장소에 없는 2026-09-15 세대 디렉터리 경로에 `command-reality-ignore` 를 붙이고 현행 판단은 `LIVE` 포인터를 따르도록 참고 문장 추가 | 1 |

---

## 3. [보관 이동] 문서

### 3.1 운영·판정 문서 (`docs/archive/ops/`)

기준 목록에서 [보관 이동]으로 분류된 5건을 이동했다.

- `docs/archive/ops/arq_branch_file_triage_20260814.md`
- `docs/archive/ops/arq_worker_cutover_branch_verdict_20260826.md`
- `docs/archive/ops/codex_task_routing_branch_verdict_20260814.md`
- `docs/archive/ops/orca_v2_reviewer_sensitivity_20260815.md`
- `docs/archive/ops/phase7_gate_and_stale_branch_audit_20260814.md`

### 3.2 이전 인수인계 (`docs/archive/handoff/YYYY-MM/`)

`docs/handoff/` 의 2026-12-01 이전 문서 90건 중 32건을 날짜별 보관 폴더로 옮겼다. 이 32건은 현행 문서·코드·시험·스킬·설정이 참조하지 않고, 이동 대상끼리만 연결되어 있어 한 묶음으로 옮기고 링크를 새 위치로 고쳤다.

- `docs/archive/handoff/2026-09/` 9건: `session_20260926_runbook_audit_and_state_meta.md`, `session_20260926b_drift_retrain_data_quality.md`, `session_20260927_result_gap_monitors_and_query_quota.md`, `session_20260927b_external_report_fixes.md`, `session_20260927c_decision_items_wave.md`, `session_20260927d_ci_gates_and_thng_record.md`, `session_20260928_catchup_wave.md`, `session_20260929_drift_verdict_wave.md`, `session_20260930_price_score_pipeline_close.md`
- `docs/archive/handoff/2026-10/` 2건: `handoff_20261007_rules_scope_note_token_exhaustion.md`, `handoff_20261031_session_close.md`
- `docs/archive/handoff/2026-11/` 21건: `handoff_20261102_session_close.md`, `handoff_20261103_session_close.md`, `handoff_20261104_session_close.md`, `handoff_20261106_session_close.md`, `handoff_20261107_session_close.md`, `handoff_20261115_evening_close.md`, `handoff_20261116_session_close.md`, `handoff_20261117_session_close.md`, `handoff_20261118_session_close.md`, `handoff_20261118b_followup.md`, `handoff_20261118c_blocked_rules.md`, `handoff_20261118d_survey_wave.md`, `handoff_20261118e_band_lnf.md`, `handoff_20261118f_mois_old_apply.md`, `handoff_20261118g_residual_close.md`, `handoff_20261122_close.md`, `handoff_20261123_close.md`, `handoff_20261126_1700.md`, `handoff_20261126_close.md`, `handoff_20261127_close.md`, `handoff_20261130_close.md`

---

## 4. 이동하지 않은 문서와 이유

- 2026-12-01 이전 인수인계 90건 중 58건은 `docs/analysis/` 분석 보고서, `docs/context/current_state_facts.yaml`, `docs/ops/`·`docs/design/` 현행 문서가 파일 이름으로 참조하거나, 그렇게 참조되는 인수인계에서 이어지는 참조가 있어 `docs/handoff/` 에 그대로 두었다.
- 코드·시험·스킬(`AGENTS.md`, `SKILLS.md`, `.agents`, `.claude`)이 경로를 읽는 이동 대상 문서는 없었다.

---

## 5. [그대로 둠] 기준 목록 잔존 항목

| 구분 | 문서 | 대상 | 유지 이유 |
| --- | --- | --- | --- |
| `env_var` | `docs/context/current_state_history.md` | `GC_MODE` | 기각된 성능 실험 기록 |
| `env_var` | `docs/design/REFACTORING_DESIGN.md` | `AUTH_PASSWORD_VALIDATORS` | 리팩토링 전 Django 회고 |
| `env_var` | `docs/ops/environment_variables.md` | `BIDBOX_DB_BACKEND` | 폐지한 fallback 변수 이력 |
| `path` | `docs/design/lwlt_missing_investigation_20260806.md` | `src/ml/lwlt_imputation.py` | 되돌린 구현을 회고하는 문맥 |
| `path` | `docs/design/rag_embedding_korean_20260806.md` | `data/backups/chroma_source` | 보관 백업 경로 설명 |
| `path` | `docs/ops/g1_baseline_procedure.md` | `data/benchmarks/g1_runs/` | 기준선 측정 산출물 경로 |
| `path` | `docs/ops/phase7_cutover_report_20260804.md` | `data/backups/chroma_source/` | 보관 백업 경로 설명 |

---

## 6. 보관 위치 안내와 기본 검색 제외

- 저장소 루트 `.ignore` 에 `docs/archive/` 를 추가했다. ripgrep 계열 AI 도구는 기본 검색에서 보관 문서를 제외하며, Git 추적과 파일은 그대로 유지한다.
- `docs/README.md` 에 `archive/` 폴더 구조와 보관 문서를 찾는 방법(인덱스 경로로 직접 열람)을 두세 줄로 적었고, 옮긴 문서를 가리키던 현행 문서 링크를 새 위치로 갱신했다.
- 루트 `README.md` 문서 절에도 보관 문서의 검색 제외와 문서 인덱스 경로를 안내했다.

---

## 7. 검증

| 검사 | 결과 |
| --- | --- |
| `python3 scripts/validate_doc_links.py --quiet` | 1345개 파일 링크 검증 통과 |
| `python3 scripts/validate_doc_reality.py --json` | 새 어긋남 0건, 면제 기준 목록 7건, 문서 233개 검사 |
| `python3 scripts/validate_agent_rules.py --quiet` | 통과 (23/23 건) |
| `uv run pytest tests/test_validate_doc_links.py tests/test_validate_doc_reality_20261222.py tests/test_validate_agent_rules.py -q` | 84 passed |

기준 목록이 43건에서 7건으로 줄어 `tests/test_validate_doc_reality_20261222.py` 의 실제 저장소 검사 시험이 요구하던 `findings >= 20` 이 더 이상 성립하지 않게 되었습니다. 이 시험은 면제 기준 목록의 항목과 실제 검출 결과가 정확히 같고 `new_findings` 와 `stale_baseline` 이 모두 비어 있음을 단언하도록 갱신했습니다.
