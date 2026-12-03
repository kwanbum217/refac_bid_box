# AI 입찰 코파일럿 시험·완료 기준 감사표

> 작성일: 2026-12-03
> 설계 정본: `docs/design/ai_bid_copilot_stages_design_20261130.md`
> 대조 대상: `tests/test_copilot_*.py` 20개(2026-12-01, 2026-12-03)
> 보강 시험: `tests/test_copilot_completion_criteria_20261203.py`
> 기계 판독본: `.orca/reports/t2_copilot_test_audit_20261203.json`

---

## 1. 요약

| 판정 | 건수 | 의미 |
| --- | --- | --- |
| 충분 | 24 | 인용 시험이 항목의 핵심 동작을 직접 단언한다 |
| 약함 | 4 | 일부 경로만 시험한다. 이번에 보강했다 |
| 없음 | 7 | 자동화 불가(수동 검수·부하 측정·미착수 단계)이거나 시험이 없어 보강했다 |
| 결함 | 3 | 운영 코드가 설계와 다르게 동작한다. 고치지 않고 `xfail(strict=True)`로 남겼다 |

- 결함 3건은 모두 이번 작업의 쓰기 범위 밖(운영 코드·템플릿)이므로 수정하지 않았다.
- 자동화가 불가능한 6건(정확도 50건 대조, 카드·칩 P95, 첨부 실패율, 7.5 정답 세트, 결제 PG, 검증 프로세스)은 사유를 적었다.
- 5.1 숨김 설정은 코파일럿 20개 목록 밖의 `tests/test_chatbot_ui_toggle_20261201.py`가 이미 직접 시험한다.

---

## 2. 5.9 시험 표

| 설계서 절·항목 | 기존 시험 파일::함수 | 판정 | 근거 |
| --- | --- | --- | --- |
| 5.9 자격 판정 - 제한 없음 | `tests/test_copilot_qualification_20261201.py::test_no_restriction_returns_go_scope` | 충분 | 면허·지역 행 0건에서 `GO_SCOPE`와 "제한 없음" 문구를 단언한다 |
| 5.9 자격 판정 - 단일 그룹 일치·불일치 | `tests/test_copilot_qualification_20261201.py::test_single_group_match_and_mismatch` | 충분 | 같은 그룹 코드 일치와 불일치를 각각 `OK`/`FAIL`로 나눈다 |
| 5.9 자격 판정 - 다중 그룹(5.2.4 의미) | `tests/test_copilot_qualification_20261201.py::test_multi_group_is_or`, `::test_group_requires_every_row` | 충분 | 그룹 간 OR, 그룹 내 모든 행 필요를 함께 고정한다. 5.2.4의 실데이터 확인 자체는 수동 절차다 |
| 5.9 자격 판정 - 지역 일치·불일치·제한 없음 | `tests/test_copilot_qualification_20261201.py::test_region_match_mismatch_and_subregion`, `::test_region_none_only_means_no_restriction` | 충분 | 일치·불일치·행 0건을 각각 단언한다 |
| 5.9 자격 판정 - 사용자 정보 없음 | `tests/test_copilot_qualification_20261201.py::test_missing_user_preferences_are_unknown_when_restricted` | 충분 | 관심 업종·지역 미등록 시 `unknown`과 등록 안내를 고정한다 |
| 5.9 자격 판정 - 코드 추출 실패 → unknown | `tests/test_copilot_qualification_20261201.py::test_row_without_license_code_is_unknown` | 충분 | 제한 행은 있으나 코드를 못 뽑을 때 `unknown`으로 둔다 |
| 5.9 성향 카드 - 표본 30건 미만 대체 기준 순서 | 기존: `tests/test_copilot_market_20261201.py::test_falls_back_to_region_when_institution_row_missing` (행 부재만), `tests/test_win_interval_stats_20261125.py::test_rebuild_separates_lwlt_and_skips_small_scopes` (재집계 하한) | 약함 → 보강 | 행 부재 대체만 있고 표본 30건 미만 → 시·도 확대를 시장 카드까지 이어서 보는 시험이 없었다. `test_market_falls_back_to_region_below_thirty_institution_samples`를 추가했다 |
| 5.9 성향 카드 - 10건 미만 막대 숨김 | `tests/test_copilot_market_20261201.py::test_bars_hidden_below_ten_samples` | 충분 | 9건은 `bars=None`, 10건은 막대 10개와 합 1.0을 단언한다 |
| 5.9 성향 카드 - 경쟁 5건 미만 숨김 | `tests/test_copilot_market_20261201.py::test_competition_hidden_below_five_rows` | 충분 | 4건 숨김, 5건 노출을 경계값으로 고정한다 |
| 5.9 요약 - 템플릿 출력 고정(스냅숏) | `tests/test_copilot_summary_cards_20261201.py::test_summary_lines_follow_design_templates`, `::test_summary_lines_without_restrictions`, `::test_market_line_window_and_empty_value` | 충분 | 3줄 전문과 창 표기를 문자열 그대로 비교한다 |
| 5.9 요약 - 확률 문구 금지(정규식) | `tests/test_copilot_summary_cards_20261201.py::test_summary_never_says_probability`, `tests/test_copilot_market_20261201.py::test_output_text_has_no_probability_wording`, `tests/test_copilot_risk_scan_20261201.py::test_output_has_no_legal_assertion_or_probability_wording` | 충분 | 모듈 출력 전체에 `확률` 정규식을 건다. 화면 전체는 5.10에서 결함으로 잡았다 |
| 5.9 칩 - 30건 일괄 질의 3회 이하 | `tests/test_copilot_api_20261201.py::test_chips_bulk_keeps_query_count_constant` (상한 9회), `tests/test_copilot_market_20261201.py::test_bulk_query_count_is_constant` (4회), `tests/test_copilot_qualification_20261201.py::test_bulk_loader_uses_two_queries_for_fifty_notices` (2회) | 결함 | 조각별 상한만 있고 전체 경로 상한이 9회다. 30건 실측 9회로 설계 5.5의 3회를 넘는다. `test_chips_bulk_thirty_notices_within_three_queries`를 `xfail(strict=True)`로 추가했다 |
| 5.9 숨김 설정 - 5.1 | `tests/test_chatbot_ui_toggle_20261201.py::test_menu_and_shortcut_visible_when_enabled`, `::test_menu_and_shortcut_hidden_when_disabled`, `::test_chat_pages_blocked_when_disabled`, `::test_chatbot_api_blocked_when_disabled`, `::test_staff_keeps_access_when_disabled` | 충분 | on/off 메뉴 문자열, `/chatbot/`·`/chat/`·API 404, 관리자 예외를 모두 직접 단언한다(코파일럿 20개 목록 밖 기존 시험) |
| 5.9 화면 - 탭 4개 | `tests/test_copilot_ui_20261201.py::test_bid_detail_has_strategy_section_and_disclaimer` (단일 섹션만) | 결함 | 설계 5.6은 4개 탭인데 상세 화면은 AI 입찰 전략 단일 섹션이다. `test_detail_has_four_strategy_tabs`를 `xfail(strict=True)`로 추가했다 |
| 5.9 화면 - 해시 유지 | 기존 시험 없음 | 약함 → 보강 | `#strategy` 딥링크 배선만 `test_strategy_hash_deep_link_is_wired`로 고정했다. 탭 전환 상태 유지는 탭 미구현과 함께 결함이다 |
| 5.9 화면 - 비로그인 리다이렉트 | 기존 코파일럿 시험 없음 | 없음 → 보강 | `test_detail_redirects_anonymous_visitor`가 303과 `/accounts/login/` 이동을 단언한다 |

---

## 3. 5.10 완료 기준

| 설계서 절·항목 | 기존 시험 파일::함수 | 판정 | 근거 |
| --- | --- | --- | --- |
| 5.10 정확도 - 최근 공고 50건 01 판정 원문 대조, 오판 0 | 없음 | 없음(자동화 불가) | 원문 대조는 코디네이터 수동 검수다. 단위 시험은 판정 규칙만 고정한다 |
| 5.10 성능 - 카드 API P95 300ms, 칩 추가 P95 50ms | `tests/test_copilot_metrics_20261201.py`(계측만) | 없음(부하 측정) | P95는 부하 측정 규칙이 필요한 벤치마크이며 단위 시험 범위 밖이다 |
| 5.10 문구 - 전 화면 "확률" 0건 | `tests/test_copilot_ui_20261201.py::test_bid_list_rows_carry_copilot_chip_hooks`(목록), `::test_bid_detail_has_strategy_section_and_disclaimer`(전략 섹션만) | 결함 | 상세 페이지 추천가 안내에 "낙찰 확률"이 남아 있다(`src/app/templates/bids/detail.html`). `test_all_copilot_screens_have_no_probability_wording`을 `xfail(strict=True)`로 추가했다 |
| 5.10 문구 - 고지 문구 존재 | `tests/test_copilot_ui_20261201.py::test_bid_detail_has_strategy_section_and_disclaimer`, `tests/test_copilot_print_20261201.py::test_print_report_renders_cards_and_disclaimer`, `tests/test_copilot_api_20261201.py::test_cards_endpoint_returns_three_cards` | 충분 | 상세·인쇄·카드 API 세 경로에서 9.2 문구를 확인한다. 새 API 시험도 같은 문자열을 다시 고정한다 |
| 5.10 검증 - 전체 시험, 규칙 검사, CI 성공 | 프로세스 | 없음(시험 대상 아님) | 저장소 전체 시험·`validate_agent_rules.py`·CI 실행 자체가 기준이다 |

---

## 4. 6.5 완료 기준

| 설계서 절·항목 | 기존 시험 파일::함수 | 판정 | 근거 |
| --- | --- | --- | --- |
| 6.5 이벤트 - 화면 동작 5종 기록 | `tests/test_copilot_events_20261201.py::test_records_all_five_event_kinds`, `::test_rejects_unknown_event_kind`, `tests/test_copilot_ui_wiring_20261201.py::test_copilot_events_script_serves_all_five_events` | 충분 | 5종 기록과 6번째 종류 거부, 화면 스크립트 5종 전송을 함께 본다 |
| 6.5 이벤트 - 한도 초과 시 버림 | `tests/test_copilot_events_20261201.py::test_drops_events_over_per_minute_limit`, `::test_records_events_when_redis_is_unavailable` | 충분 | 121번째 버림과 Redis 장애 시 기록 지속을 단언한다 |
| 6.5 이용권 - 동시 2요청에서 차감 1건 | `tests/test_copilot_entitlements_20261201.py::test_concurrent_consumption_keeps_single_ledger_row`, `tests/test_copilot_schema_20261201.py::test_ledger_unique_constraint_rejects_duplicate_charge` | 충분 | 동시 소비와 유일 제약을 각각 고정한다 |
| 6.5 이용권 - 기간 경계 처리 | `tests/test_copilot_entitlements_20261201.py::test_current_entitlement_period_boundaries`, `::test_usage_period_start_follows_kst_calendar_month`, `tests/test_copilot_usage_wiring_20261201.py::test_monthly_usage_follows_kst_calendar_month` | 충분 | KST 월 경계와 이용권 기간 경계를 함께 단언한다 |
| 6.5 신고 - 보유 면허 등록 시 01 판정 기준 전환 | `tests/test_copilot_self_report_20261201.py::test_interest_basis_stays_without_held_license`, `::test_held_license_switches_judgment_basis` | 충분 | 보유 면허 0건은 관심 업종, 1건 이상은 `held_licenses` 기준으로 바뀐다 |
| 6.5 마이그레이션 - 새 테이블 5개 | `tests/test_copilot_schema_20261201.py::test_revisions_chain_in_stage_order`, `::test_upgrade_head_creates_all_new_tables`, `::test_model_columns_follow_design` | 충분 | 리비전 순서, 테이블 생성, 모델 컬럼 일치를 모두 고정한다 |

---

## 5. 7.7 완료 기준

| 설계서 절·항목 | 기존 시험 파일::함수 | 판정 | 근거 |
| --- | --- | --- | --- |
| 7.7 정답 세트 기준 통과(7.5) | 없음 | 없음(수동 정답 세트) | 100건 수작업 정답과 정밀도·재현율 측정은 자동화 대상이 아니다. `tests/test_copilot_gold_tools_20261201.py`는 도구 동작만 본다 |
| 7.7 첨부 수집 실패율 5% 이하 | 없음 | 없음(운영 측정) | 운영 수집 로그의 실패율 지표다 |
| 7.7 카드 02 첫 생성 P95 20초 이하(비동기, 진행 표시) | `tests/test_copilot_collect_trigger_20261201.py::test_cards_endpoint_returns_collecting_on_first_request`, `::test_cards_endpoint_queues_real_trigger_once`, `::test_strategy_script_polls_collecting_card_limited_times` | 충분(진행 표시) | 첫 요청 `collecting`, 트리거 1회, 화면 폴링을 함께 고정한다. 20초 지표 자체는 부하 측정이다 |
| 7.7 이후 응답 P95 300ms(저장 결과 재사용) | `tests/test_copilot_collect_trigger_20261201.py::test_cards_endpoint_does_not_request_when_stored` | 약함(지연 미측정) | 저장된 첨부에서는 재수집하지 않는다. 300ms 지표는 부하 측정 범위다 |

---

## 6. 8.7 완료 기준

| 설계서 절·항목 | 기존 시험 파일::함수 | 판정 | 근거 |
| --- | --- | --- | --- |
| 8.7 결제 - PG 테스트 모드 정기결제·단건·환불·웹훅 멱등 | 없음 | 없음(4단계 미착수) | `billing_*` 결제 코드가 아직 없다. PG 계약과 테이블 설계 후 시험 대상이다 |
| 8.7 제재 - 실제 제재 사례 표본 20건 판정 일치 | `tests/test_copilot_card_sanction_20261201.py::test_sanction_fail_makes_verdict_no_go`, `::test_sanction_warn_keeps_verdict`, `::test_sanction_without_collected_data_is_not_ok`, `::test_sanction_without_bizno_asks_for_registration` | 충분(규칙) | 기간 내 fail, 기간 밖 warn, 자료 없음 unknown, 사업자번호 없음 안내를 고정한다. 20건 실사례 대조는 수동이다 |
| 8.7 실적 - 사용자 표본 10명 자동 산출과 자기 신고 대조 | `tests/test_copilot_card_sanction_20261201.py::test_performance_from_win_records`, `::test_performance_without_bizno_keeps_self_report`, `::test_performance_with_bizno_without_records_waits_for_refresh`, `tests/test_copilot_self_report_20261201.py::test_recent_performance_count_marks_three_year_boundary` | 충분(규칙) | 사업자번호 기준 산출과 자기 신고 유지, 3년 경계를 고정한다. 10명 표본 대조는 수동이다 |

---

## 7. 9장 횡단 관심사

| 설계서 절·항목 | 기존 시험 파일::함수 | 판정 | 근거 |
| --- | --- | --- | --- |
| 9.1 문구 정책 - 금지어 3종 | `tests/test_copilot_summary_cards_20261201.py::test_summary_never_says_probability`, `tests/test_copilot_risk_scan_20261201.py::test_output_has_no_legal_assertion_or_probability_wording`, `tests/test_copilot_print_20261201.py::test_print_report_keeps_wording_policy` | 약함 → 보강 | "확률"은 여러 곳에서 보지만 "참가 가능합니다"·"독소조항입니다"를 API 응답 전체에서 함께 보는 시험이 없었다. `test_api_payloads_follow_wording_policy_and_disclaimer`를 추가했다 |
| 9.2 고지 문구 - 카드 하단 고정 | `tests/test_copilot_ui_20261201.py::test_bid_detail_has_strategy_section_and_disclaimer`, `tests/test_copilot_print_20261201.py::test_print_report_renders_cards_and_disclaimer`, `tests/test_copilot_api_20261201.py::test_cards_endpoint_returns_three_cards` | 충분 | 화면·인쇄·API에 같은 문구가 있다 |
| 9.3 기능 등록표 - 단일 원천 | `tests/test_copilot_entitlements_20261201.py::test_feature_table_matches_design_9_3` | 충분 | 키·단계·tier·차감 단위를 설계 표와 직접 비교한다 |
| 9.4 관측 - 지연·오류율·판정 분포 | `tests/test_copilot_metrics_20261201.py::test_record_request_counts_buckets_errors_and_ttl`, `::test_record_verdicts_counts_known_codes_only`, `::test_cards_and_chips_record_metrics_and_verdicts`, `::test_cards_response_survives_metrics_redis_failure` | 충분 | 요청 계측, 판정 분포, Redis 장애 격리를 고정한다 |

---

## 8. 추가한 시험

파일: `tests/test_copilot_completion_criteria_20261203.py`

| 시험 | 대응 항목 | 결과 |
| --- | --- | --- |
| `test_market_falls_back_to_region_below_thirty_institution_samples` | 5.9 성향 카드 표본 30건 미만 대체 | 통과 |
| `test_chips_bulk_thirty_notices_within_three_queries` | 5.9 칩 30건 3회 이하 | `xfail(strict=True)` - 결함 |
| `test_detail_has_four_strategy_tabs` | 5.9 화면 탭 4개 | `xfail(strict=True)` - 결함 |
| `test_strategy_hash_deep_link_is_wired` | 5.9 화면 해시 유지 | 통과 |
| `test_detail_redirects_anonymous_visitor` | 5.9 화면 비로그인 리다이렉트 | 통과 |
| `test_all_copilot_screens_have_no_probability_wording` | 5.10 전 화면 확률 0건 | `xfail(strict=True)` - 결함 |
| `test_api_payloads_follow_wording_policy_and_disclaimer` | 9.1 금지어, 9.2 고지 | 통과 |
| `test_audit_covered_existing_modules_are_importable` | 감사표 인용 파일 존재 | 통과 |

---

## 9. 드러난 결함

| 번호 | 설계 기준 | 실제 동작 | 근거 | 처리 |
| --- | --- | --- | --- | --- |
| D1 | 5.5·5.9 목록 30건 칩은 공고번호 IN 질의 3회 이하 | 공고 1 + 관심 조건 1 + 면허·지역 2 + 시장 4 + 독소조항 1 = 9회 | `summary.py` 모듈 설명과 `test_chips_bulk_thirty_notices_within_three_queries` 실측 | 코드 수정 금지. `xfail(strict=True)` |
| D2 | 5.6·5.9 상세 화면은 공고 정보·낙찰예상금액·AI 입찰 전략·첨부파일 4개 탭 | 단일 AI 입찰 전략 섹션만 렌더 | `detail.html`에 `role="tab"`과 4개 탭 라벨이 없다 | 코드 수정 금지. `xfail(strict=True)` |
| D3 | 5.10 전 화면 "확률" 0건 | 상세 페이지 추천가 안내에 "낙찰 확률" 문구가 남아 있다 | `src/app/templates/bids/detail.html`의 `res-member-dispersed-note` | 코드 수정 금지. `xfail(strict=True)` |

D1~D3은 설계서와 현재 구현의 차이이며, 이번 작업의 허용 쓰기 범위에 운영 코드·템플릿이 없어 고치지 않았다. 담당자가 후속 Task에서 수정하면 strict xfail이 XPASS로 바뀌어 재검토를 강제한다.

---

## 10. CI 목록

`.github/workflows/ci.yml`에는 코파일럿 시험 파일을 개별 나열하는 목록이 없다. 전량 `pytest` 단계가 새 파일을 자동 수집하므로 CI 파일을 고치지 않았다.

---

## 11. 검증

- `uv run pytest tests/test_copilot_completion_criteria_20261203.py -q` 결과는 작업 완료 보고에 기록했다.
- 기존 `tests/test_copilot_*.py` 20개는 수정하지 않았다.
