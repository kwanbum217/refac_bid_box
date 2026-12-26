# 분석 보고서 주제별 인덱스 (Analysis Document Index)

> **작성일**: 2026-09-12
> **수정일**: 2026-12-04
> **상태**: 활성 (Active)
> **정본**: 문서별 상태 원장 [`index.yaml`](index.yaml)
> **갱신**: `uv run python scripts/analysis_index.py build` -> `render`
> **검사**: `uv run python scripts/analysis_index.py check` (또는 `python3 scripts/validate_agent_rules.py --quiet`)
> **원칙**: 주제 설명은 손으로 유지하고, 문서 건수·상태 집계·문서 목록 표는 스크립트가 생성한다

---

## 문서 개요

본 문서는 `docs/analysis/` 에 축적된 분석 및 조사 보고서의 진입점입니다. 문서별 `status`(active·closed·superseded·rejected), `superseded_by`, 주제, 일자는 [`index.yaml`](index.yaml) 원장이 정본이며, 아래 상태 집계와 문서 목록 표는 원장에서 기계로 생성됩니다. 문서를 추가하거나 삭제하면 `scripts/analysis_index.py build` 로 원장을 갱신하고 `render` 로 이 문서를 다시 생성하십시오.

<!-- ANALYSIS_INDEX_COUNTS_BEGIN -->
> **대상**: `docs/analysis/` 마크다운 861건 (이 문서 포함, 기계 집계)
> **상태 집계**: active 859 / closed 1 / superseded 1 / rejected 0
> **갱신**: `uv run python scripts/analysis_index.py build` 로 원장을 갱신한 뒤 `render` 로 이 블록과 아래 표를 다시 생성합니다.
<!-- ANALYSIS_INDEX_COUNTS_END -->

## 목차

1. [활성 문서 및 미해결 기한부 과업](#1-활성-문서-및-미해결-기한부-과업)
2. [성능 측정 및 벤치마크](#2-성능-측정-및-벤치마크)
3. [기각된 대안 및 접근법](#3-기각된-대안-및-접근법)
4. [머신러닝 예측 모델 및 특징 공학](#4-머신러닝-예측-모델-및-특징-공학)
5. [지식 베이스(KB), RAG 및 벡터 검색](#5-지식-베이스kb-rag-및-벡터-검색)
6. [SSR/HTMX 프론트엔드 및 웹 엔드포인트](#6-ssrhtmx-프론트엔드-및-웹-엔드포인트)
7. [인프라, 비동기 큐(Arq) 및 데이터 정합성](#7-인프라-비동기-큐arq-및-데이터-정합성)
8. [엔지니어링 품질, CI/CD 및 멀티에이전트 오케스트레이션](#8-엔지니어링-품질-cicd-및-멀티에이전트-오케스트레이션)
9. [문서 목록 (기계 생성)](#9-문서-목록-기계-생성)

---

## 1. 활성 문서 및 미해결 기한부 과업

현재 진행 중이거나 만료 기한이 정해진 과업, 후속 착수 대기 조사 문서입니다. nanoid 취약점은 커밋 `d68078a7` 에서 해소되어 예외 목록에서 제거되었고, 기한부 예외는 chromadb 1.x 업그레이드(2027-03-31 만료)만 남았습니다. chromadb 예외는 만료 30일 전인 2027-03-01 에 상류 수정 버전을 재확인합니다.

## 2. 성능 측정 및 벤치마크

Arq 워커 처리량, /predict 엔드포인트 P95 레이턴시(c1/c2/c4/c10), RAG 질의 지연, 콜드 SQL 귀속 등 시스템 성능 실측 결과입니다.

## 3. 기각된 대안 및 접근법

실측 및 쌍대 비교를 통해 기각되었거나 롤백/폐기된 모델, 알고리즘, 아키텍처 대안의 기록입니다.

## 4. 머신러닝 예측 모델 및 특징 공학

용역/물품 낙찰률 예측 모델, LightGBM/CatBoost 특징 단일화, 손실함수 튜닝 및 OOS 성능 평가 기록입니다.

## 5. 지식 베이스(KB), RAG 및 벡터 검색

ChromaDB 벡터 저장소, bge-m3 임베딩, 증분 색인, Meilisearch 하이브리드 검색 및 정합성 검증 기록입니다.

## 6. SSR/HTMX 프론트엔드 및 웹 엔드포인트

Django/React에서 FastAPI SSR+HTMX로의 화면 이관, E2E 테스트(Playwright), compare-stats 및 템플릿 구현 기록입니다.

## 7. 인프라, 비동기 큐(Arq) 및 데이터 정합성

DB 마이그레이션(MySQL 8), Arq 백그라운드 태스크, 백업/복구 및 G1 데이터 무손실 검증 기록입니다.

## 8. 엔지니어링 품질, CI/CD 및 멀티에이전트 오케스트레이션

mypy 정적 검사 부채 해소, 크로스 플랫폼 CI(macOS/Windows), OpenTelemetry 계측 및 Orca 다중 에이전트 오케스트레이션 기록입니다.

## 9. 문서 목록 (기계 생성)

아래 표는 `index.yaml` 원장에서 생성됩니다. 상태가 `active` 가 아닌 문서는 근거 문자열을 `note` 에 남깁니다. 표를 직접 고치지 말고 원장을 고친 뒤 `render` 를 실행하십시오.

<!-- ANALYSIS_INDEX_TABLE_BEGIN -->
| 문서 | 상태 | 주제 | 일자 | 대체 대상 | 근거 |
| --- | --- | --- | --- | --- | --- |
| [`20260930_score_params_acquisition.md`](20260930_score_params_acquisition.md) | active | 모델·예측 | 2026-09-30 | - | - |
| [`20260930_servc_formula_recalc_ince_molit.md`](20260930_servc_formula_recalc_ince_molit.md) | active | 모델·예측 | 2026-09-30 | - | - |
| [`20260930_servc_formula_recalc_kwater_koex.md`](20260930_servc_formula_recalc_kwater_koex.md) | active | 모델·예측 | 2026-09-30 | - | - |
| [`README.md`](README.md) | active | 기타 | 2026-09-12 | - | - |
| [`a8_inst_fallback_paired_verdict_20261106.md`](a8_inst_fallback_paired_verdict_20261106.md) | active | 기각·대안 | 2026-11-06 | - | - |
| [`academic_band_local_nf_20261118.md`](academic_band_local_nf_20261118.md) | active | 모델·예측 | 2026-11-18 | - | - |
| [`academic_general_table_audit_20261118.md`](academic_general_table_audit_20261118.md) | active | 품질·CI | 2026-11-18 | - | - |
| [`academic_scope_survey_a_20261118.md`](academic_scope_survey_a_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`academic_scope_survey_b_20261118.md`](academic_scope_survey_b_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`agency_top10_column_switch_measurement_20260904.md`](agency_top10_column_switch_measurement_20260904.md) | active | 성능·측정 | 2026-09-04 | - | - |
| [`appstd_manual_eval_20261115.md`](appstd_manual_eval_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`appstd_vs_local_rules_20261115.md`](appstd_vs_local_rules_20261115.md) | active | 모델·예측 | 2026-11-15 | - | - |
| [`appstd_vs_pps_default_20261115.md`](appstd_vs_pps_default_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`aq2_servc_scope_extension_survey_20260910.md`](aq2_servc_scope_extension_survey_20260910.md) | active | 모델·예측 | 2026-09-10 | - | - |
| [`aq3_evaluation_realuse_scenarios_20260910.md`](aq3_evaluation_realuse_scenarios_20260910.md) | active | 기타 | 2026-09-10 | - | - |
| [`ar2_tech_servc_realuse_announcements_20260910.md`](ar2_tech_servc_realuse_announcements_20260910.md) | active | 모델·예측 | 2026-09-10 | - | - |
| [`arq_baseline_calibration_20260824.md`](arq_baseline_calibration_20260824.md) | active | 모델·예측 | 2026-08-24 | - | - |
| [`arq_calibration_design_20260824.md`](arq_calibration_design_20260824.md) | active | 모델·예측 | 2026-08-24 | - | - |
| [`arq_calibration_formula_fix_20260824.md`](arq_calibration_formula_fix_20260824.md) | active | 모델·예측 | 2026-08-24 | - | - |
| [`arq_container_measure_20260823.md`](arq_container_measure_20260823.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`arq_docker_worker_measure_20260823.md`](arq_docker_worker_measure_20260823.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`arq_executability_closure_20260824.md`](arq_executability_closure_20260824.md) | active | 인프라·데이터 | 2026-08-24 | - | - |
| [`arq_gate_skeleton_20260823.md`](arq_gate_skeleton_20260823.md) | active | 인프라·데이터 | 2026-08-23 | - | - |
| [`arq_harness_blocker_remediation_20260824.md`](arq_harness_blocker_remediation_20260824.md) | active | 인프라·데이터 | 2026-08-24 | - | - |
| [`arq_provenance_centralization_20260824.md`](arq_provenance_centralization_20260824.md) | active | 인프라·데이터 | 2026-08-24 | - | - |
| [`arq_raw_provenance_20260823.md`](arq_raw_provenance_20260823.md) | active | 인프라·데이터 | 2026-08-23 | - | - |
| [`arq_threshold_derivation_20260823.md`](arq_threshold_derivation_20260823.md) | active | 인프라·데이터 | 2026-08-23 | - | - |
| [`arq_throughput_20260823.md`](arq_throughput_20260823.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`arq_throughput_gate_20260823.md`](arq_throughput_gate_20260823.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`arq_throughput_harness.md`](arq_throughput_harness.md) | active | 성능·측정 | 2026-08-22 | - | - |
| [`as9_review_leftover_20260918.md`](as9_review_leftover_20260918.md) | active | 품질·CI | 2026-09-18 | - | - |
| [`at2_coldsql_cause_investigation_20260910.md`](at2_coldsql_cause_investigation_20260910.md) | active | 성능·측정 | 2026-09-10 | - | - |
| [`at4_compare_stats_optimization_20260910.md`](at4_compare_stats_optimization_20260910.md) | active | 기타 | 2026-09-10 | - | - |
| [`attach_decrypt_20261215.md`](attach_decrypt_20261215.md) | active | 기타 | 2026-12-15 | - | 정본 첨부 추출기가 배포용(DRM) HWP 5.0 과 빈 사용자 암호 PDF 를 거절하지 않고 본문을 추출. 복호 바이트는 기존 문단·표 셀 파서 경로를 그대로 타고, 비밀번호 걸린 HWP·PDF 는 계속 거절. 실파일 2건(R26BK01270852·R26BK01897546) 인용 7/7·6/6, 판정 키 SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR. 추출기 지문 8bfa4dae8a5b5b49→d71d56f76efa64e0, 오류 남은 첨부 32건·공고 28건 |
| [`attachment_deadlock_20261226.md`](attachment_deadlock_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`attachment_html_extract_20261220.md`](attachment_html_extract_20261220.md) | active | 기타 | 2026-12-20 | - | - |
| [`au1_compare_stats_exists_verification_20260910.md`](au1_compare_stats_exists_verification_20260910.md) | active | 기타 | 2026-09-10 | - | - |
| [`au2_structured_sql_instrumentation_20260910.md`](au2_structured_sql_instrumentation_20260910.md) | active | 기타 | 2026-09-10 | - | - |
| [`audit_doc_reconcile_20260824.md`](audit_doc_reconcile_20260824.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`audit_items_8_9_12_verification_20260824.md`](audit_items_8_9_12_verification_20260824.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`auth_path_latency_20260919.md`](auth_path_latency_20260919.md) | active | 성능·측정 | 2026-09-19 | - | - |
| [`auto_merge_launchd_env_20261221.md`](auto_merge_launchd_env_20261221.md) | active | 기타 | 2026-12-21 | - | - |
| [`av1_compare_stats_cost_accounting_20260910.md`](av1_compare_stats_cost_accounting_20260910.md) | active | 기타 | 2026-09-10 | - | - |
| [`av1_compare_stats_cost_accounting_review_20260910.md`](av1_compare_stats_cost_accounting_review_20260910.md) | active | 품질·CI | 2026-09-10 | - | - |
| [`av2_coldsql_segment_measurement_20260910.md`](av2_coldsql_segment_measurement_20260910.md) | active | 성능·측정 | 2026-09-10 | - | - |
| [`aw1_skipped_marker_always_20260910.md`](aw1_skipped_marker_always_20260910.md) | active | 기타 | 2026-09-10 | - | - |
| [`aw1_skipped_marker_always_review_20260910.md`](aw1_skipped_marker_always_review_20260910.md) | active | 품질·CI | 2026-09-10 | - | - |
| [`aw2_probe_removal_effect_20260911.md`](aw2_probe_removal_effect_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`ax1_measurement_design_20260911.md`](ax1_measurement_design_20260911.md) | active | 성능·측정 | 2026-09-11 | - | - |
| [`ax1_measurement_design_review_20260911.md`](ax1_measurement_design_review_20260911.md) | active | 성능·측정 | 2026-09-11 | - | - |
| [`ax2_plan_instability_20260911.md`](ax2_plan_instability_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`ax2_plan_instability_review_20260911.md`](ax2_plan_instability_review_20260911.md) | active | 품질·CI | 2026-09-11 | - | - |
| [`ay1_compare_stats_endtoend_and_analyze_20260911.md`](ay1_compare_stats_endtoend_and_analyze_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`az1_compare_stats_instrumentation_20260911.md`](az1_compare_stats_instrumentation_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`az1_compare_stats_instrumentation_review_20260911.md`](az1_compare_stats_instrumentation_review_20260911.md) | active | 품질·CI | 2026-09-11 | - | - |
| [`az3_compare_stats_attribution_20260911.md`](az3_compare_stats_attribution_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`b1.md`](b1.md) | active | 기타 | 2026-08-18 | - | - |
| [`ba1_compare_stats_snapshot_review_20260911.md`](ba1_compare_stats_snapshot_review_20260911.md) | active | 품질·CI | 2026-09-11 | - | - |
| [`ba2_compare_stats_snapshot_effect_20260911.md`](ba2_compare_stats_snapshot_effect_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`backfill_20260909_db_verify.md`](backfill_20260909_db_verify.md) | active | 인프라·데이터 | 2026-09-09 | - | - |
| [`backfill_20260909_downstream_verify.md`](backfill_20260909_downstream_verify.md) | active | 기타 | 2026-09-09 | - | - |
| [`band_2to1_attachment_classifier_design_20261106.md`](band_2to1_attachment_classifier_design_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`band_2to1_basis_20261018.md`](band_2to1_basis_20261018.md) | active | 모델·예측 | 2026-10-18 | - | - |
| [`band_2to1_classifier_holdout_20261106.md`](band_2to1_classifier_holdout_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`band_only_basis_20261017.md`](band_only_basis_20261017.md) | active | 모델·예측 | 2026-10-17 | - | - |
| [`band_regime_classifier_v12_regression_20261106.md`](band_regime_classifier_v12_regression_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`band_regime_first_regression_20261106.md`](band_regime_first_regression_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`band_regime_vs_region_rule_priority_20261106.md`](band_regime_vs_region_rule_priority_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`band_unspecified_subtable_review_20261106.md`](band_unspecified_subtable_review_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`base_amount_column_mismatch_343_20260904.md`](base_amount_column_mismatch_343_20260904.md) | active | 모델·예측 | 2026-09-04 | - | - |
| [`bb1_monthly_snapshot_review_20260911.md`](bb1_monthly_snapshot_review_20260911.md) | active | 품질·CI | 2026-09-11 | - | - |
| [`bb2_monthly_snapshot_effect_20260911.md`](bb2_monthly_snapshot_effect_20260911.md) | active | 기타 | 2026-09-11 | - | - |
| [`bd1_otel_metrics_review_20260911.md`](bd1_otel_metrics_review_20260911.md) | active | 품질·CI | 2026-09-11 | - | - |
| [`bd2_restore_drill_prep_review_20260911.md`](bd2_restore_drill_prep_review_20260911.md) | active | 인프라·데이터 | 2026-09-11 | - | - |
| [`bid_preferences_20261111.md`](bid_preferences_20261111.md) | active | 기타 | 2026-11-11 | - | - |
| [`bk_extract_improve_20261013.md`](bk_extract_improve_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`blind_fixture_remeasure_20260828.md`](blind_fixture_remeasure_20260828.md) | active | 성능·측정 | 2026-08-28 | - | - |
| [`blind_fixture_v2_canonical_20260830.md`](blind_fixture_v2_canonical_20260830.md) | active | 기타 | 2026-08-30 | - | - |
| [`block_cause_split_20261015.md`](block_cause_split_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`block_cause_survey_20261015.md`](block_cause_survey_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`blocked_breakdown_20261118.md`](blocked_breakdown_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`blocked_decision_daegu_20261118.md`](blocked_decision_daegu_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`blocked_decision_notice_20261118.md`](blocked_decision_notice_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`blocked_local_rule_not_found_20261115.md`](blocked_local_rule_not_found_20261115.md) | active | 품질·CI | 2026-11-15 | - | - |
| [`blocked_misc_rules_20261115.md`](blocked_misc_rules_20261115.md) | active | 모델·예측 | 2026-11-15 | - | - |
| [`blocked_reason_breakdown_20261106.md`](blocked_reason_breakdown_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`blocking_io_gate_20260822.md`](blocking_io_gate_20260822.md) | active | 품질·CI | 2026-08-22 | - | - |
| [`blocking_io_p95_20260822.md`](blocking_io_p95_20260822.md) | active | 성능·측정 | 2026-08-22 | - | - |
| [`bm1_negotiation_price_source_recount_20260911.md`](bm1_negotiation_price_source_recount_20260911.md) | active | 모델·예측 | 2026-09-11 | - | - |
| [`busan_r25bk01244020_simple_labor_design_20261118.md`](busan_r25bk01244020_simple_labor_design_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`c2_disposition_20260822.md`](c2_disposition_20260822.md) | active | 기타 | 2026-08-22 | - | - |
| [`calc_block_response_trace_20261106.md`](calc_block_response_trace_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`calibration_executability_20260824.md`](calibration_executability_20260824.md) | superseded | 모델·예측 | 2026-08-24 | [`arq_calibration_formula_fix_20260824.md`](arq_calibration_formula_fix_20260824.md) | 문서 머리 superseded_by: 기준선 도출식이 arq_calibration_formula_fix_20260824.md 에 의해 개정되어 6.2/6.3 행을 갱신함 |
| [`cancel_ord_denominator_20260928.md`](cancel_ord_denominator_20260928.md) | active | 기타 | 2026-09-28 | - | - |
| [`catchup_collection_verify_20260917.md`](catchup_collection_verify_20260917.md) | active | 인프라·데이터 | 2026-09-17 | - | - |
| [`cdn_asset_localization_20260825.md`](cdn_asset_localization_20260825.md) | active | 기타 | 2026-08-25 | - | - |
| [`cdw_local_overlap_20261019.md`](cdw_local_overlap_20261019.md) | active | 기타 | 2026-10-19 | - | - |
| [`cdw_route_regression_20261107.md`](cdw_route_regression_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`chat_plan_audit_20261031.md`](chat_plan_audit_20261031.md) | active | 품질·CI | 2026-10-31 | - | - |
| [`chroma_client_singleton_20261111.md`](chroma_client_singleton_20261111.md) | active | KB·RAG | 2026-11-11 | - | - |
| [`chromadb_1x_upgrade_plan.md`](chromadb_1x_upgrade_plan.md) | active | KB·RAG | 2026-09-13 | - | - |
| [`ci_failure_causes_20261224.md`](ci_failure_causes_20261224.md) | active | 품질·CI | 2026-12-24 | - | - |
| [`ci_gate_designs_20260927.md`](ci_gate_designs_20260927.md) | active | 품질·CI | 2026-09-27 | - | - |
| [`cmd_policy_mysql_wildcard_20261018.md`](cmd_policy_mysql_wildcard_20261018.md) | active | 인프라·데이터 | 2026-10-18 | - | - |
| [`cnstwk_model_feasibility_20260915.md`](cnstwk_model_feasibility_20260915.md) | active | 모델·예측 | 2026-09-15 | - | - |
| [`cnstwk_prediction_guard_20261109.md`](cnstwk_prediction_guard_20261109.md) | active | 모델·예측 | 2026-11-09 | - | - |
| [`coldsql_attribution_canonical_20260830.md`](coldsql_attribution_canonical_20260830.md) | active | 성능·측정 | 2026-08-30 | - | - |
| [`coldsql_metric_demotion_20260901.md`](coldsql_metric_demotion_20260901.md) | active | 성능·측정 | 2026-09-01 | - | - |
| [`collection_rounds_observation_20260823.md`](collection_rounds_observation_20260823.md) | active | 인프라·데이터 | 2026-08-23 | - | - |
| [`conditional_vector_bypass_impl_20260828.md`](conditional_vector_bypass_impl_20260828.md) | active | KB·RAG | 2026-08-28 | - | - |
| [`conditional_vector_bypass_survey_20260828.md`](conditional_vector_bypass_survey_20260828.md) | active | KB·RAG | 2026-08-28 | - | - |
| [`contains_scan_survey_20260830.md`](contains_scan_survey_20260830.md) | active | 기타 | 2026-08-30 | - | - |
| [`contract_regime_display_review_20261003.md`](contract_regime_display_review_20261003.md) | active | 품질·CI | 2026-10-03 | - | - |
| [`copilot_attachment_failure_rate_20261203.md`](copilot_attachment_failure_rate_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`copilot_c1_performance_20261203.md`](copilot_c1_performance_20261203.md) | active | 성능·측정 | 2026-12-03 | - | - |
| [`copilot_clause_recall_residue_20261207.md`](copilot_clause_recall_residue_20261207.md) | active | 기타 | 2026-12-07 | - | - |
| [`copilot_completion_audit_20261204.md`](copilot_completion_audit_20261204.md) | active | 품질·CI | 2026-12-04 | - | - |
| [`copilot_industry_clause_rules_20261207.md`](copilot_industry_clause_rules_20261207.md) | active | 모델·예측 | 2026-12-07 | - | 재작업 병합(312df58b); main 재채점 staff_replacement 1.00/1.00, payment_deduction 1.00/0.875, liability_shift 1.00/0.86(정답 기준 통일 후) |
| [`copilot_industry_gold_scoring_20261206.md`](copilot_industry_gold_scoring_20261206.md) | active | 기타 | 2026-12-06 | - | - |
| [`copilot_payment_deduction_fp_20261207.md`](copilot_payment_deduction_fp_20261207.md) | active | 기타 | 2026-12-07 | - | 실공고 8,636건 표본 100건에서 대가 삭감 오탐 39건(6유형)과 서약서 유형을 찾아 절 단위 제외 추가; payment_deduction 1.00/1.00 유지 |
| [`copilot_period_fp_20261207.md`](copilot_period_fp_20261207.md) | active | 기타 | 2026-12-07 | - | - |
| [`copilot_period_value_20261221.md`](copilot_period_value_20261221.md) | active | 기타 | 2026-12-21 | - | 계약기간 값 불일치 3건을 괄호 명시 일수 우선, 12의 배수 개월 연수x365 환산, 슬래시 날짜 범위 포함 일수 규칙으로 맞춰 업종 정답 세트 period 값 일치 68/68과 10개 조항 정밀도·재현율 1.00을 유지했다. 첫 정답 세트는 동일하고 운영 첨부 스냅숏 diff는 의도 목록 밖 0건이다. |
| [`copilot_qualification_accuracy_20261203.md`](copilot_qualification_accuracy_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`copilot_risk_first_gen_incomplete_20261204.md`](copilot_risk_first_gen_incomplete_20261204.md) | active | 기타 | 2026-12-04 | - | - |
| [`copilot_risk_fn3_20261221.md`](copilot_risk_fn3_20261221.md) | active | 기타 | 2026-12-21 | - | 업종 정답 세트 미탐 3건(지체배상금 비율, 한글 손실 PDF 연도 생략 연간 기간, 확정 예산 범위 내 계약금액 변경)을 일반 패턴으로 보정해 10개 조항 정밀도·재현율 1.00 을 만들었다. 첫 정답 세트는 변화 없고 운영 첨부 스냅숏 diff 는 계약기간 5행만 늘어 모두 정답 방향이다. |
| [`copilot_risk_s4_gap_analysis_20261203.md`](copilot_risk_s4_gap_analysis_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`copilot_risk_v1_period_residue_20261204.md`](copilot_risk_v1_period_residue_20261204.md) | active | 기타 | 2026-12-04 | - | - |
| [`copilot_sanction_cases_20261203.md`](copilot_sanction_cases_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`copilot_sanction_judgment_sample_20261204.md`](copilot_sanction_judgment_sample_20261204.md) | active | 기타 | 2026-12-04 | - | - |
| [`copilot_test_audit_20261203.md`](copilot_test_audit_20261203.md) | active | 품질·CI | 2026-12-03 | - | - |
| [`copilot_v0_precheck_20261201.md`](copilot_v0_precheck_20261201.md) | active | 품질·CI | 2026-12-01 | - | - |
| [`copilot_win_records_sample_20261204.md`](copilot_win_records_sample_20261204.md) | active | 기타 | 2026-12-04 | - | - |
| [`core4_ambiguous_rows_20261213.md`](core4_ambiguous_rows_20261213.md) | active | 기타 | 2026-12-13 | - | 모호 11건 원문 재판정. 서울·인천 2억 미만 6건은 두 행 산식이 같아 동치, 인천 5억~2억 1건은 인쇄 86.745%로 일반 행 확정, 주택관리공단 4건은 준용 지침이 최고점자 선정이라 통과점수 원문 부재 |
| [`core4_annex9_printed_20261214.md`](core4_annex9_printed_20261214.md) | active | 기타 | 2026-12-14 | - | 조달청 별표 9(수요기관 지정형) 공고의 원문 인쇄값(낙찰하한율·통과점수)을 적격심사 계산에 쓰고 없으면 레지스트리 기본값과 근거를 남기는 경로를 구현. 재분류 판정 행의 기존 quote·pass_score 열만 읽어 새 열·RULE_VERSION 변경 없음. 4개 업종 별표 9 공고 4건 대조(국방전직교육원 인쇄값 82.495%·85점 일치, 벤처기업협회 파견 3건은 원문 미인쇄로 기본값 경로) |
| [`core4_annex_map_20261212.md`](core4_annex_map_20261212.md) | active | 기타 | 2026-12-12 | - | D1 C·D 원인 34건의 시·도 판본별 별표 번호-세부유형 대응표와 배점·통과점수·낙찰하한율·시행일 |
| [`core4_cite_20261213.md`](core4_cite_20261213.md) | active | 기타 | 2026-12-13 | - | 원인 A 79건 인용 판정. 79건 전부 적격심사 확정인데 rule_key 0건, 확정 64·미확정 15. 실패 코드 A1 18·A2 8·A3 10·A4 3·A5 16·A6 2·A7 8·A8 1·A9 4·A12 9, 설계 9규칙과 기대 키 분포 |
| [`core4_citeimpl_20261213.md`](core4_citeimpl_20261213.md) | active | 기타 | 2026-12-13 | - | CITE 원인 A 인식 규칙 반영: 확정 64건 중 62건 기대 키 달성(판별기 적용 후), 기존 키 회귀 0, 인용 가드로 대상 밖 부적합 13건 키 제거, 미확정 4건 원문 근거 기록, 가드 지원 판정 두 하위 경로 시험 2건 추가(시험 28건). 2026-12-14 main 병합(18e9e04f) 뒤 행 선택 규칙 G1~G10 과 함께 동작하며, 후보 40,630건 대조로 신규 키 73·키 소실 0·병합이 만든 verdict 변경 0 확인. MAINSYNC2(10절): 인용 인식 확장(A5 제어문자·A6 동률)이 덮어쓴 main 판본 2건(R26BK01280303_000·R26BK01360132_000)을 확장 이전 시야의 행 선택 규칙 판본으로 되돌려 main 키 변경 0·신규 키 73·verdict 8 유지, 회귀 시험 3건 추가 |
| [`core4_collect83_20261216.md`](core4_collect83_20261216.md) | active | 인프라·데이터 | 2026-12-16 | - | 2026-12-15 등록분 원문 미수집 83건(87차수)의 나라장터 첨부를 받아 공유 텍스트 저장소에 넣었다. dry-run 계획 353개 가운데 326개를 텍스트로 반영했고(첨부 오류 9건), 87차수 처리에 수집 실패·건너뜀 0건이며 공고 캐시는 24,670에서 24,757로 87건만 늘고 다른 공고 캐시 변경 0건으로 무손실을 확인했다. 83건 판정은 키 있음 82건(98.8%)·키 없음 1건(R26BK01906074 한국광기술원, price_only)이고 적격심사 이탈·업종 오분류 0건이다. 12-16 측정 시점 2026년 모집단은 2,242건으로 12-15 2,223건보다 19건 늘었고(모두 원문 미수집 신규 등록분) 키 커버리지는 2,186건 97.50%다. 12-15 main 코드 2,104건 94.65%에서 키 있음이 82건 늘어 정확히 이번 수집분과 일치하며, 울산 동구보건소 제외 시 2,186/2,241 97.55%, 원문이 있는 2,223건만 보면 98.34%다. 남은 키 없음 56건은 원문 미수집 19, price_only 15, explicit_negation 14, 기관 규칙 3, 미판정 4, 협상계약 1로 분류했고 코드는 고치지 않았다. |
| [`core4_coverage_20261215.md`](core4_coverage_20261215.md) | active | 기타 | 2026-12-15 | - | 배포 추출기(배포용 HWP·암호 PDF 복호, OCR 렌더 배율 상향)로 다시 읽어야 할 공고 387건(복호 실패 28 + 스캔 PDF 359)을 해시 캐시를 우회해 재추출했다. 첨부 1,372개를 다시 받아 문단이 266,535개에서 344,324개로 29.2% 늘고 문단이 줄어든 공고는 0건(1건은 백업 복원), 이 작업 트리 추출기로 같은 대상을 돌린 대조에서 남던 복호 실패 40건이 0건이 됐다. 최신 공고까지 넣은 2026년 4개 업종 적격심사 모집단은 2,223건(12-14 2,004 대비 +219)이고 원문 근거 키 커버리지는 2,102건 94.56%(main 코드 2,104건 94.65%), 키 없음 119건은 원문 미수집 83건(모두 2026-12-15 등록)과 explicit_negation 오탐 14건, price_only 14건, 기관 규칙 3건, 미판정 4건, 협상계약 1건, 해운조합 병합 대기 2건이다. 12-14 덤프 대조로 원문이 있는데 키 없는 38건이 20건(당시 모집단 밖)·13건(같은 값)·3건(explicit_negation 회귀)으로 갈리는 것과 재추출 대상 387건이 그 3건과 겹치지 않음을 확인했다. |
| [`core4_dj_source_20261215.md`](core4_dj_source_20261215.md) | active | 기타 | 2026-12-15 | - | 대전과학산업진흥원 R26BK01884906_000(부지관리) 적용 별표 3축 조사. 같은 기관 다른 공고 5건 중 2022년 1건만 [별표1-1]·87.745%·95점 지목, 2023년 이후 4건은 기준명만 인쇄. 대전 기준 제2조 ②청소·③시설물경비·④시설물관리 정의에 과업지시서 업무가 모두 들어 별표 1-1 대응(원문에 단순노무 낱말 0회). 별표 6의 2억원 미만 두 행은 산식 90−20×\|88/100−입찰가격/예정가격\|×100·통과점수 95·낙찰하한율 87.745% 로 동치. 결론 후보 나 채택, 코드 변경 없음 |
| [`core4_djgb_keyword_map_20261212.md`](core4_djgb_keyword_map_20261212.md) | active | 기타 | 2026-12-12 | - | 2차 갱신. 운영 DB 복구 후 판정 불가 46건 재판정, 확정 12건에서 56건으로, 판정 불가 2건 |
| [`core4_edition_20261213.md`](core4_edition_20261213.md) | active | 기타 | 2026-12-13 | - | 조달청 일반용역 적격심사 세부기준 미등록 판본 2종 등록. 제2026-15호 14개 별표는 PRE_20250901 키에 연결, 제2022-42호는 10개 연결 + 별표1 고시금액 이상(B40) 신설. 대상 3건 판정 불변, 후보 1,345건 재계산 변경 0 |
| [`core4_equiv_20261214.md`](core4_equiv_20261214.md) | active | 기타 | 2026-12-14 | - | G11 가드에 사용자 결정(2026-12-13) 적용. 서울·인천 2억원 미만 동치 구간은 단순노무 선언이 없으면 일반 행 키와 '두 행 동치' 근거. 대상 2건 키 회복, 전량 40,630건 재계산 신규 키 113건·키 소실·변경 0건 |
| [`core4_housing_rank_rule_20261214.md`](core4_housing_rank_rule_20261214.md) | active | 품질·CI | 2026-12-14 | - | 주택관리공단 적격심사 세부기준 2024.4 순위별 가격점수 규칙 SERVC_INST_KOHOM_20240411_RANK 등록. 공고 5건(본청 Z001428 3건·부산울산지사 D305054 2건)이 규칙 키와 RANK_PRICE_SCORES 차단 코드를 받고, 입찰가격 1~6순위 30.0~15.0점만 선언하며 통과점수·낙찰하한율·가격 산식은 원문 0건이라 두지 않음. 상세 화면은 순위별 가격점수 안내 카드로 분기, 새 시험 9건과 규칙 벌 지문·판정 표 제외 시험 2건 추가 |
| [`core4_industry_f29_20261213.md`](core4_industry_f29_20261213.md) | active | 기타 | 2026-12-13 | - | 4개 업종 키 없는 공고 236건 중 업종 외(F) 29건 판정. 업종 밖 28건에 규칙 F29-1~F29-11 추가, 정수시설물 청소 1건 유지. 전체 2,143행 부수효과 106행 전수 확인 |
| [`core4_industry_misclass_20261213.md`](core4_industry_misclass_20261213.md) | active | 기타 | 2026-12-13 | - | core4 업종 오분류 원인(청소년·청소차·시설관리공단·IT 보안)과 규칙안 실측. 낱말 규칙 216건 제외, 코드 우선 권장 |
| [`core4_inst_b_job_20261212.md`](core4_inst_b_job_20261212.md) | active | 기타 | 2026-12-12 | - | core4 원인 E 26건·B 4건·유료직업소개 표본 20건 조사. rule_key 0건, 기관 기준 배점 25건 확보 |
| [`core4_inst_e3_20261213.md`](core4_inst_e3_20261213.md) | active | 기타 | 2026-12-13 | - | 4개 업종 기관 기준·행안부 인용 8건 원문 확보. 주택관리공단 4건은 별표 30/30/10/30=100 확정·통과점수 원문 미기재로 모호, 문래·부산문화회관·여수 2건은 참가자격 업종이 4개 업종 밖이라 업종 오분류 |
| [`core4_inst_price_formula_20261221.md`](core4_inst_price_formula_20261221.md) | active | 모델·예측 | 2026-12-21 | - | 4개 업종 기관 자체 기준 17건의 입찰가격 평점산식 원문 조사와 검증된 9종 기관 키 계산 지원 |
| [`core4_inst_source_20261214.md`](core4_inst_source_20261214.md) | active | 기타 | 2026-12-14 | - | R 8건 적용 기준 원문 확보. 지침 제2024-196호 전문·별표 4/5/6(입찰가격 낮은순, 통과점수·하한율 0건), 주택관리공단 세부기준 2024.4(부칙 2024-04-11, 1~6순위 30.0~15.0, 통과점수 0건), 해운조합 기준표(안)(이행실적 50·경영상태 50·신인도 적부, 85점, 가격항목 0건), 공항공사 지침 제777호 2026.2.27(85점, 91/100·k5·94%, 별표2 20/10/70). 공고 첨부는 지침 제777호 5억원 미만 행과 배점·산식·통과점수 일치, 별표 번호만 자체 발췌본. 원문·추출 22건 manifest 등록 |
| [`core4_instreg_20261213.md`](core4_instreg_20261213.md) | active | 기타 | 2026-12-13 | - | ROWSEL 3절 G7 미등록 3건 중 2건 등록(서울주택도시개발공사 사옥 보안 별표1, 한국농어촌공사 20251001판 별표2 시설분야). 서울 폐기물처리용역 기준은 업무명으로 행이 갈려 보류. 판정 재계산 후보 2,286건 중 2건 키 회복, 회귀 0. 7절 MAINYNC: main 병합 뒤 R26BK01345978 문단 19 인용으로 시험 기대값을 서울 단순노무 행에서 기관 기준 키로 정정, 후보 3,686건 HEAD 대 main 판정 비교 변화 2건·verdict 변화 0건 |
| [`core4_k7_20261214.md`](core4_k7_20261214.md) | active | 기타 | 2026-12-14 | - | LAST22 K 7건 인용 보완. 경기(문서 단위 결합)·경인권역(인쇄율·통과점수 짝)·농어촌공사(기관 별표 지목)·국방전직교육원(조달청 별표 9 지목) 4건 키 회복, 인천·대전·서울 3건은 2억원 미만 두 행 동치로 키 없음. 국방전직교육원 기대 키를 인쇄값 82.495%에 맞춰 ATTACH_19에서 ATTACH_20으로 정정 |
| [`core4_kac_777_rule_20261214.md`](core4_kac_777_rule_20261214.md) | active | 품질·CI | 2026-12-14 | - | 한국공항공사 지침 제777호 [별표 2] 시설분야용역 5억원 미만 판본 등록(SERVC_INST_KAC_20260302_FACILITY, 별표 2 B70 k5 기준91 평탄 94%/55점 통과85 하한 87.995). 대상 공고 R26BK01392260_000(김해공항, 2026-03-13)이 키를 받고, 기관명 붙은 기준 인용·배점표 없는 문서·2026-03-02 이전·2026-08-14 이후는 키 없음. 첨부 발췌본은 기관명·판본 번호 미인쇄라 bare_citation 값 대조 경로로 연결하며, 발췌본 폴백에 기관 결합 가드를 두어 발주기관·수요기관 표기가 없거나 타기관인 발췌본은 키를 받지 않음(2026-12-14 리뷰 결함 보완) |
| [`core4_kss_rule_20261214.md`](core4_kss_rule_20261214.md) | active | 품질·CI | 2026-12-14 | - | 한국해운조합 청소·경비 2건(R26BK01890920_000·R26BK01891364_000, 공고일 2026-12-09) 기관 키 신설(SERVC_INST_KSS_20261209_CLEANING_SECURITY). 기준표(안)는 이행실적 50·경영상태 50·신인도 적/부, 합계 100, 85점 통과이며 입찰가격 평점·산식·낙찰하한율·금액 구간이 없어 price_score_absent=True 로 선언. 하한율은 나라장터 sucsfbidLwltRate(89.6·93)만 근거 표기하고 투찰률 추천은 계산하지 않음. 200건 표본 HEAD 대 main 판정 변화 0. 판정용 필드가 repr=False 로 빠지는 지문 사각을 막으려고 dataclasses.fields 전체를 직렬화한 지문 시험 2건(35d4fc600bf913db·8332a45b8222bb52)을 tests/test_core4_kss_rule_20261214.py 에 추가(6절) |
| [`core4_last22_20261214.md`](core4_last22_20261214.md) | active | 기타 | 2026-12-14 | - | ROWIMPL·CITEIMPL 병합 뒤 키 없는 4개 업종 22건 원문 재판정. K 7·R 9·N 3·T 3·O 0. K 7건은 인용 문단 경계와 지역명 오귀속으로 기등록 키를 놓친 판정 결함, R 9건은 주택관리공단 5·한국해운조합 2·계명대학교 1·한국공항공사 1 기관 기준 미등록 |
| [`core4_last2_keys_20261215.md`](core4_last2_keys_20261215.md) | active | 기타 | 2026-12-15 | - | 4개 업종 남은 공고 두 건(대전 R26BK01884906_000, 양재 R26BK01846502_001) 원문 근거 rule_key. 대전은 12-13 두 행 동치 결정을 대전 판본까지 넓혀 일반 행 키와 근거 '두 행 동치', 양재는 등록 정보(적용기준·낙찰방법명)와 인쇄 하한율 89.995% 가 함께 맞고 첨부가 어떤 기준명도 인쇄하지 않을 때만 조달청 시설분야 5억원 미만 키와 근거 '공고 등록 정보'. 판정 비교(후보 1,582건)에서 바뀐 공고는 세 건이고, 두 공고 밖 한 건(R25BK01215932_000)은 같은 기관·업무·서식으로 같은 조건에서 함께 바뀐 대전 공고라 유지. 물품 계약이행능력심사 오탐 1건(R26BK01281469_000)은 기준명 인쇄 시 등록 정보 경로를 쓰지 않는 일반 조건으로 막음. 대전 동치 경로에는 인용문이 다른 세부유형 기준(소프트웨어용역 등)을 지목하면 키를 내지 않는 가드를 더해 R26BK01809733 오탐을 막음 |
| [`core4_local_key_manual_block_20261221.md`](core4_local_key_manual_block_20261221.md) | active | 기타 | 2026-12-21 | - | 4개 업종 지역 규칙 키 수기심사 22건의 차단 분기·원문 근거와 세부유형·기술용역 보정 조치 |
| [`core4_n2_source_20261215.md`](core4_n2_source_20261215.md) | active | 기타 | 2026-12-15 | - | LAST22 N 2건(양재종합사회복지관 경비·울산 동구보건소 청소) 원문 재확보·재추출. 첨부 21건 전량 성공·형식 거절 0건, 빠진 문서 없음. 양재는 000 공고문 87.745%에서 재공고 89.995%로 하한율만 바뀌었고 기준명 미지목(이전 기록의 과업지시서 위치를 공고문(재공고) 문단 38로 정정), 같은 기관 경비용역 2022·2024·2025년은 모두 소액수의로 대조 없음, 결론 후보 다. 울산 동구보건소는 같은 구·같은 업종 R26BK01889287 이 울산광역시 세부기준 별표1 4(87.745%·95점·배점 10/90)를 지목하고 동구는 자체 기준 없이 시 기준을 게시·준용하나 대상 원문은 미지목, 결론 후보 나. 행안부 낙찰자 결정기준은 일반용역 세부기준을 두지 않음(시설공사·기술학술·물품만). 구 게시판에 대상 공고 없음, 기관 웹 추가 공고문 0건 |
| [`core4_negation14_20261216.md`](core4_negation14_20261216.md) | active | 기타 | 2026-12-16 | - | 원문에 적격심사 기준이 인쇄되어 있는데 explicit_negation 으로 not_qualification 이 되던 오탐의 원인 두 가지를 좁혔다. 예규 전문 첨부의 공법선정 감점 문단은 예규 문서 판별을 문단 본문뿐 아니라 첨부 파일 이름에서도 하고 공고가 적격심사 양성 문장을 인쇄했으면 부정에서 빼며, 차순위·낙찰하한선 밖·부적격 상태처럼 문장 주어가 입찰자인 제외는 문단이 아니라 공고 전체 부정으로 세지 않는다(진짜 부정은 그대로 유지). 같은 날 같은 모집단 2,252건에서 커버리지 97.11% 에서 97.74% 로 오르고 대상 14건 전부 키를 얻었으며 키를 잃은 공고는 0건, 전체 캐시 비교 변경 113건은 코드 변경 효과 112건과 텍스트 저장소 재추출 효과 1건(R26BK01897546)으로 나뉘고 그중 2건은 부정당업자 제재 사례 문단이 혼합 판정을 일으켜 undetermined 로 남는다 |
| [`core4_r9_20261214.md`](core4_r9_20261214.md) | active | 기타 | 2026-12-14 | - | LAST22 R 9건 기관 규칙 등록. 계명대학교 1건만 등록(SERVC_INST_KEIMYUNG_20260109_FACILITY, 별표1 B70 k5 기준91 통과85 평탄 94%/55점). 한국해운조합 2건은 가격 배점·산식·낙찰하한율·시행일 미인쇄, 주택관리공단 5건은 통과점수·낙찰하한율 없는 최고점자 구조, 한국공항공사 1건은 첨부에 판본 식별·세부유형·별표 번호 없음으로 미등록. 계명대 언급 후보 14건 HEAD 대 main 판정 변화 1건·verdict 변화 0건 |
| [`core4_rank_price_scores_20261221.md`](core4_rank_price_scores_20261221.md) | active | 모델·예측 | 2026-12-21 | - | 4개 업종 적격심사 순위별 가격점수 12건의 원문 산식 유형 판정과 화면 계산 지원(7건 조달청 별표2 산식 전환·5건 순위표 결정 지원 계산) |
| [`core4_refetch8_20261216.md`](core4_refetch8_20261216.md) | active | 기타 | 2026-12-16 | - | - |
| [`core4_remain14_20261220.md`](core4_remain14_20261220.md) | active | 기타 | 2026-12-20 | - | 12-20 키 없음 14건을 원문으로 분류했다. 판정 규칙 오탐 8건, 울산광역시 일반용역 별표 1 4구간 인용 문형 1건은 기관 인용 경로로 키를 붙였고, 첨부 미수집 2건, 정정 차수 기준 누락 1건, 원문 상충 1건, 협상계약 1건이다. 업종 잡음 규칙으로 2026년 모집단 31건이 빠지며 대상 14건 업종 오분류는 없었다. 전자경비시스템 잡음 낱말은 기계경비업 공고를 빼므로 제거했고 환경위생은 점검·측정·소독·지원 문맥으로 좁혔다. 경비실·청소차 잡음 낱말은 실제 경비·청소 용역 문맥이 있으면 유지하도록 고쳐 R26BK01340869·R26BK01480663 등을 업종으로 남겼다. SQL predicate 경로도 같은 문맥 예외를 적용하는지 MySQL 컴파일·SQLite 실행 시험으로 확인했다. 결정 질문 3건과 재수집 2건을 남겼다. |
| [`core4_remain22_20261216.md`](core4_remain22_20261216.md) | active | 기타 | 2026-12-16 | - | 12-15 키 없음 24건(울산 동구 1건은 12-15 결정으로 분석 제외)의 원인을 원문으로 분류했다. 판정 규칙 오탐 9건(negative_price_only·R7-1_low_price 가 적격심사 문장 안 최저가격 어형에 걸려 기준 인쇄 문서를 확정 음성으로 처리), 업종 오분류 4건, 원문 부족 3건, 기준 귀속 2건(인천광역시 예규 제488호 첨부가 행안부 준용 문장으로 귀속), 원문 상충 1건(안광학 대구 예규 제223호), 원문상 가격 결정 1건, 협상계약 1건, 기관 규칙 정상 동작 2건(해운조합). 업종 오분류는 잡음 규칙 R8(파견 항공권)로 고쳐 2026년 모집단 5,741건에서 배구협회 항공권 5건만 빠지고 실제 파견 공고는 빠지지 않는다. 신규 기관 규칙 없음, 결정 질문 3건과 재수집 8건은 문서 6·7절 |
| [`core4_residual_manual_20261221.md`](core4_residual_manual_20261221.md) | active | 기타 | 2026-12-21 | - | - |
| [`core4_residual_round2_20261221.md`](core4_residual_round2_20261221.md) | active | 기타 | 2026-12-21 | - | 잔여 수기심사 11건 원문 재판정. 지역 7건·별표9 2건 계산 지원 전환, 한국해운조합 2건 수기심사 확정 |
| [`core4_rowimpl_20261213.md`](core4_rowimpl_20261213.md) | active | 기타 | 2026-12-13 | - | 리뷰 결함 12건 수정(7장). G5 청소년 복합어 가드, 분야별 기준 인용에 일반용역 요구. 새 키 238 -> 226. 8절 MAINSYNC: main 병합 뒤 R26BK01533291 문단 104 별표 2 인용으로 EDITION 시험 기대값을 SERVC_QUAL_PRE_20250901_ATTACH_01 로 정정, 후보 40,630건 HEAD 대 main 판정 비교로 부수 변경 0 확인 |
| [`core4_rowsel_20261213.md`](core4_rowsel_20261213.md) | active | 기타 | 2026-12-13 | - | 원인 C 100건 별표·행 판정. 확정 73·동치 21·미등록 3·미확정 3. 현행 엔진+공고일 재판정 시 36건 키 회복, 나머지 64건 실패 지점을 코드 줄로 짚어 규칙 설계안 G1~G12로 묶음 |
| [`core4_rule_key_gap_20261208.md`](core4_rule_key_gap_20261208.md) | active | 품질·CI | 2026-12-08 | - | 4개 업종 1,335건 rule_key 미부여 341건 원인 분류와 수정 우선순위 |
| [`core4_seoulwaste_20261214.md`](core4_seoulwaste_20261214.md) | active | 기타 | 2026-12-14 | - | R26BK01897527_000(서울 강북구 공중화장실 청소용역) 키 판정. 원문은 서울특별시 폐기물처리용역 기준 별표1 3구간을 인용하지만 인쇄 배점·산식·실적·기준비율은 서울특별시 일반용역 기준 별표 3구간 단순노무 행과 일치(낙찰하한율 87.745, 70-20x\|88-투찰률\|, 이행실적 7·경영상태 20·지역업체 3·입찰가격 70, 통과 95)해 현행 키 유지(판정 a, src 변경 0). 선행 문서 3절의 산출 하한율 89.245%·88.245% 표기를 86.745%·87.745% 로 정정 |
| [`core4_seoulwaste_rule_20261214.md`](core4_seoulwaste_rule_20261214.md) | active | 품질·CI | 2026-12-14 | - | 서울특별시 폐기물처리용역 적격심사 세부기준(시행 2021-01-06) 별표1 의 두 산식(폐기물처리용역·생활폐기물 수집운반용역)을 인용 전용 표 SEOUL_WASTE_RULES(SERVC_LOCAL_SEOUL_20210106_ATTACH_01·_HOUSEHOLD)로 등록하고, 업무명(공고명·용역명 라벨 문장)과 인쇄 낙찰하한율이 한 산식을 가리킬 때만 키를 붙이는 판정 축을 method_reclass_rules 에 추가. LOCAL_RULES 자동 선택 표에는 넣지 않아(GG_751 전례) 지역+세부유형 리졸버는 그대로. 억지 키 금지(업무명 불명·두 산식 동시·인쇄율 엇갈림은 키 없음). R26BK01897527_000 은 SERVC_LOCAL_SEOUL_20240812_SIMPLE_LABOR 유지. 기존 키 없음 4건 중 근거가 맞는 R25BK01231301_000·R26BK01419405_000 만 ① 키 부여, 서대문구 2건은 인쇄율 엇갈림으로 유지 |
| [`core4_source_hunt_20261216.md`](core4_source_hunt_20261216.md) | active | 기타 | 2026-12-16 | - | 4개 업종 원문 미확보 8건의 기준 원문을 (1) 다른 차수·첨부 URL 필드, (2) 같은 발주기관 앞뒤 연도 공고, (3) 나라장터 HTML 안내서, (4) 자격기준 원문 저장소 순서로 조사해 8건 모두 적용 기준 또는 결정적 원문을 확보했다. 금호중앙중 R26BK01322477 은 첨부 슬롯 1 이 HTML 안내서라 base 판정이 no_signal 이었으나 본문을 curl 로 받아 추출하니 조달청 일반용역 적격심사 세부기준 제5조 제1항 제2호 별표 2(5억원 미만 시설분야)·하한율 87.995%·종합평점 85점을 인쇄한다. 안광학 R26BK01811857 은 공고문이 대구광역시 예규 제223호 별표 1 과 하한율 87.745% 를 인쇄해 기관 규칙 SERVC_INST_KAOIF_20261111_DAEGU223_SIMPLE_LABOR 를 추가했다 (B 70/60·k 60·기준비율 88·통과 85·별표 6·7 미첨부로 정량표 비움, 예규 제223호 인쇄 게이트). 태재대학교 2건·한양사이버대학교 2건·거제경찰서 1건·한국광기술원 1건은 원문이 각각 기준 미지목·자체평가·최저가 낙찰·조달청 준용이라 기관 키를 억지로 붙이지 않았다. 전체 판정 비교 24,375건에서 키 변화는 0건이다(기관 키는 적격심사 확정 판정에만 붙고 8건 판정이 undetermined·not_qualification). 판정 규칙 변경은 금호·광기술원·안광학 3건 제안으로만 적었다 |
| [`core4_src4_20261213.md`](core4_src4_20261213.md) | active | 기타 | 2026-12-13 | - | 4개 업종 10건 인용 기준의 공고일 시행 판본 원문 확보. 경기·서울·광주·인천은 확보(인천 공고문 미확보), 충남 6건은 인용 기타 일반용역 구간 부재로 확보 실패 |
| [`core4_src5_20261213.md`](core4_src5_20261213.md) | active | 기타 | 2026-12-13 | - | 인천 R25BK01215041_001 공고문 확보(배포용 HWP 복호화)로 예규 제484호 별표1의 3. 단순노무 단서·인쇄 하한율 87.745%·95점 확정, 충남 당진시청소년재단 6건 인용 기타 일반용역은 충남 4판본 부재 재확인 및 경기 제751호 별표1-6 대조값으로 확정 |
| [`core4_src6_20261213.md`](core4_src6_20261213.md) | active | 기타 | 2026-12-13 | - | 업종 키 없는 30건 판정. 경기 별표1-1 9건·대구 별표1 2건·공항공사 3건·기관 자체 기준 4건 확정(18), 전남광주 별표1-1 3건·주택관리공단 7건·한국해운조합 2건 원문 부재(12). 김해 하한율·통과점수 인쇄 확인으로 1차 판정 정정 |
| [`core4_src_gn_cn_20261212.md`](core4_src_gn_cn_20261212.md) | active | 기타 | 2026-12-12 | - | 경상남도 2건·충청남도 현행(2026-1235)·구판(2019-2047)·개정판(2021-1670) 적격심사 별표 원문 확보, 대상 32건 공고일과 판본 시행 구간 전건 대조 후 판 A 19건·판 B 6건·판 E 1건 대응, 충남 지침 2억원 미만 6건 미확보. R25BK01226829 효력판을 2021-1670호로 정정 |
| [`core4_src_round3_20261212.md`](core4_src_round3_20261212.md) | active | 기타 | 2026-12-12 | - | 2019-2047호 단독 원본·2021-1670호·경남 2023-23호 확보, 충남 기타 일반용역 지침 미확보 |
| [`core4_t3_resource_20261214.md`](core4_t3_resource_20261214.md) | active | 기타 | 2026-12-14 | - | 인수인계 3절 T 3건 원문 재확보. 인천관광공사 2건은 배포용(DRM) HWP 5.0 ViewText 복호·암호화 PDF pdftotext 복호로 공고문 확보, 별표 1 단순노무 행 재판정 키 SERVC_LOCAL_INCHEON_20251224_SIMPLE_LABOR(키 없음 13→11, 99.45%). 대전과학산업진흥원 1건은 2단 조판 복원 성공했으나 원문이 별표·금액구간·단순노무를 지목하지 않아 키 없음 유지. 기관 누리집 게시판 3곳도 확인했으나 나라장터 안내만 있고 첨부 0건 |
| [`core4_textgap_20261215.md`](core4_textgap_20261215.md) | active | 기타 | 2026-12-15 | - | 2026-11-01 이후 4개 업종 적격심사 모집단 1,372 공고번호 중 공유 텍스트 저장소 원문 보유 1,259(91.76%). 원문 없는 113건은 전부 12-13(5)·12-14(108) 등록분이고 원인은 수집 미실행 112·저장 미기록 1, 첨부 없음·추출 실패 0건. 2단계에서 112건 + DB 전용 1건 첨부를 수집·추출해 저장소에 반영(완료 113, 실패 0, 기존 파일 덮어쓰기 0)하고 재판정 결과 키 있음 111·키 없음 2를 정리. 3단계(NEWGAP2)에서 R26BK01900096은 업종 코드·분류·원문이 모두 건설폐기물처리용역이라 4개 업종이 아닌 공고로 확정해 분모에서 제외(공고명 낱말 '청소'가 하천 이름 심청소하천의 부분 문자열), R26BK01903664는 스캔 공고문 7쪽 OCR을 살려 대구광역시 예규 제223호 별표 1 키를 붙였다(첨부 OCR 렌더 배율을 A4 2.0배에서 2.2천px 상한까지 올림, 재판정 113건 중 변화 1건). 코드 변경은 extract.py 첨부 OCR 배율 1곳 |
| [`core4_ulsan_source2_20261215.md`](core4_ulsan_source2_20261215.md) | active | 기타 | 2026-12-15 | - | 울산 동구보건소 청소 용역(장기계속) 2차 조사. 표준공고문 URL 이 첨부 1~4와 같은 파일(sha256 일치)이고 첨부 슬롯 5~10 이 공백이라 수기심사 평가표 첨부는 없음. 발주기관 자신의 2022~2026년 청소 용역 5건이 모두 소액수의·적격심사 비대상이라 기관 내 지목 전례가 없고 이 공고가 최초 적격심사다. 울산 기준(제2022-1100호) 원문을 중구 게시판에서 확보해 별표 1 4행(경영상태 10+입찰가격 90)과 별표 3 2억원 미만 행(산식·88.25% 상한·하한율 87.745%가 일반·폐기물·단순노무 세 열 동일)을 인용했고, 두 행의 차이는 별표 4 근로조건 이행계획 감점(최대 6점) 하나로 특정. 결론 후보 나(상위 규정상 적용 대상만 확인) 유지, 키 없음 |
| [`core4_yangjae_source2_20261215.md`](core4_yangjae_source2_20261215.md) | active | 기타 | 2026-12-15 | - | R26BK01846502 양재종합사회복지관 경비 000·001 2차 조사. 표준 입찰공고서(stdNtceDocUrl)는 별도 문서가 아니라 첨부 묶음의 공고문(fileSeq 1~3 전량 확인, 과업지시서 md5 cdcc5363 일치, fileSeq4 422)이며 사전규격등록번호는 공백·구 사전규격/발주계획 경로는 시간 초과·신 경로는 앱 껍데기로 접근 불가. 개찰은 2026-12-08 완료 250개사 참여이나 낙찰자·결과 내용 미공개(bid_results 0행). 사회복지법인 및 사회복지시설 재무ㆍ회계 규칙 제30조의2가 지방계약법령 준용만 정하고 세부기준 조문(제32~37조의2)은 2009년 전부 삭제. 기관 누리집 메뉴 base64 를 해독해 입찰공고 게시판이 없고 수의계약 내역공고(www46)만 있음을 확인. 결론 후보는 001 가2(공고 등록 정보가 조달청 일반용역 세부기준·시설분야 5억원 미만 지목, 인쇄 89.995% 일치)·000 다(87.745% 는 조달청 시설분야 값 아님)로 갈리며, 현행 엔진은 같은 문서 인용을 요구해 키를 붙이지 않는다 |
| [`coverage_gap_20261222.md`](coverage_gap_20261222.md) | active | 기타 | 2026-12-22 | - | 4개 업종 --since 2026-01-01 2,375건을 메타 없이와 DB 메타로 두 번 판정해 DB r20과 대조했다. 메타 없이는 2,121건에 키가 있고 254건이 누락되며 88건 키가 다르고, DB 메타로는 2,373건 전부 DB와 같은 키다. 252건 누락은 공고일 등 메타 부재가 원인이고 남은 2건은 DB도 키가 없는 비적격이며, judge_coverage --meta 생략 경로의 수정안을 제안했다. |
| [`cpu_utilization_metric_20260828.md`](cpu_utilization_metric_20260828.md) | active | 기타 | 2026-08-28 | - | - |
| [`credit_cert_extractor_fix_20261013.md`](credit_cert_extractor_fix_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`credit_cert_ocr_improve_20261013.md`](credit_cert_ocr_improve_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`credit_cert_web_sample_measure_20261013.md`](credit_cert_web_sample_measure_20261013.md) | active | 성능·측정 | 2026-10-13 | - | - |
| [`current_state_e26_audit_20261221.md`](current_state_e26_audit_20261221.md) | active | 품질·CI | 2026-12-21 | - | CURRENT_STATE 6.1 E 26건 기관 기준 등록 대조. r20-20261220 판정에서 22건 rule_key 등록·4건 미등록이며 미등록 4건은 업종 오분류로 모집단 밖. 12-13 이후 주택관리공단 4건(KOHOM_RANK)·서울시 기준 2건(SEOUL ATTACH_01) 등록으로 10건에서 4건으로 감소 |
| [`daegu223_chungnam2019_blocked_11_20261115.md`](daegu223_chungnam2019_blocked_11_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`daegu_academic_scope_20261118.md`](daegu_academic_scope_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`daegu_region_limit_20261019.md`](daegu_region_limit_20261019.md) | active | 기타 | 2026-10-19 | - | - |
| [`dashboard_base_amount_api_latency_20260908.md`](dashboard_base_amount_api_latency_20260908.md) | active | 성능·측정 | 2026-09-08 | - | - |
| [`date_dependent_tests_audit_20261004.md`](date_dependent_tests_audit_20261004.md) | active | 품질·CI | 2026-10-04 | - | - |
| [`dbg_rows_origin_20260926.md`](dbg_rows_origin_20260926.md) | active | 기타 | 2026-09-26 | - | - |
| [`decision_backlog_20261107.md`](decision_backlog_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`demand_institution_external_match_20261004.md`](demand_institution_external_match_20261004.md) | active | 기타 | 2026-10-04 | - | - |
| [`demand_institution_regime_mapping_20261002.md`](demand_institution_regime_mapping_20261002.md) | active | 기타 | 2026-10-02 | - | - |
| [`demand_institution_regime_review_20261002.md`](demand_institution_regime_review_20261002.md) | active | 품질·CI | 2026-10-02 | - | - |
| [`demand_institution_regime_unknown_20261003.md`](demand_institution_regime_unknown_20261003.md) | active | 기타 | 2026-10-03 | - | - |
| [`demand_institution_unknown_signals_20261003.md`](demand_institution_unknown_signals_20261003.md) | active | 기타 | 2026-10-03 | - | - |
| [`detail_query_explain_20260830.md`](detail_query_explain_20260830.md) | active | 기타 | 2026-08-30 | - | - |
| [`detail_recommend_rework_20261107.md`](detail_recommend_rework_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`doc_link_validation_20260824.md`](doc_link_validation_20260824.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`docs_cleanup_20261223.md`](docs_cleanup_20261223.md) | active | 기타 | 2026-12-23 | - | - |
| [`docs_consistency_audit_20260823.md`](docs_consistency_audit_20260823.md) | active | 품질·CI | 2026-08-23 | - | - |
| [`docs_reality_audit_20261222.md`](docs_reality_audit_20261222.md) | active | 품질·CI | 2026-12-22 | - | 2026-12-23 재작업: git 부재 사본의 .gitignore 대체 판정, compose YAML 경고와 건너뜀 집계, git archive 동등성 시험 보강 |
| [`drift_all_categories_20260928.md`](drift_all_categories_20260928.md) | active | 모델·예측 | 2026-09-28 | - | - |
| [`drift_baseline_source_survey_20260906.md`](drift_baseline_source_survey_20260906.md) | active | 모델·예측 | 2026-09-06 | - | - |
| [`drift_cumulative_features_20260929.md`](drift_cumulative_features_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`drift_data_check_20260926.md`](drift_data_check_20260926.md) | active | 모델·예측 | 2026-09-26 | - | - |
| [`drift_monitor_verify_20260917.md`](drift_monitor_verify_20260917.md) | active | 모델·예측 | 2026-09-17 | - | - |
| [`drift_monitor_verify_20260918.md`](drift_monitor_verify_20260918.md) | active | 모델·예측 | 2026-09-18 | - | - |
| [`drift_psi_sensitivity_20260926.md`](drift_psi_sensitivity_20260926.md) | active | 모델·예측 | 2026-09-26 | - | - |
| [`drift_window_length_20260929.md`](drift_window_length_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`dtc_over_3b_band_20261226.md`](dtc_over_3b_band_20261226.md) | active | 모델·예측 | 2026-12-26 | - | - |
| [`e2e_core4_flaky_20261221.md`](e2e_core4_flaky_20261221.md) | active | 프론트엔드 | 2026-12-21 | - | - |
| [`edu_basis_followup_20261017.md`](edu_basis_followup_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`edu_local_rule_basis_20261017.md`](edu_local_rule_basis_20261017.md) | active | 품질·CI | 2026-10-17 | - | - |
| [`edu_pps_fallback_apply_20261017.md`](edu_pps_fallback_apply_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`eligibility_json_scan_20261102.md`](eligibility_json_scan_20261102.md) | active | 기타 | 2026-11-02 | - | - |
| [`entity_cdw_route_cause_20261106.md`](entity_cdw_route_cause_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`exact_title_lexical_channel_impl_20260828.md`](exact_title_lexical_channel_impl_20260828.md) | active | 기타 | 2026-08-28 | - | - |
| [`exact_title_lexical_channel_survey_20260828.md`](exact_title_lexical_channel_survey_20260828.md) | active | 기타 | 2026-08-28 | - | - |
| [`exists_plan_flip_investigation_20260920.md`](exists_plan_flip_investigation_20260920.md) | active | 기타 | 2026-09-20 | - | - |
| [`external_report_audit_20260927.md`](external_report_audit_20260927.md) | active | 품질·CI | 2026-09-27 | - | - |
| [`facility_industry_20261226.md`](facility_industry_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`fail_bid_collection_design_20261031.md`](fail_bid_collection_design_20261031.md) | active | 인프라·데이터 | 2026-10-31 | - | - |
| [`fail_bid_t5_prestudy_20261104.md`](fail_bid_t5_prestudy_20261104.md) | active | 기타 | 2026-11-04 | - | - |
| [`feat_review_repro_20261111.md`](feat_review_repro_20261111.md) | active | 품질·CI | 2026-11-11 | - | - |
| [`financial_statement_pdf_autofill_design_20261012.md`](financial_statement_pdf_autofill_design_20261012.md) | active | 기타 | 2026-10-12 | - | - |
| [`flow_recalc_20261222.md`](flow_recalc_20261222.md) | active | 기타 | 2026-12-22 | - | - |
| [`forest_koem_register_gap_20261015.md`](forest_koem_register_gap_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`forest_koem_registry_survey_20261015.md`](forest_koem_registry_survey_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`full_suite_parallel_20261221.md`](full_suite_parallel_20261221.md) | active | 기타 | 2026-12-21 | - | - |
| [`g3_cutover_verdict_20260901.md`](g3_cutover_verdict_20260901.md) | active | 기각·대안 | 2026-09-01 | - | - |
| [`gb_annex_key_20261226.md`](gb_annex_key_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`gb_waste_lwlt_fix_regression_20261106.md`](gb_waste_lwlt_fix_regression_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`general_service_reclass_gap_20261203.md`](general_service_reclass_gap_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`gpt_audit_reverification_20260824.md`](gpt_audit_reverification_20260824.md) | closed | 품질·CI | 2026-08-24 | - | 문서 머리 문서 현재성: status: `historical` |
| [`gwangju_edu_intl_bid_interpretation_20261018.md`](gwangju_edu_intl_bid_interpretation_20261018.md) | active | 기타 | 2026-10-18 | - | - |
| [`gwangju_edu_intl_bid_scope_20261018.md`](gwangju_edu_intl_bid_scope_20261018.md) | active | 기타 | 2026-10-18 | - | - |
| [`gwangju_predecessor_apply_20261017.md`](gwangju_predecessor_apply_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`gwangju_predecessor_recheck_20261018.md`](gwangju_predecessor_recheck_20261018.md) | active | 품질·CI | 2026-10-18 | - | - |
| [`gwangju_predecessor_source_20261017.md`](gwangju_predecessor_source_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`gwangju_sw_annex_1_2_20261115.md`](gwangju_sw_annex_1_2_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`home_prefs_open_perf_20261124.md`](home_prefs_open_perf_20261124.md) | active | 성능·측정 | 2026-11-24 | - | - |
| [`hwp_equation_k_20261013.md`](hwp_equation_k_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`hwp_paragraph_loss_20261219.md`](hwp_paragraph_loss_20261219.md) | active | 기타 | 2026-12-19 | - | R25BK00788552 문단 29 는 HWP 추출과 엔진 입력에 모두 있었다. 2025년 공고이며 2026년 모집단 밖이다. D2_no_signal 원인은 입찰유의서 보일러플레이트의 심사 문장이 R13 조건부 저가 낙찰 회복을 막은 것이어서 R13 가드·심사 예외·저가 어형 검사를 판정 근거 문서로 제한했다. 실제 HWP 381개 파일 문단 텍스트 손실 0건, 2026년 4개 업종 적격심사 모집단 2,360건(캐시 2,205) 판정 변경 0건, R25BK 는 undetermined D2_no_signal 에서 not_qualification price_only R13-1 로 바뀌었다. |
| [`hwp_table_parser_20261013.md`](hwp_table_parser_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`hwp_threshold_reaudit_20261020.md`](hwp_threshold_reaudit_20261020.md) | active | 품질·CI | 2026-10-20 | - | - |
| [`hwp_threshold_reaudit_20261021_candidates.md`](hwp_threshold_reaudit_20261021_candidates.md) | active | 품질·CI | 2026-10-21 | - | - |
| [`hwp_threshold_reaudit_20261021_predecessor.md`](hwp_threshold_reaudit_20261021_predecessor.md) | active | 품질·CI | 2026-10-21 | - | - |
| [`hwp_threshold_reaudit_20261021_regime.md`](hwp_threshold_reaudit_20261021_regime.md) | active | 품질·CI | 2026-10-21 | - | - |
| [`iiac_51_notice_check_20261117.md`](iiac_51_notice_check_20261117.md) | active | 품질·CI | 2026-11-17 | - | - |
| [`iiac_tech_criteria_version_20261116.md`](iiac_tech_criteria_version_20261116.md) | active | 기타 | 2026-11-16 | - | - |
| [`incheon_general_lwlt_mismatch_20261208.md`](incheon_general_lwlt_mismatch_20261208.md) | active | 기타 | 2026-12-08 | - | - |
| [`incheon_predecessor_pass_score_20261019.md`](incheon_predecessor_pass_score_20261019.md) | active | 모델·예측 | 2026-10-19 | - | - |
| [`industry_license_code_official_check_20261204.md`](industry_license_code_official_check_20261204.md) | active | 품질·CI | 2026-12-04 | - | - |
| [`inst_band_mismatch_13_20261107.md`](inst_band_mismatch_13_20261107.md) | active | 모델·예측 | 2026-11-07 | - | - |
| [`inst_citation_quant_20261226.md`](inst_citation_quant_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`inst_predecessor_attach_20261019.md`](inst_predecessor_attach_20261019.md) | active | 기타 | 2026-10-19 | - | - |
| [`inst_regime_remaining_20261020.md`](inst_regime_remaining_20261020.md) | active | 기타 | 2026-10-20 | - | - |
| [`inst_tech_base_rate_20261115.md`](inst_tech_base_rate_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`inst_tech_criteria_20261115.md`](inst_tech_criteria_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`inst_tech_criteria_source_20261115.md`](inst_tech_criteria_source_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`inst_versions_regression_20261107.md`](inst_versions_regression_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`institution_candidates_a_20261014.md`](institution_candidates_a_20261014.md) | active | 기타 | 2026-10-14 | - | - |
| [`institution_candidates_b_20261014.md`](institution_candidates_b_20261014.md) | active | 기타 | 2026-10-14 | - | - |
| [`institution_formula_g2b_attachment_sweep_20261012.md`](institution_formula_g2b_attachment_sweep_20261012.md) | active | 기타 | 2026-10-12 | - | - |
| [`institution_formula_unresolved_20261012.md`](institution_formula_unresolved_20261012.md) | active | 기타 | 2026-10-12 | - | - |
| [`institution_quant_apply_20261013.md`](institution_quant_apply_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`institution_quant_tables_20261013.md`](institution_quant_tables_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`institution_rule_inventory_20261013.md`](institution_rule_inventory_20261013.md) | active | 품질·CI | 2026-10-13 | - | - |
| [`institution_rules_apply_20261013.md`](institution_rules_apply_20261013.md) | active | 모델·예측 | 2026-10-13 | - | - |
| [`institution_rules_followup_20261013.md`](institution_rules_followup_20261013.md) | active | 모델·예측 | 2026-10-13 | - | - |
| [`institution_subunit_apply_20261013.md`](institution_subunit_apply_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`institution_subunit_followup_20261013.md`](institution_subunit_followup_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`institution_subunit_scope_20261013.md`](institution_subunit_scope_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`intraday_collect_20261116.md`](intraday_collect_20261116.md) | active | 인프라·데이터 | 2026-11-16 | - | - |
| [`intraday_live_check_20261117.md`](intraday_live_check_20261117.md) | active | 품질·CI | 2026-11-17 | - | - |
| [`jeonnam_1075_blocked_50_20261115.md`](jeonnam_1075_blocked_50_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`jev_stage0_hold_review_20261206.md`](jev_stage0_hold_review_20261206.md) | active | 품질·CI | 2026-12-06 | - | - |
| [`jngj_annex_choice_20261115.md`](jngj_annex_choice_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`jngj_boundary_recheck_20261017.md`](jngj_boundary_recheck_20261017.md) | active | 품질·CI | 2026-10-17 | - | - |
| [`jngj_predecessor_apply_20261017.md`](jngj_predecessor_apply_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`judge_core4_fp9_20261220.md`](judge_core4_fp9_20261220.md) | active | 기타 | 2026-12-20 | - | 명시 기준 인용이 상투 음성 문단보다 우선하게 하여 대상 9건 전이 확인. 전체 판정 비교 24,530건 전이 30건(대상 9, 대상 밖 21)과 도구별 비교 차이 기록 |
| [`judge_hold_candidate_fallback_20261207.md`](judge_hold_candidate_fallback_20261207.md) | active | 기타 | 2026-12-07 | - | - |
| [`judge_hold_no_signal_27_20261207.md`](judge_hold_no_signal_27_20261207.md) | active | 기타 | 2026-12-07 | - | 코디네이터 검증 반려 사항 반영(2026-12-07): suc_code 의미 정정(낙030022=제한적최저가, 적격심사 아님), 출처 명시(raw_data JSON sucsfbidMthdCd), 분류 건수 정합(주분류 합계 27, 보조 표시 별도 열) |
| [`judge_key_shadow_20261224.md`](judge_key_shadow_20261224.md) | active | 기타 | 2026-12-24 | - | - |
| [`judge_price_cite_p1p2_20261218.md`](judge_price_cite_p1p2_20261218.md) | active | 모델·예측 | 2026-12-18 | - | 적격심사 문장 안의 최저가격 오탐 9건을 가격 단독 확정에서 제외하고, 준용 문장 안의 행정안전부 기준 후보를 제외. 동일 기준일 전체 판정 비교 결과를 포함 |
| [`judge_read_fix_20261226.md`](judge_read_fix_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`jungyong_claim_audit_20261115.md`](jungyong_claim_audit_20261115.md) | active | 품질·CI | 2026-11-15 | - | - |
| [`kac_annex_3_2_register_20261017.md`](kac_annex_3_2_register_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`kac_partial_followup_20261015.md`](kac_partial_followup_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`kac_register_20261017.md`](kac_register_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`kac_regulation_followup_20261015.md`](kac_regulation_followup_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`kac_unregistered_annex_20261017.md`](kac_unregistered_annex_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`kb_builder_memory_exhaustion_20260908.md`](kb_builder_memory_exhaustion_20260908.md) | active | 성능·측정 | 2026-09-08 | - | - |
| [`kb_collected_count_perf_20261124.md`](kb_collected_count_perf_20261124.md) | active | 성능·측정 | 2026-11-24 | - | - |
| [`kb_index_memory_verification_20260909.md`](kb_index_memory_verification_20260909.md) | active | 성능·측정 | 2026-09-09 | - | - |
| [`kb_index_memory_waveap_verification_20260909.md`](kb_index_memory_waveap_verification_20260909.md) | active | 성능·측정 | 2026-09-09 | - | - |
| [`kb_max_documents_520k_20260909.md`](kb_max_documents_520k_20260909.md) | active | KB·RAG | 2026-09-09 | - | - |
| [`kdhc_branch_codes_20261115.md`](kdhc_branch_codes_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`kdhc_krc_sources_20261107.md`](kdhc_krc_sources_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`kdhc_quant_20260818_20261107.md`](kdhc_quant_20260818_20261107.md) | active | 기타 | 2026-08-18 | - | - |
| [`kdhc_tech_criteria_2025_version_20261116.md`](kdhc_tech_criteria_2025_version_20261116.md) | active | 기타 | 2026-11-16 | - | - |
| [`keco_standard_20261226.md`](keco_standard_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`key2025_a_20261225.md`](key2025_a_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`key2025_b_20261225.md`](key2025_b_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`key2025_rules_20261225.md`](key2025_rules_20261225.md) | active | 모델·예측 | 2026-12-25 | - | - |
| [`key29_fix_a_20261224.md`](key29_fix_a_20261224.md) | active | 기타 | 2026-12-24 | - | - |
| [`key29_fix_b_20261225.md`](key29_fix_b_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`key_equiv_regions_20261225.md`](key_equiv_regions_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`koem_branch_code_gap_20261015.md`](koem_branch_code_gap_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`kst_now_fix_regression_20261107.md`](kst_now_fix_regression_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`kst_utc_mixing_audit_20261107.md`](kst_utc_mixing_audit_20261107.md) | active | 품질·CI | 2026-11-07 | - | - |
| [`land_transport_lwlt_source_20261107.md`](land_transport_lwlt_source_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`ledger_cancel_notice_impact_20261107.md`](ledger_cancel_notice_impact_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`lexical_channel_latency_effect_20260828.md`](lexical_channel_latency_effect_20260828.md) | active | 성능·측정 | 2026-08-28 | - | - |
| [`llm_generalization_judgment_20260827.md`](llm_generalization_judgment_20260827.md) | active | KB·RAG | 2026-08-27 | - | - |
| [`llm_model_comparison_e4b_e2b_20260824.md`](llm_model_comparison_e4b_e2b_20260824.md) | active | KB·RAG | 2026-08-24 | - | - |
| [`llm_quality_e4b_e2b_20260824.md`](llm_quality_e4b_e2b_20260824.md) | active | KB·RAG | 2026-08-24 | - | - |
| [`llm_quality_fixture_20260824.md`](llm_quality_fixture_20260824.md) | active | KB·RAG | 2026-08-24 | - | - |
| [`llm_quality_fixture_v2_confirmation_20260827.md`](llm_quality_fixture_v2_confirmation_20260827.md) | active | KB·RAG | 2026-08-27 | - | - |
| [`llm_quality_v2_e4b_e2b_20260825.md`](llm_quality_v2_e4b_e2b_20260825.md) | active | KB·RAG | 2026-08-25 | - | - |
| [`llm_quality_v3_e4b_e2b_20260825.md`](llm_quality_v3_e4b_e2b_20260825.md) | active | KB·RAG | 2026-08-25 | - | - |
| [`llm_quality_v4_e4b_e2b_20260826.md`](llm_quality_v4_e4b_e2b_20260826.md) | active | KB·RAG | 2026-08-26 | - | - |
| [`local_10eok_lwlt_derivation_20261006.md`](local_10eok_lwlt_derivation_20261006.md) | active | 기타 | 2026-10-06 | - | - |
| [`local_10eok_lwlt_sources_20261006.md`](local_10eok_lwlt_sources_20261006.md) | active | 기타 | 2026-10-06 | - | - |
| [`local_academic_band_apply_20261017.md`](local_academic_band_apply_20261017.md) | active | 모델·예측 | 2026-10-17 | - | - |
| [`local_annex_30_regression_20261107.md`](local_annex_30_regression_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`local_annex_edition_mapping_audit_20261208.md`](local_annex_edition_mapping_audit_20261208.md) | active | 품질·CI | 2026-12-08 | - | - |
| [`local_annex_reread_20261015.md`](local_annex_reread_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`local_entity_69_citation_check_20261106.md`](local_entity_69_citation_check_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`local_entity_a_route_regression_20261106.md`](local_entity_a_route_regression_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`local_entity_pps_route_regression_20261106.md`](local_entity_pps_route_regression_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`local_exec_standard_lwlt_20261006.md`](local_exec_standard_lwlt_20261006.md) | active | 기타 | 2026-10-06 | - | - |
| [`local_general_fallback_source_check_20261107.md`](local_general_fallback_source_check_20261107.md) | active | 품질·CI | 2026-11-07 | - | - |
| [`local_hwp_annex_lwlt_20261006.md`](local_hwp_annex_lwlt_20261006.md) | active | 기타 | 2026-10-06 | - | - |
| [`local_lwlt_announcement_measure_20261005.md`](local_lwlt_announcement_measure_20261005.md) | active | 성능·측정 | 2026-10-05 | - | - |
| [`local_lwlt_audit_20261005.md`](local_lwlt_audit_20261005.md) | active | 품질·CI | 2026-10-05 | - | - |
| [`local_lwlt_seoul_gg_derivation_20261013.md`](local_lwlt_seoul_gg_derivation_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`local_lwlt_sources_supplement_20261005.md`](local_lwlt_sources_supplement_20261005.md) | active | 기타 | 2026-10-05 | - | - |
| [`local_mapping_gap_applicable_law_20261106.md`](local_mapping_gap_applicable_law_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`local_not_found_basis_20261019.md`](local_not_found_basis_20261019.md) | active | 기타 | 2026-10-19 | - | - |
| [`local_pass_clause_20261226.md`](local_pass_clause_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`local_quant_a_20261225.md`](local_quant_a_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`local_quant_b_20261225.md`](local_quant_b_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`local_region_limit_amount_20261018.md`](local_region_limit_amount_20261018.md) | active | 모델·예측 | 2026-10-18 | - | - |
| [`local_rule_gap_prep_20261015.md`](local_rule_gap_prep_20261015.md) | active | 품질·CI | 2026-10-15 | - | - |
| [`local_rule_not_found_38_source_20261106.md`](local_rule_not_found_38_source_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`local_rule_not_found_76_source_20261106.md`](local_rule_not_found_76_source_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`local_rule_not_found_types_20261018.md`](local_rule_not_found_types_20261018.md) | active | 품질·CI | 2026-10-18 | - | - |
| [`lwlt_notice_vs_rule_audit_20261106.md`](lwlt_notice_vs_rule_audit_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`lwlt_region_rule_value_check_20261106.md`](lwlt_region_rule_value_check_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`m7_auto_approve_sandbox_design_20261012.md`](m7_auto_approve_sandbox_design_20261012.md) | active | 기타 | 2026-10-12 | - | - |
| [`manual_eval_extraction_pilot_20261106.md`](manual_eval_extraction_pilot_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`manual_eval_input_apply_20261017.md`](manual_eval_input_apply_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`manual_eval_reclass_pin_20261207.md`](manual_eval_reclass_pin_20261207.md) | active | 기타 | 2026-12-07 | - | - |
| [`manual_eval_rule_key_precision_20261208.md`](manual_eval_rule_key_precision_20261208.md) | active | 품질·CI | 2026-12-08 | - | - |
| [`manual_reclass_evidence_20261203.md`](manual_reclass_evidence_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`measurement_triple_20260824.md`](measurement_triple_20260824.md) | active | 성능·측정 | 2026-08-24 | - | - |
| [`meili_incremental_cost_20261225.md`](meili_incremental_cost_20261225.md) | active | KB·RAG | 2026-12-25 | - | - |
| [`meili_incremental_slow_20261223.md`](meili_incremental_slow_20261223.md) | active | KB·RAG | 2026-12-23 | - | - |
| [`meili_ranking_sort_first_20261124.md`](meili_ranking_sort_first_20261124.md) | active | KB·RAG | 2026-11-24 | - | - |
| [`meili_volume_audit_20261222.md`](meili_volume_audit_20261222.md) | active | KB·RAG | 2026-12-22 | - | 재작업: CPU 단위 정정(25%=0.25코어, 14코어 VM), API 통계(databaseSize 24.30GB·used 18.29GB·문서 8,519,257·대기 0) 반영, 소량 증분 색인 지연 원인(prefixSearch indexingTime·word prefix 후처리 91.3%) 절과 원인별 개선안 표 추가 |
| [`member_recommended_price_20261116.md`](member_recommended_price_20261116.md) | active | 모델·예측 | 2026-11-16 | - | - |
| [`merge_wait_breakdown_20261221.md`](merge_wait_breakdown_20261221.md) | active | 기타 | 2026-12-21 | - | - |
| [`method_cross_check_regression_20261107.md`](method_cross_check_regression_20261107.md) | active | 품질·CI | 2026-11-07 | - | - |
| [`method_name_mismatch_trace_20261107.md`](method_name_mismatch_trace_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`mnd_partial_followup_20261015.md`](mnd_partial_followup_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`moe_cdw_rules_apply_20261017.md`](moe_cdw_rules_apply_20261017.md) | active | 모델·예측 | 2026-10-17 | - | - |
| [`mois_academic_band_old_versions_20261118.md`](mois_academic_band_old_versions_20261118.md) | active | 모델·예측 | 2026-11-18 | - | - |
| [`mois_academic_band_recheck_20261018.md`](mois_academic_band_recheck_20261018.md) | active | 모델·예측 | 2026-10-18 | - | - |
| [`mois_academic_old_versions_apply_20261118.md`](mois_academic_old_versions_apply_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`mois_annex4_formula_check_20261125.md`](mois_annex4_formula_check_20261125.md) | active | 품질·CI | 2026-11-25 | - | - |
| [`mois_apply_gap22_20261118.md`](mois_apply_gap22_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`mois_other_band_rule_source_20261106.md`](mois_other_band_rule_source_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`mois_other_general_source_20261107.md`](mois_other_general_source_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`mois_other_general_source_refetch_20261107.md`](mois_other_general_source_refetch_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`mois_tech_base_rate_20261118.md`](mois_tech_base_rate_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`mois_tech_rule_fix_20261118.md`](mois_tech_rule_fix_20261118.md) | active | 품질·CI | 2026-11-18 | - | - |
| [`mypy_24_classification_20260904.md`](mypy_24_classification_20260904.md) | active | 기타 | 2026-09-04 | - | - |
| [`mypy_argtype_block_20260826.md`](mypy_argtype_block_20260826.md) | active | 기타 | 2026-08-26 | - | - |
| [`mypy_debt_phase1_20260824.md`](mypy_debt_phase1_20260824.md) | active | 기타 | 2026-08-24 | - | - |
| [`mypy_mixed_blocks_20260826.md`](mypy_mixed_blocks_20260826.md) | active | 기타 | 2026-08-26 | - | - |
| [`mypy_special_blocks_20260826.md`](mypy_special_blocks_20260826.md) | active | 기타 | 2026-08-26 | - | - |
| [`negotiation_price_score_feasibility_20260918.md`](negotiation_price_score_feasibility_20260918.md) | active | 모델·예측 | 2026-09-18 | - | - |
| [`ng2a_negotiation_price_score_survey_20260910.md`](ng2a_negotiation_price_score_survey_20260910.md) | active | 모델·예측 | 2026-09-10 | - | - |
| [`ngram_edge_classes_measurement_20260901.md`](ngram_edge_classes_measurement_20260901.md) | active | 성능·측정 | 2026-09-01 | - | - |
| [`ngram_prefilter_paired_verdict_20260901.md`](ngram_prefilter_paired_verdict_20260901.md) | active | 기각·대안 | 2026-09-01 | - | - |
| [`nightly_drift_preflight_20260916.md`](nightly_drift_preflight_20260916.md) | active | 모델·예측 | 2026-09-16 | - | - |
| [`non_pred_price_211_20261107.md`](non_pred_price_211_20261107.md) | active | 모델·예측 | 2026-11-07 | - | - |
| [`non_qual_quant_eval_survey_20261203.md`](non_qual_quant_eval_survey_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`nosec_audit_20261012.md`](nosec_audit_20261012.md) | active | 품질·CI | 2026-10-12 | - | - |
| [`not_computable_9_trace_20261107.md`](not_computable_9_trace_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`notice_amount_2027_20261225.md`](notice_amount_2027_20261225.md) | active | 모델·예측 | 2026-12-25 | - | - |
| [`notice_amount_fix_20261017.md`](notice_amount_fix_20261017.md) | active | 모델·예측 | 2026-10-17 | - | - |
| [`notice_amount_source_20261017.md`](notice_amount_source_20261017.md) | active | 모델·예측 | 2026-10-17 | - | - |
| [`notice_pass_score_20261226.md`](notice_pass_score_20261226.md) | active | 모델·예측 | 2026-12-26 | - | - |
| [`npp_message_20261107.md`](npp_message_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`number_mismatch_4_20261107.md`](number_mismatch_4_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`numeric_error_taxonomy_20260826.md`](numeric_error_taxonomy_20260826.md) | active | 기타 | 2026-08-26 | - | - |
| [`observability_stack_survey_20260902.md`](observability_stack_survey_20260902.md) | active | 기타 | 2026-09-02 | - | - |
| [`ocr_flaky_test_20261018.md`](ocr_flaky_test_20261018.md) | active | 품질·CI | 2026-10-18 | - | - |
| [`ocr_flaky_test_20261115.md`](ocr_flaky_test_20261115.md) | active | 품질·CI | 2026-11-15 | - | - |
| [`ocr_test_flaky_20261111.md`](ocr_test_flaky_20261111.md) | active | 품질·CI | 2026-11-11 | - | - |
| [`offload_latency_20260921.md`](offload_latency_20260921.md) | active | 성능·측정 | 2026-09-21 | - | - |
| [`old_version_source_ready_20261118.md`](old_version_source_ready_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`ollama_c4_measure_20260823.md`](ollama_c4_measure_20260823.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`ollama_parallel_remeasure_20261122.md`](ollama_parallel_remeasure_20261122.md) | active | 성능·측정 | 2026-11-22 | - | - |
| [`opencode_go_worker_model_comparison_20261124.md`](opencode_go_worker_model_comparison_20261124.md) | active | 모델·예측 | 2026-11-24 | - | - |
| [`openg_rbidno_uniqueness_20261102.md`](openg_rbidno_uniqueness_20261102.md) | active | 기타 | 2026-11-02 | - | - |
| [`ord_mismatch_20260928.md`](ord_mismatch_20260928.md) | active | 기타 | 2026-09-28 | - | - |
| [`p1_1_merge_target_sha_pinning.md`](p1_1_merge_target_sha_pinning.md) | active | 기타 | 2026-08-23 | - | - |
| [`p1_2_benchmark_provenance.md`](p1_2_benchmark_provenance.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`p1_provenance_binding_20260823.md`](p1_provenance_binding_20260823.md) | active | 기타 | 2026-08-23 | - | - |
| [`p2_2_stale_lock_ownership.md`](p2_2_stale_lock_ownership.md) | active | 기타 | - | - | - |
| [`p2_3r_strict_json_evidence.md`](p2_3r_strict_json_evidence.md) | active | 기타 | - | - | - |
| [`partial_institution_sources_20261013.md`](partial_institution_sources_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`past_criteria_rule_map_20261013.md`](past_criteria_rule_map_20261013.md) | active | 품질·CI | 2026-10-13 | - | - |
| [`past_notice_method_pilot_20261013.md`](past_notice_method_pilot_20261013.md) | active | 기타 | 2026-10-13 | - | - |
| [`past_notice_method_remeasure_20261013.md`](past_notice_method_remeasure_20261013.md) | active | 성능·측정 | 2026-10-13 | - | - |
| [`police_split_citation_key_20261224.md`](police_split_citation_key_20261224.md) | active | 기타 | 2026-12-24 | - | - |
| [`post_rev_old_annex_apply_20261017.md`](post_rev_old_annex_apply_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`pps_band_1e2e_check_20261106.md`](pps_band_1e2e_check_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`pps_band_5_15_20261015.md`](pps_band_5_15_20261015.md) | active | 모델·예측 | 2026-10-15 | - | - |
| [`pps_band_rescue_regression_20261106.md`](pps_band_rescue_regression_20261106.md) | active | 모델·예측 | 2026-11-06 | - | - |
| [`pps_cited_local_20261225.md`](pps_cited_local_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`pps_flat_zone_source_20261005.md`](pps_flat_zone_source_20261005.md) | active | 기타 | 2026-10-05 | - | - |
| [`pps_lwlt_basis_20261005.md`](pps_lwlt_basis_20261005.md) | active | 기타 | 2026-10-05 | - | - |
| [`pps_pre_band_source_check_20261107.md`](pps_pre_band_source_check_20261107.md) | active | 모델·예측 | 2026-11-07 | - | - |
| [`pps_servc_qual_history_20261013.md`](pps_servc_qual_history_20261013.md) | active | 모델·예측 | 2026-10-13 | - | - |
| [`pps_servc_tech_qual_history_20261013.md`](pps_servc_tech_qual_history_20261013.md) | active | 모델·예측 | 2026-10-13 | - | - |
| [`pps_tech_lwlt_pre_20260526.md`](pps_tech_lwlt_pre_20260526.md) | active | 기타 | 2026-05-26 | - | - |
| [`pps_tech_lwlt_rate_compare_20261015.md`](pps_tech_lwlt_rate_compare_20261015.md) | active | 기타 | 2026-10-15 | - | - |
| [`pq_followup_link_20261107.md`](pq_followup_link_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`pq_followup_match_20261107.md`](pq_followup_match_20261107.md) | active | 기타 | 2026-11-07 | - | - |
| [`prearng_dminstt_match_20261007.md`](prearng_dminstt_match_20261007.md) | active | 기타 | 2026-10-07 | - | - |
| [`prearng_gap_20261225.md`](prearng_gap_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`prearng_price_collection_feasibility_20261006.md`](prearng_price_collection_feasibility_20261006.md) | active | 모델·예측 | 2026-10-06 | - | - |
| [`predict_coldstart_analysis.md`](predict_coldstart_analysis.md) | active | 모델·예측 | 2026-08-22 | - | - |
| [`predict_coldstart_instrumentation.md`](predict_coldstart_instrumentation.md) | active | 모델·예측 | 2026-08-22 | - | - |
| [`priority_21_citation_check_20261106.md`](priority_21_citation_check_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`prod_ready_a_20261225.md`](prod_ready_a_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`prov_start_end_invalidation_20260823.md`](prov_start_end_invalidation_20260823.md) | active | 기타 | 2026-08-23 | - | - |
| [`psi_drift_wiring_20260902.md`](psi_drift_wiring_20260902.md) | active | 모델·예측 | 2026-09-02 | - | - |
| [`q21_retrieval_miss_20260830.md`](q21_retrieval_miss_20260830.md) | active | KB·RAG | 2026-08-30 | - | - |
| [`qual_chungnam_2026_1235_hwpx_20261008.md`](qual_chungnam_2026_1235_hwpx_20261008.md) | active | 기타 | 2026-10-08 | - | - |
| [`qual_chungnam_2026_1235_hwpx_review_20261009.md`](qual_chungnam_2026_1235_hwpx_review_20261009.md) | active | 품질·CI | 2026-10-09 | - | - |
| [`qual_missing_sources_20261007.md`](qual_missing_sources_20261007.md) | active | 기타 | 2026-10-07 | - | - |
| [`qual_missing_sources_retry_20261106.md`](qual_missing_sources_retry_20261106.md) | active | 기타 | 2026-11-06 | - | - |
| [`qualification_badge_regime_20261109.md`](qualification_badge_regime_20261109.md) | active | 기타 | 2026-11-09 | - | - |
| [`qualification_institution_criteria_freq_20261207.md`](qualification_institution_criteria_freq_20261207.md) | active | 기타 | 2026-12-07 | - | - |
| [`quant_band_base_amount_fallback_20261003.md`](quant_band_base_amount_fallback_20261003.md) | active | 모델·예측 | 2026-10-03 | - | - |
| [`quant_core4_rest_20261226.md`](quant_core4_rest_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`quant_equipment_input_20261226.md`](quant_equipment_input_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`quant_gb_waste_20261226.md`](quant_gb_waste_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`quant_table_rest_20261226.md`](quant_table_rest_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`query_latency_breakdown.md`](query_latency_breakdown.md) | active | 성능·측정 | 2026-08-22 | - | - |
| [`query_rag_latency_instrumentation.md`](query_rag_latency_instrumentation.md) | active | 성능·측정 | 2026-08-22 | - | - |
| [`r13_coldsql_timeout_verdict_20260907.md`](r13_coldsql_timeout_verdict_20260907.md) | active | 기각·대안 | 2026-09-07 | - | - |
| [`rag_adversarial_evaluation_plan.md`](rag_adversarial_evaluation_plan.md) | active | KB·RAG | 2026-09-14 | - | - |
| [`rag_coldsql_root_cause_20260913.md`](rag_coldsql_root_cause_20260913.md) | active | 성능·측정 | 2026-09-13 | - | - |
| [`rag_llm_segment_and_warmup_20260901.md`](rag_llm_segment_and_warmup_20260901.md) | active | KB·RAG | 2026-09-01 | - | - |
| [`rag_overrefusal_root_cause_20260915.md`](rag_overrefusal_root_cause_20260915.md) | active | KB·RAG | 2026-09-15 | - | - |
| [`rag_segment_harness_20260823.md`](rag_segment_harness_20260823.md) | active | KB·RAG | 2026-08-23 | - | - |
| [`rag_segment_metrics_20260828.md`](rag_segment_metrics_20260828.md) | active | KB·RAG | 2026-08-28 | - | - |
| [`rag_segments_measure_20260823.md`](rag_segments_measure_20260823.md) | active | 성능·측정 | 2026-08-23 | - | - |
| [`rag_stats_warm_memory_20261222.md`](rag_stats_warm_memory_20261222.md) | active | 성능·측정 | 2026-12-22 | - | - |
| [`rag_structured_sql_coldstart_20260830.md`](rag_structured_sql_coldstart_20260830.md) | active | KB·RAG | 2026-08-30 | - | - |
| [`read_path_ab_confirmation_20260919.md`](read_path_ab_confirmation_20260919.md) | active | 기타 | 2026-09-19 | - | - |
| [`read_path_concurrency_20260918.md`](read_path_concurrency_20260918.md) | active | 기타 | 2026-09-18 | - | - |
| [`read_path_g3_rescan_20260920.md`](read_path_g3_rescan_20260920.md) | active | 기타 | 2026-09-20 | - | - |
| [`reclass_f2_refetch_candidates_r11_20261204.md`](reclass_f2_refetch_candidates_r11_20261204.md) | active | 기타 | 2026-12-04 | - | - |
| [`reclass_gold_errors_20261221.md`](reclass_gold_errors_20261221.md) | active | 기타 | 2026-12-21 | - | 2026-12-23 정정: docs/analysis/reclass_p1_filter_fix_20261223.md |
| [`reclass_judge_precision_20261203.md`](reclass_judge_precision_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_missing_notice_sources_20261203.md`](reclass_missing_notice_sources_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_negative_quote_audit_r9_20261203.md`](reclass_negative_quote_audit_r9_20261203.md) | active | 품질·CI | 2026-12-03 | - | - |
| [`reclass_nosignal_meta_20261221.md`](reclass_nosignal_meta_20261221.md) | active | 기타 | 2026-12-21 | - | 원문 신호 없는 22건의 DB 메타데이터를 조사했다. 19건은 낙030009 수의시담+수의계약+전자시담+낙찰하한율 없음으로 비적격 방향이나 양성 R26BK01308849_000 이 같은 메타데이터라 채택 불가, 낙030002 1건도 양성 R26BK01827762_000 과 충돌한다. 낙030029 1건만 양성 충돌이 없으나 4개 업종 30.3%의 넓은 계열이고 기존 method family 차단과 중복이며, 낙030022 1건은 비적격 신호가 없다. |
| [`reclass_other_method_codes_20261203.md`](reclass_other_method_codes_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_p1_filter_fix_20261223.md`](reclass_p1_filter_fix_20261223.md) | active | 기타 | 2026-12-23 | - | - |
| [`reclass_r14_user_gold_20261204.md`](reclass_r14_user_gold_20261204.md) | active | 기타 | 2026-12-04 | - | - |
| [`reclass_r7_remaining_undetermined_20261203.md`](reclass_r7_remaining_undetermined_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_rule_coverage_20261203.md`](reclass_rule_coverage_20261203.md) | active | 품질·CI | 2026-12-03 | - | - |
| [`reclass_text_gap_20261203.md`](reclass_text_gap_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_undetermined_causes_20261203.md`](reclass_undetermined_causes_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_undetermined_causes_r8_20261203.md`](reclass_undetermined_causes_r8_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`reclass_undetermined_review_sheet_r11_20261204.md`](reclass_undetermined_review_sheet_r11_20261204.md) | active | 품질·CI | 2026-12-04 | - | - |
| [`regime_lag_65_check_20261107.md`](regime_lag_65_check_20261107.md) | active | 품질·CI | 2026-11-07 | - | - |
| [`regime_mismatch_predecessor_a_20261018.md`](regime_mismatch_predecessor_a_20261018.md) | active | 기타 | 2026-10-18 | - | - |
| [`regime_mismatch_predecessor_b_20261018.md`](regime_mismatch_predecessor_b_20261018.md) | active | 기타 | 2026-10-18 | - | - |
| [`regime_mismatch_predecessor_chungnam_20261019.md`](regime_mismatch_predecessor_chungnam_20261019.md) | active | 기타 | 2026-10-19 | - | - |
| [`regime_mismatch_predecessor_incheon_inst_20261019.md`](regime_mismatch_predecessor_incheon_inst_20261019.md) | active | 기타 | 2026-10-19 | - | - |
| [`regime_mismatch_rest_20261017.md`](regime_mismatch_rest_20261017.md) | active | 기타 | 2026-10-17 | - | - |
| [`remaining_block_codes_20261018.md`](remaining_block_codes_20261018.md) | active | 기타 | 2026-10-18 | - | - |
| [`rest_area_standard_20261226.md`](rest_area_standard_20261226.md) | active | 기타 | 2026-12-26 | - | - |
| [`result_collection_gap_20260926.md`](result_collection_gap_20260926.md) | active | 인프라·데이터 | 2026-09-26 | - | - |
| [`result_coverage_20261117.md`](result_coverage_20261117.md) | active | 기타 | 2026-11-17 | - | - |
| [`result_missing_cause_20261118.md`](result_missing_cause_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`retrain_memory_peak_20261224.md`](retrain_memory_peak_20261224.md) | active | 성능·측정 | 2026-12-24 | - | - |
| [`retrieval_miss_investigation_20260827.md`](retrieval_miss_investigation_20260827.md) | active | KB·RAG | 2026-08-27 | - | - |
| [`rule_not_found_32_fix_regression_20261106.md`](rule_not_found_32_fix_regression_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`rule_not_found_32_source_20261106.md`](rule_not_found_32_source_20261106.md) | active | 품질·CI | 2026-11-06 | - | - |
| [`rule_not_found_id_mismatch_20261015.md`](rule_not_found_id_mismatch_20261015.md) | active | 품질·CI | 2026-10-15 | - | - |
| [`rule_not_found_rest_20261017.md`](rule_not_found_rest_20261017.md) | active | 품질·CI | 2026-10-17 | - | - |
| [`runtime_source_provenance_20260823.md`](runtime_source_provenance_20260823.md) | active | 기타 | 2026-08-23 | - | - |
| [`s1.md`](s1.md) | active | 기타 | 2026-08-17 | - | - |
| [`s2.md`](s2.md) | active | 기타 | 2026-08-17 | - | - |
| [`s3.md`](s3.md) | active | 기타 | 2026-08-17 | - | - |
| [`sajeong_stats_refresh_20261110.md`](sajeong_stats_refresh_20261110.md) | active | 기타 | 2026-11-10 | - | - |
| [`schedule_run_log_20261111.md`](schedule_run_log_20261111.md) | active | 기타 | 2026-11-11 | - | - |
| [`score_table_coverage_20261117.md`](score_table_coverage_20261117.md) | active | 모델·예측 | 2026-11-17 | - | - |
| [`search_sync_incremental_20261116.md`](search_sync_incremental_20261116.md) | active | KB·RAG | 2026-11-16 | - | - |
| [`select_band_20261013.md`](select_band_20261013.md) | active | 모델·예측 | 2026-10-13 | - | - |
| [`semantic_query_spacing_20261103.md`](semantic_query_spacing_20261103.md) | active | 기타 | 2026-11-03 | - | - |
| [`serial_measurement_20260830.md`](serial_measurement_20260830.md) | active | 성능·측정 | 2026-08-30 | - | - |
| [`servc_2023_53_bkt_review_20261002.md`](servc_2023_53_bkt_review_20261002.md) | active | 모델·예측 | 2026-10-02 | - | - |
| [`servc_2023_53_original_attachments_20261003.md`](servc_2023_53_original_attachments_20261003.md) | active | 모델·예측 | 2026-10-03 | - | - |
| [`servc_2023_53_score_params_reconstruction.md`](servc_2023_53_score_params_reconstruction.md) | active | 모델·예측 | 2026-10-02 | - | - |
| [`servc_api_path_remeasurement_20260826.md`](servc_api_path_remeasurement_20260826.md) | active | 성능·측정 | 2026-08-26 | - | - |
| [`servc_core4_excess_target_20261223.md`](servc_core4_excess_target_20261223.md) | active | 모델·예측 | 2026-12-23 | - | - |
| [`servc_core4_floor_model_20261223.md`](servc_core4_floor_model_20261223.md) | active | 모델·예측 | 2026-12-23 | - | 한쪽 등각 예측 범위 재판정 합격, 보조 C 구간 포함률 88% 미만 |
| [`servc_core4_training_scope_20261223.md`](servc_core4_training_scope_20261223.md) | active | 모델·예측 | 2026-12-23 | - | - |
| [`servc_failed_bid_design_20260929.md`](servc_failed_bid_design_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`servc_failed_bid_symmetric_20260929.md`](servc_failed_bid_symmetric_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`servc_formula_collection_central_20261004.md`](servc_formula_collection_central_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_formula_collection_energy_20261004.md`](servc_formula_collection_energy_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_formula_collection_local_20261004.md`](servc_formula_collection_local_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_formula_kogas_qualification_20261004.md`](servc_formula_kogas_qualification_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_formula_recover_a_20261005.md`](servc_formula_recover_a_20261005.md) | active | 모델·예측 | 2026-10-05 | - | - |
| [`servc_formula_recover_b_20261005.md`](servc_formula_recover_b_20261005.md) | active | 모델·예측 | 2026-10-05 | - | - |
| [`servc_formula_recover_c_20261005.md`](servc_formula_recover_c_20261005.md) | active | 모델·예측 | 2026-10-05 | - | - |
| [`servc_formula_resolve_daegu_dapa_gg_20261005.md`](servc_formula_resolve_daegu_dapa_gg_20261005.md) | active | 모델·예측 | 2026-10-05 | - | - |
| [`servc_formula_userfiles_agency_20261004.md`](servc_formula_userfiles_agency_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_formula_userfiles_existing_20261004.md`](servc_formula_userfiles_existing_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_formula_userfiles_local_20261004.md`](servc_formula_userfiles_local_20261004.md) | active | 모델·예측 | 2026-10-04 | - | - |
| [`servc_g2b_manual_checklist_20260928.md`](servc_g2b_manual_checklist_20260928.md) | active | 모델·예측 | 2026-09-28 | - | - |
| [`servc_institution_axis_review_20261002.md`](servc_institution_axis_review_20261002.md) | active | 모델·예측 | 2026-10-02 | - | - |
| [`servc_local_contract_detection_20261002.md`](servc_local_contract_detection_20261002.md) | active | 모델·예측 | 2026-10-02 | - | - |
| [`servc_lwlt_missing_20260830.md`](servc_lwlt_missing_20260830.md) | active | 모델·예측 | 2026-08-30 | - | - |
| [`servc_lwlt_path_reconfirmation_20260901.md`](servc_lwlt_path_reconfirmation_20260901.md) | active | 모델·예측 | 2026-09-01 | - | - |
| [`servc_missing_lwlt_policy_20260902.md`](servc_missing_lwlt_policy_20260902.md) | active | 모델·예측 | 2026-09-02 | - | - |
| [`servc_positive_excess_20261223.md`](servc_positive_excess_20261223.md) | active | 모델·예측 | 2026-12-23 | - | - |
| [`servc_post_rules_audit_20260929.md`](servc_post_rules_audit_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`servc_pre20260526_rules_sourcing_20260929.md`](servc_pre20260526_rules_sourcing_20260929.md) | active | 모델·예측 | 2026-05-26 | - | - |
| [`servc_pre_rules_2023_53_reconstruction_20260929.md`](servc_pre_rules_2023_53_reconstruction_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`servc_pre_rules_2025_2026_tables_20260929.md`](servc_pre_rules_2025_2026_tables_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`servc_qual_unconfirmed_params_investigation.md`](servc_qual_unconfirmed_params_investigation.md) | active | 모델·예측 | 2026-10-01 | - | - |
| [`servc_qualification_backtest_baseline_20260929.md`](servc_qualification_backtest_baseline_20260929.md) | active | 모델·예측 | 2026-09-29 | - | - |
| [`servc_reason_fix_review_20261002.md`](servc_reason_fix_review_20261002.md) | active | 모델·예측 | 2026-10-02 | - | - |
| [`servc_retrain_memory_20260926.md`](servc_retrain_memory_20260926.md) | active | 성능·측정 | 2026-09-26 | - | - |
| [`servc_score_param_band_review_20261003.md`](servc_score_param_band_review_20261003.md) | active | 모델·예측 | 2026-10-03 | - | - |
| [`servc_table_mapping_reference.md`](servc_table_mapping_reference.md) | active | 모델·예측 | 2026-10-01 | - | - |
| [`servc_upstream_recheck_20260928.md`](servc_upstream_recheck_20260928.md) | active | 모델·예측 | 2026-09-28 | - | - |
| [`servc_win_outcome_experiments_20261223.md`](servc_win_outcome_experiments_20261223.md) | active | 모델·예측 | 2026-12-23 | - | - |
| [`session_git_ci_verify_20260918.md`](session_git_ci_verify_20260918.md) | active | 품질·CI | 2026-09-18 | - | - |
| [`session_hold_items_20260918.md`](session_hold_items_20260918.md) | active | 품질·CI | 2026-09-18 | - | - |
| [`session_start_verify_20260918.md`](session_start_verify_20260918.md) | active | 품질·CI | 2026-09-18 | - | - |
| [`sigterm_flake_20261225.md`](sigterm_flake_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`slow_paths_20261225.md`](slow_paths_20261225.md) | active | 기타 | 2026-12-25 | - | - |
| [`source_check_11_20261115.md`](source_check_11_20261115.md) | active | 품질·CI | 2026-11-15 | - | - |
| [`source_rescan_69_20261115.md`](source_rescan_69_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`ssr_e2e_scope_survey_20260902.md`](ssr_e2e_scope_survey_20260902.md) | active | 프론트엔드 | 2026-09-02 | - | - |
| [`standard_notice_attachment_20261117.md`](standard_notice_attachment_20261117.md) | active | 기타 | 2026-11-17 | - | - |
| [`state_code_consistency_audit_20260918.md`](state_code_consistency_audit_20260918.md) | active | 품질·CI | 2026-09-18 | - | - |
| [`stated_basis_routing_20261118.md`](stated_basis_routing_20261118.md) | active | 기타 | 2026-11-18 | - | - |
| [`stated_std_region_override_20261115.md`](stated_std_region_override_20261115.md) | active | 기타 | 2026-11-15 | - | - |
| [`stats_sql_latency_20261122.md`](stats_sql_latency_20261122.md) | active | 성능·측정 | 2026-11-22 | - | - |
| [`suite_stability_20261224.md`](suite_stability_20261224.md) | active | 기타 | 2026-12-24 | - | - |
| [`t1.md`](t1.md) | active | 기타 | 2026-08-18 | - | - |
| [`t2.md`](t2.md) | active | 기타 | - | - | - |
| [`t3.md`](t3.md) | active | 기타 | 2026-08-18 | - | - |
| [`tailwind4_migration_impact_20261003.md`](tailwind4_migration_impact_20261003.md) | active | 인프라·데이터 | 2026-10-03 | - | - |
| [`tailwind4_migration_result_20261004.md`](tailwind4_migration_result_20261004.md) | active | 인프라·데이터 | 2026-10-04 | - | - |
| [`task_007ee54eee22.md`](task_007ee54eee22.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_033ef1fb805d.md`](task_033ef1fb805d.md) | active | 품질·CI | - | - | - |
| [`task_0534350cf9a0.md`](task_0534350cf9a0.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_072fc411a3dc.md`](task_072fc411a3dc.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_07bcd5cf94e2.md`](task_07bcd5cf94e2.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_0806b3051833.md`](task_0806b3051833.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_085277f3ab30.md`](task_085277f3ab30.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_08afb35c2a9e.md`](task_08afb35c2a9e.md) | active | 품질·CI | - | - | - |
| [`task_093efcc53333.md`](task_093efcc53333.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_09a352270a13.md`](task_09a352270a13.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_0a181c70b200.md`](task_0a181c70b200.md) | active | 품질·CI | - | - | - |
| [`task_0bba466af5f3.md`](task_0bba466af5f3.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_0c19e7f85c83.md`](task_0c19e7f85c83.md) | active | 품질·CI | - | - | - |
| [`task_0cbd2032fc8b.md`](task_0cbd2032fc8b.md) | active | 품질·CI | - | - | - |
| [`task_0dfc2f73ee31.md`](task_0dfc2f73ee31.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_0ef63b963bf8.md`](task_0ef63b963bf8.md) | active | 품질·CI | 2026-08-25 | - | - |
| [`task_0efb961554ff.md`](task_0efb961554ff.md) | active | 품질·CI | - | - | - |
| [`task_0f4bd17b8384.md`](task_0f4bd17b8384.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_102090cd8d52.md`](task_102090cd8d52.md) | active | 품질·CI | 2026-08-27 | - | - |
| [`task_1032a244f885.md`](task_1032a244f885.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_1049283686bf.md`](task_1049283686bf.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_109829469d92.md`](task_109829469d92.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_1310a624a067.md`](task_1310a624a067.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_14ca214849b4.md`](task_14ca214849b4.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_15176df9c06f.md`](task_15176df9c06f.md) | active | 품질·CI | 2026-09-08 | - | - |
| [`task_154f97c11673.md`](task_154f97c11673.md) | active | 품질·CI | 2026-08-27 | - | - |
| [`task_1584401ebfcf.md`](task_1584401ebfcf.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_15b11c894c87.md`](task_15b11c894c87.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_1618389a316f.md`](task_1618389a316f.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_1a3b7d392b3e.md`](task_1a3b7d392b3e.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_1a63a0432aea.md`](task_1a63a0432aea.md) | active | 품질·CI | - | - | - |
| [`task_1a6eeab35699.md`](task_1a6eeab35699.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_1b92e3a1f7fb.md`](task_1b92e3a1f7fb.md) | active | 품질·CI | 2026-09-08 | - | - |
| [`task_1bf1ed2c2acc.md`](task_1bf1ed2c2acc.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_1da9f2a7d41f.md`](task_1da9f2a7d41f.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_217271924829.md`](task_217271924829.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_22512afde3d9.md`](task_22512afde3d9.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_22541627a79a.md`](task_22541627a79a.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_22fb73627e8c.md`](task_22fb73627e8c.md) | active | 품질·CI | - | - | - |
| [`task_234b47cdddc7.md`](task_234b47cdddc7.md) | active | 품질·CI | 2026-09-08 | - | - |
| [`task_259753e7edee.md`](task_259753e7edee.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_26056df2c840.md`](task_26056df2c840.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_27d0434b9814.md`](task_27d0434b9814.md) | active | 품질·CI | - | - | - |
| [`task_28394bf3d41f.md`](task_28394bf3d41f.md) | active | 품질·CI | - | - | - |
| [`task_2851e07d864d.md`](task_2851e07d864d.md) | active | 품질·CI | - | - | - |
| [`task_28970a2c7f37.md`](task_28970a2c7f37.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_29305aa797b8.md`](task_29305aa797b8.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_2a088c8fd07b.md`](task_2a088c8fd07b.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_2af7054896d0.md`](task_2af7054896d0.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_2bfaf7089ba5.md`](task_2bfaf7089ba5.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_2c66139a4a75.md`](task_2c66139a4a75.md) | active | 품질·CI | - | - | - |
| [`task_2d639c0bc1c6.md`](task_2d639c0bc1c6.md) | active | 품질·CI | - | - | - |
| [`task_2e5e76ac2508.md`](task_2e5e76ac2508.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_2e60da21b7db.md`](task_2e60da21b7db.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_2f833663090f.md`](task_2f833663090f.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_304f542fefbd.md`](task_304f542fefbd.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_323bfebce1e9.md`](task_323bfebce1e9.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_3329e9d1bebd.md`](task_3329e9d1bebd.md) | active | 품질·CI | - | - | - |
| [`task_345e27ea2812.md`](task_345e27ea2812.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_34f464043a1f.md`](task_34f464043a1f.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_36bfb6975d21.md`](task_36bfb6975d21.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_36dff76c2464.md`](task_36dff76c2464.md) | active | 품질·CI | - | - | - |
| [`task_38b3bb325d8e.md`](task_38b3bb325d8e.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_3a6355447a9d.md`](task_3a6355447a9d.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_3e2372d0400c.md`](task_3e2372d0400c.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_3e6c7d5bf5c1.md`](task_3e6c7d5bf5c1.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_40fc30422c75.md`](task_40fc30422c75.md) | active | 품질·CI | 2026-09-08 | - | - |
| [`task_4190ee358120.md`](task_4190ee358120.md) | active | 품질·CI | - | - | - |
| [`task_4465d5c617a0.md`](task_4465d5c617a0.md) | active | 품질·CI | - | - | - |
| [`task_44eb5fa51a0c.md`](task_44eb5fa51a0c.md) | active | 품질·CI | - | - | - |
| [`task_490d6d4f7d1f.md`](task_490d6d4f7d1f.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_4962455374cc.md`](task_4962455374cc.md) | active | 품질·CI | - | - | - |
| [`task_49975ee8d7ea.md`](task_49975ee8d7ea.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_49b8bc065322.md`](task_49b8bc065322.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_4a11c91c25e4.md`](task_4a11c91c25e4.md) | active | 품질·CI | - | - | - |
| [`task_4a485df361bd.md`](task_4a485df361bd.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_4ad3aa7470df.md`](task_4ad3aa7470df.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_4b88e29dc3f9.md`](task_4b88e29dc3f9.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_4d362235e897.md`](task_4d362235e897.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_4fcf2a95ff6f.md`](task_4fcf2a95ff6f.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_4ff8fb0ca9cd.md`](task_4ff8fb0ca9cd.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_50768bf0d9de.md`](task_50768bf0d9de.md) | active | 품질·CI | - | - | - |
| [`task_5428a2df9fe9.md`](task_5428a2df9fe9.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_5650d22846b3.md`](task_5650d22846b3.md) | active | 품질·CI | 2026-08-27 | - | - |
| [`task_5674e5f5008a.md`](task_5674e5f5008a.md) | active | 품질·CI | 2026-08-25 | - | - |
| [`task_56972f3284cb.md`](task_56972f3284cb.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_57653494cbff.md`](task_57653494cbff.md) | active | 품질·CI | 2026-08-27 | - | - |
| [`task_57b62635a363.md`](task_57b62635a363.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_58593d56ea19.md`](task_58593d56ea19.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_5954f49f25a0.md`](task_5954f49f25a0.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_5c9b902db68f.md`](task_5c9b902db68f.md) | active | 품질·CI | - | - | - |
| [`task_5df3f4d1da4f.md`](task_5df3f4d1da4f.md) | active | 품질·CI | 2026-08-25 | - | - |
| [`task_5e66c4c224d4.md`](task_5e66c4c224d4.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_60ec2a1417ac.md`](task_60ec2a1417ac.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_60f2062df7f7.md`](task_60f2062df7f7.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_619c731fee76.md`](task_619c731fee76.md) | active | 품질·CI | - | - | - |
| [`task_6304378e4a69.md`](task_6304378e4a69.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_63f8823e4969.md`](task_63f8823e4969.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_6672607b1c01.md`](task_6672607b1c01.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_67e934d9fa15.md`](task_67e934d9fa15.md) | active | 품질·CI | - | - | - |
| [`task_687f4a0d683c.md`](task_687f4a0d683c.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_69142134cabc.md`](task_69142134cabc.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_6c4678a375c2.md`](task_6c4678a375c2.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_6c66e96b551b.md`](task_6c66e96b551b.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_6d21228d563c.md`](task_6d21228d563c.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_6da3b6252944.md`](task_6da3b6252944.md) | active | 품질·CI | 2026-09-08 | - | - |
| [`task_74712e3bf4ad.md`](task_74712e3bf4ad.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_75eda04c0e78.md`](task_75eda04c0e78.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_76587799510f.md`](task_76587799510f.md) | active | 품질·CI | 2026-08-25 | - | - |
| [`task_76e874acc927.md`](task_76e874acc927.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_78b8425799bd.md`](task_78b8425799bd.md) | active | 품질·CI | - | - | - |
| [`task_792ae782ed49.md`](task_792ae782ed49.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_7970dc7606b8.md`](task_7970dc7606b8.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_7ab7d19b1a10.md`](task_7ab7d19b1a10.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_7aecb23da179.md`](task_7aecb23da179.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_7ba76bc4cb71.md`](task_7ba76bc4cb71.md) | active | 품질·CI | - | - | - |
| [`task_7bd2943e69b5.md`](task_7bd2943e69b5.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_7db7ea0df02a.md`](task_7db7ea0df02a.md) | active | 품질·CI | - | - | - |
| [`task_7e2759654663.md`](task_7e2759654663.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_7f0659b4d4fc.md`](task_7f0659b4d4fc.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_7fb5dc887992.md`](task_7fb5dc887992.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_7ff48226be33.md`](task_7ff48226be33.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_7ff9116d6561.md`](task_7ff9116d6561.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_801947f162b6.md`](task_801947f162b6.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_80f95ece9335.md`](task_80f95ece9335.md) | active | 품질·CI | - | - | - |
| [`task_817dbd6a2a28.md`](task_817dbd6a2a28.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_82b3c4587fbe.md`](task_82b3c4587fbe.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_82b9a808dc6a.md`](task_82b9a808dc6a.md) | active | 품질·CI | - | - | - |
| [`task_8512dbfc034b.md`](task_8512dbfc034b.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_8915e5d1e53f.md`](task_8915e5d1e53f.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_89889f5622f0.md`](task_89889f5622f0.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_89a6734a0df5.md`](task_89a6734a0df5.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_8a0cca3400f6.md`](task_8a0cca3400f6.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_8a3ab0739044.md`](task_8a3ab0739044.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_8cf66bb59ade.md`](task_8cf66bb59ade.md) | active | 품질·CI | - | - | - |
| [`task_8f19bd20b52a.md`](task_8f19bd20b52a.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_931b1e6c5a1e.md`](task_931b1e6c5a1e.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_93d4fd925462.md`](task_93d4fd925462.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_943261d27926.md`](task_943261d27926.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_95b03278c33b.md`](task_95b03278c33b.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_971c2f56f882.md`](task_971c2f56f882.md) | active | 품질·CI | 2026-08-29 | - | - |
| [`task_9988e8a4f332.md`](task_9988e8a4f332.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_9ac5a04f4eb1.md`](task_9ac5a04f4eb1.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_9afe32007e75.md`](task_9afe32007e75.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_9fe129597faf.md`](task_9fe129597faf.md) | active | 품질·CI | 2026-08-27 | - | - |
| [`task_a1af58140a39.md`](task_a1af58140a39.md) | active | 품질·CI | - | - | - |
| [`task_a2001db0f587.md`](task_a2001db0f587.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_a2659e1332c4.md`](task_a2659e1332c4.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_a40b9309a832.md`](task_a40b9309a832.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_a48917d63a07.md`](task_a48917d63a07.md) | active | 품질·CI | - | - | - |
| [`task_a4ee1c96348b.md`](task_a4ee1c96348b.md) | active | 품질·CI | 2026-09-07 | - | - |
| [`task_a650d904b80a.md`](task_a650d904b80a.md) | active | 품질·CI | - | - | - |
| [`task_a8467bf4c4a5.md`](task_a8467bf4c4a5.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_a9888187277a.md`](task_a9888187277a.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_aaa3793b55f9.md`](task_aaa3793b55f9.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_ac156735df14.md`](task_ac156735df14.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_ac1c2f9da231.md`](task_ac1c2f9da231.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_ad2486bbb6bc.md`](task_ad2486bbb6bc.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_af1_gate_retry.md`](task_af1_gate_retry.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_af2_opencode_delivery.md`](task_af2_opencode_delivery.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_af4d7316b2d3.md`](task_af4d7316b2d3.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_arq_harness_integrity.md`](task_arq_harness_integrity.md) | active | 인프라·데이터 | 2026-08-24 | - | - |
| [`task_b39d478921fd.md`](task_b39d478921fd.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_b6a22676a8af.md`](task_b6a22676a8af.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_b6cef03e3887.md`](task_b6cef03e3887.md) | active | 품질·CI | - | - | - |
| [`task_b7f70a86d03e.md`](task_b7f70a86d03e.md) | active | 품질·CI | - | - | - |
| [`task_ba5614889a6f.md`](task_ba5614889a6f.md) | active | 품질·CI | - | - | - |
| [`task_bbe173506d13.md`](task_bbe173506d13.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_bd846f86dc0b.md`](task_bd846f86dc0b.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_bdf61eec4069.md`](task_bdf61eec4069.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_bedb4b8bf44b.md`](task_bedb4b8bf44b.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_benchmark_foundation.md`](task_benchmark_foundation.md) | active | 성능·측정 | 2026-08-24 | - | - |
| [`task_c7da7b57943f.md`](task_c7da7b57943f.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_c8e14bf8d6cd.md`](task_c8e14bf8d6cd.md) | active | 품질·CI | - | - | - |
| [`task_ca4426a52f9b.md`](task_ca4426a52f9b.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_ca9b69568ca4.md`](task_ca9b69568ca4.md) | active | 품질·CI | 2026-08-29 | - | - |
| [`task_cabad8162fd7.md`](task_cabad8162fd7.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_cb09b06aa7ac.md`](task_cb09b06aa7ac.md) | active | 품질·CI | - | - | - |
| [`task_cc9d7da6e8e4.md`](task_cc9d7da6e8e4.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_cd74b709edb0.md`](task_cd74b709edb0.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_cd8421ddd466.md`](task_cd8421ddd466.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_coldstart_warmup_rework.md`](task_coldstart_warmup_rework.md) | active | 품질·CI | 2026-08-22 | - | - |
| [`task_current_state_cleanup_rework.md`](task_current_state_cleanup_rework.md) | active | 품질·CI | 2026-08-22 | - | - |
| [`task_d012a27f6c18.md`](task_d012a27f6c18.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_d1bfaebc6bd3.md`](task_d1bfaebc6bd3.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_d20d24872128.md`](task_d20d24872128.md) | active | 품질·CI | 2026-09-08 | - | - |
| [`task_d263b92822bb.md`](task_d263b92822bb.md) | active | 품질·CI | 2026-09-02 | - | - |
| [`task_d33cbcec73c1.md`](task_d33cbcec73c1.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_d36931fe938b.md`](task_d36931fe938b.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_d535721d10d9.md`](task_d535721d10d9.md) | active | 품질·CI | - | - | - |
| [`task_d73439117217.md`](task_d73439117217.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_d87186af3616.md`](task_d87186af3616.md) | active | 품질·CI | 2026-08-27 | - | - |
| [`task_d892eca5b0c4.md`](task_d892eca5b0c4.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_d8f51c794b48.md`](task_d8f51c794b48.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_d90898d8f04f.md`](task_d90898d8f04f.md) | active | 품질·CI | - | - | - |
| [`task_d90da80dacf3.md`](task_d90da80dacf3.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_d9527d72e596.md`](task_d9527d72e596.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_d9dca35fbf0f.md`](task_d9dca35fbf0f.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_da6671df0347.md`](task_da6671df0347.md) | active | 품질·CI | - | - | - |
| [`task_dc563d276c5a.md`](task_dc563d276c5a.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_dd5fa6c22bab.md`](task_dd5fa6c22bab.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_dd956f60809d.md`](task_dd956f60809d.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_dda88e2e6fe3.md`](task_dda88e2e6fe3.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_e08405bf8ce1.md`](task_e08405bf8ce1.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_e3a7054546c4.md`](task_e3a7054546c4.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_e4761891ba38.md`](task_e4761891ba38.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_e5_live_path_hint.md`](task_e5_live_path_hint.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_e860cec0fde5.md`](task_e860cec0fde5.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_e8950ca99974.md`](task_e8950ca99974.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_ea688271d62b.md`](task_ea688271d62b.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_ea8ae09336e5.md`](task_ea8ae09336e5.md) | active | 품질·CI | 2026-08-28 | - | - |
| [`task_eab38e36551f.md`](task_eab38e36551f.md) | active | 품질·CI | 2026-08-26 | - | - |
| [`task_ef0da6612975.md`](task_ef0da6612975.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_ef2f12867e6a.md`](task_ef2f12867e6a.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_ef39109bd5a5.md`](task_ef39109bd5a5.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_f1cbfc0d73c2.md`](task_f1cbfc0d73c2.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_f2_search_delegation.md`](task_f2_search_delegation.md) | active | KB·RAG | 2026-08-30 | - | - |
| [`task_f2d04cab05a2.md`](task_f2d04cab05a2.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_f3_ngram_fulltext_probe.md`](task_f3_ngram_fulltext_probe.md) | active | KB·RAG | 2026-08-30 | - | - |
| [`task_f435b4db3710.md`](task_f435b4db3710.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_f4651d2ec6ef.md`](task_f4651d2ec6ef.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_f494424ee328.md`](task_f494424ee328.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_f50eb8c4d5c0.md`](task_f50eb8c4d5c0.md) | active | 품질·CI | 2026-08-30 | - | - |
| [`task_f7bde5d00f87.md`](task_f7bde5d00f87.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_fcf76f789b4d.md`](task_fcf76f789b4d.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_fd161cb69264.md`](task_fd161cb69264.md) | active | 품질·CI | 2026-09-06 | - | - |
| [`task_fd3bcd11531f.md`](task_fd3bcd11531f.md) | active | 품질·CI | 2026-09-03 | - | - |
| [`task_fe40e063a6d9.md`](task_fe40e063a6d9.md) | active | 품질·CI | 2026-08-31 | - | - |
| [`task_fea75d942a16.md`](task_fea75d942a16.md) | active | 품질·CI | 2026-08-25 | - | - |
| [`task_ffe453b30f9d.md`](task_ffe453b30f9d.md) | active | 품질·CI | 2026-08-25 | - | - |
| [`task_i_h_ngram_edge_assertions.md`](task_i_h_ngram_edge_assertions.md) | active | KB·RAG | 2026-08-31 | - | - |
| [`task_intent_w4_model_registry.md`](task_intent_w4_model_registry.md) | active | 모델·예측 | 2026-08-17 | - | - |
| [`task_j1_reviewer_json_recovery.md`](task_j1_reviewer_json_recovery.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_j3_if_review.md`](task_j3_if_review.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_k3_dispatch_test_regression.md`](task_k3_dispatch_test_regression.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_k4_supervision_hardening.md`](task_k4_supervision_hardening.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_orca_capsule_contract_rework.md`](task_orca_capsule_contract_rework.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_orca_ops_boundary.md`](task_orca_ops_boundary.md) | active | 품질·CI | 2026-08-24 | - | - |
| [`task_p95_bench.md`](task_p95_bench.md) | active | 성능·측정 | 2026-08-22 | - | - |
| [`task_query_latency_rework.md`](task_query_latency_rework.md) | active | 성능·측정 | 2026-08-22 | - | - |
| [`task_rag_harness_integrity.md`](task_rag_harness_integrity.md) | active | KB·RAG | 2026-08-24 | - | - |
| [`task_s1.md`](task_s1.md) | active | 품질·CI | - | - | - |
| [`task_s2.md`](task_s2.md) | active | 품질·CI | 2026-08-18 | - | - |
| [`task_s3.md`](task_s3.md) | active | 품질·CI | 2026-08-18 | - | - |
| [`task_sonnet5_routing_review.md`](task_sonnet5_routing_review.md) | active | 품질·CI | 2026-09-04 | - | - |
| [`task_u1_windows_ci_hang.md`](task_u1_windows_ci_hang.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_u2_ngram_ci_contract.md`](task_u2_ngram_ci_contract.md) | active | KB·RAG | 2026-09-01 | - | - |
| [`task_u3_approval_and_reviewer.md`](task_u3_approval_and_reviewer.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_v1_windows_subprocess.md`](task_v1_windows_subprocess.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`task_w1_windows_fixture_delay.md`](task_w1_windows_fixture_delay.md) | active | 품질·CI | - | - | - |
| [`task_w2_catchup_ledger.md`](task_w2_catchup_ledger.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_wt_prepare.md`](task_wt_prepare.md) | active | 품질·CI | 2026-08-22 | - | - |
| [`task_x2_residual_cleanup.md`](task_x2_residual_cleanup.md) | active | 품질·CI | - | - | - |
| [`task_x4_model_swap_atomic.md`](task_x4_model_swap_atomic.md) | active | 모델·예측 | 2026-09-05 | - | - |
| [`task_x5_live_pointer_impl.md`](task_x5_live_pointer_impl.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_y1_muse_register.md`](task_y1_muse_register.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_z1_backup_retention.md`](task_z1_backup_retention.md) | active | 인프라·데이터 | 2026-09-05 | - | - |
| [`task_z1_windows_remaining.md`](task_z1_windows_remaining.md) | active | 품질·CI | - | - | - |
| [`task_z2_rowcount_truth.md`](task_z2_rowcount_truth.md) | active | 품질·CI | 2026-09-05 | - | - |
| [`task_z2_state_structuring.md`](task_z2_state_structuring.md) | active | 품질·CI | - | - | - |
| [`tdd_gate11_baseline_20261124.md`](tdd_gate11_baseline_20261124.md) | active | 품질·CI | 2026-11-24 | - | - |
| [`tech_non_price_input_20261117.md`](tech_non_price_input_20261117.md) | active | 모델·예측 | 2026-11-17 | - | - |
| [`tech_pre_rule_apply_20261017.md`](tech_pre_rule_apply_20261017.md) | active | 품질·CI | 2026-10-17 | - | - |
| [`tech_reclass_lwlt_overblock_20261203.md`](tech_reclass_lwlt_overblock_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`tech_score_table_20261117.md`](tech_score_table_20261117.md) | active | 모델·예측 | 2026-11-17 | - | - |
| [`test_date_bomb_audit_20261115.md`](test_date_bomb_audit_20261115.md) | active | 품질·CI | 2026-11-15 | - | - |
| [`thng_match_rate_20260824.md`](thng_match_rate_20260824.md) | active | 기타 | 2026-08-24 | - | - |
| [`token_saving_cmd_ab_20261113.md`](token_saving_cmd_ab_20261113.md) | active | 기타 | 2026-11-13 | - | - |
| [`token_saving_tools_ab_20261111.md`](token_saving_tools_ab_20261111.md) | active | 기타 | 2026-11-11 | - | - |
| [`trust_lock_hardening_20260823.md`](trust_lock_hardening_20260823.md) | active | 기타 | 2026-08-23 | - | - |
| [`ui_unslop_diag_20261213.md`](ui_unslop_diag_20261213.md) | active | 프론트엔드 | 2026-12-13 | - | - |
| [`unregistered_quant_criteria_survey_20261203.md`](unregistered_quant_criteria_survey_20261203.md) | active | 기타 | 2026-12-03 | - | - |
| [`vector_metadata_prefilter_verdict_20260901.md`](vector_metadata_prefilter_verdict_20260901.md) | active | 기각·대안 | 2026-09-01 | - | - |
| [`vector_segment_optimization_20260830.md`](vector_segment_optimization_20260830.md) | active | KB·RAG | 2026-08-30 | - | - |
| [`web_feedback_detail_20261117.md`](web_feedback_detail_20261117.md) | active | 기타 | 2026-11-17 | - | - |
| [`web_feedback_home_20261117.md`](web_feedback_home_20261117.md) | active | 기타 | 2026-11-17 | - | - |
| [`weekly_retrain_preflight_20260916.md`](weekly_retrain_preflight_20260916.md) | active | 모델·예측 | 2026-09-16 | - | - |
| [`weekly_retrain_prep_20260920.md`](weekly_retrain_prep_20260920.md) | active | 모델·예측 | 2026-09-20 | - | - |
| [`win_prob_backtest_20261125.md`](win_prob_backtest_20261125.md) | active | 품질·CI | 2026-11-25 | - | - |
| [`win_records_proxy_check_20261203.md`](win_records_proxy_check_20261203.md) | active | 품질·CI | 2026-12-03 | - | - |
| [`windows_chromadb_status_20260916.md`](windows_chromadb_status_20260916.md) | active | KB·RAG | 2026-09-16 | - | - |
| [`windows_ci_soft_fail_20260901.md`](windows_ci_soft_fail_20260901.md) | active | 품질·CI | 2026-09-01 | - | - |
| [`worker_done_v2_gate_promotion_20260828.md`](worker_done_v2_gate_promotion_20260828.md) | active | 인프라·데이터 | 2026-08-28 | - | - |
| [`worker_done_v2_gate_survey_20260828.md`](worker_done_v2_gate_survey_20260828.md) | active | 인프라·데이터 | 2026-08-28 | - | - |
| [`worker_done_verification_truth_20260828.md`](worker_done_verification_truth_20260828.md) | active | 인프라·데이터 | 2026-08-28 | - | - |
| [`write_path_g3_scan_20260920.md`](write_path_g3_scan_20260920.md) | active | 기타 | 2026-09-20 | - | - |
| [`year_rollover_20261225.md`](year_rollover_20261225.md) | active | 기타 | 2026-12-25 | - | - |
<!-- ANALYSIS_INDEX_TABLE_END -->
