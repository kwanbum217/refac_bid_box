# 판정기 단독 재실행의 rule_key 254건 누락 원인 실측

> **작성일**: 2026-12-22
> **버전**: v1.0
> **대상**: 4개 업종 적격심사 공고 `--since 2026-01-01` 모집단과 DB `rule_version=r20-20261220` 적재 결과
> **측정 시각**: 2026-12-22 06:52 UTC (`population.json` 기록 시각)
> **DB 조회**: `scripts/db_readonly_query.py` 단일 SELECT, 읽기 전용

---

## 1. 조사 범위와 방법

- 모집단은 `scripts/reclass_batch.py` 의 `iter_core4_candidates(since=2026-01-01)` 로 뽑고 `scripts/judge_coverage.py` 의 `apply_user_decided_exclusions` 로 분모 6건을 제외했다. 후보 2,381건 중 6건을 빼 **2,375건**이 모집단이다.
- 같은 키 목록으로 DB `notice_method_reclassifications` 의 `rule_version='r20-20261220'` 행을 조회해 2,375건 전부를 대조했다. DB 판정 분포는 `qualification` 2,366, `undetermined` 7, `not_qualification` 2 이고, `rule_key` 보유는 2,373건, 빈 키 2건이다(빈 키 2건은 모두 `not_qualification`).
- 두 조건을 같은 텍스트 저장소에서 판정했다. (가)는 `measure_population(keys, metas=None)`(즉 `scripts/judge_coverage.py --since 2026-01-01` 의 `--meta` 없는 경로), (나)는 `iter_core4_candidates` 대상에서 `_meta_from_target` 으로 만든 `NoticeMeta` 를 공고별로 넣어 `measure_targets` 와 같은 조건으로 판정했다. 두 조건 모두 텍스트 보유 2,375/2,375건이다.
- 12-22 오전 보고값(판정기 단독 2,120/2,374, DB 적재 2,372건)과 비교하면 모집단이 2,374에서 2,375로 1건 늘었고, 판정기 단독·DB `rule_key` 보유도 각각 1건 늘었다. 따라서 두 조건 차이 **254건**(2,375 - 2,121)은 오전과 같다.
- 원자료는 `.orca/evidence/coverage_gap_20261222/` 의 `population.json`, `db_r20_servc_2026.json`, `judge_both.json`, `ablation.json`, `no_meta_missing.json`, `with_meta_mismatch.json` 이다. 코드는 수정하지 않았다.

---

## 2. 두 조건 판정 대조표

| 항목 | DB 적재(r20, 2026-01-01 이후) | (가) 메타 없음 | (나) DB 메타 |
| --- | ---: | ---: | ---: |
| 모집단 | 2,375 | 2,375 | 2,375 |
| `rule_key` 있음 | 2,373 | 2,121 | 2,373 |
| `rule_key` 없음 | 2 | 254 | 2 |
| DB에 키가 있는데 누락 | - | 252 | 0 |
| DB와 같은 키 | - | 2,033 | 2,373 |
| DB와 다른 키 | - | 88 | 0 |
| DB와 판정(`verdict`) 일치 | - | 2,375 | 2,375 |

- (가)는 254건에서 키가 없고, 추가로 키가 나온 2,121건 중 88건은 DB와 다른 키다. 다만 `verdict` 는 2,375건 전부 DB와 같다.
- (나)는 `rule_key` 보유 2,373건이 DB와 모두 같은 키이고, 나머지 2건은 DB에도 키가 없는 `not_qualification` 2건이다. (나)에서 DB와 다른 키는 0건, 판정 불일치도 0건이다.
- 대조한 세 집합의 키는 모두 같은 2,375건이며, (나) 판정에 쓴 메타는 모집단 2,375건 전부에서 공고일·추정가격·등록기준·등록낙찰방법명 4개 필드가 채워져 있었다.

---

## 3. 254건 누락 원인 분류

`no_meta_missing.json` 254건에 대해 (나)에서 키가 나오는지와, 메타 필드를 하나씩 넣는 절제 시험(`ablation.json`)을 함께 분류했다.

| 원인 분류 | 건수 | 내용 |
| --- | ---: | --- |
| 공고일(`notice_date`) 단독 복원 | 250 | 공고일만 넣어도 DB와 같은 키가 나온다. 공고일이 없으면 기관 규칙 선택이 시작되지 않는다(`src/app/services/evaluation_rules_institution.py:5651` 의 `if notice_date is None: return None`). |
| 공고일 + 추정가격 필요 | 1 | `R26BK01889880_000`: 단독은 모두 실패하고 `notice_date + estimated_price` 조합에서 `SERVC_LOCAL_DAEJEON_20260101_SIMPLE_LABOR` 가 나온다. |
| 4개 메타 전부 필요 | 1 | `R26BK01846502_001`: 단일·2개·3개 조합 모두 실패하고 4개 전부를 넣어야 `SERVC_QUAL_POST_20260526_ATTACH_01` 이 나온다. |
| 메타를 넣어도 키 없음(DB도 없음) | 2 | 아래 표의 2건. DB도 `not_qualification` 에 빈 `rule_key` 로 같은 결과다. 원래 누락 대상이 아니다. |
| 합계 | 254 | DB 키 보유 누락 252건은 (나)에서 모두 복원된다. |

- (가) 254건의 판정 전이는 `qualification_decision` 234건, `target_declaration` 15건, `pass_threshold`·`contract_method`·`lower_limit_screening` 각 1건, `not_qualification` 2건이다. 누락 254건 모두 메타 4필드가 DB에 존재했고 텍스트도 보유하고 있었다.
- (나)에서도 남는 2건의 공고별 분류는 다음과 같다.

| 공고번호_차수 | 공고일 | (나) 판정·사유 | DB 판정·rule_key | 원인 |
| --- | --- | --- | --- | --- |
| `R26BK01344220_001` | 2026-02-23 | `not_qualification`, `boilerplate` | `not_qualification`, 빈 키 | 적격심사 대상이 아니라고 판정해 규칙 키를 줄 단계가 아니다. DB도 같은 빈 키다. |
| `R26BK01859078_001` | 2026-12-03 | `not_qualification`, `negotiation` | `not_qualification`, 빈 키 | 협상에 의한 계약으로 판정해 규칙 키가 없다. DB도 같은 빈 키다. |

- (가)에서 키가 있으나 DB와 다른 88건은 13개 키 쌍 유형이다. 상위 유형은 `SERVC_QUAL_POST_20260526_ATTACH_01` <- DB `SERVC_QUAL_PRE_20250901_ATTACH_01` 27건, `SERVC_LOCAL_DAEGU_20260511_ATTACH_01` <- DB `SERVC_LOCAL_DAEGU_20220930_ATTACH_01` 23건, `SERVC_LOCAL_CHUNGNAM_20260713_ATTACH_01` <- DB `SERVC_LOCAL_CHUNGNAM_20200201_ATTACH_01` 16건, 나머지 10개 유형 22건이다. 이 88건도 공고일만 넣으면 전부 DB 키와 일치한다. 공고일이 빠지면 판본 적용 조건을 구분하지 못해 다른 판본·별표 키가 선택되는 것으로 실측된다.

---

## 4. 승격 때 키 소실 위험 판정과 수정안

- **현재 DB 적재 경로의 위험은 낮다.** `scripts/reclass_batch.py` 의 `process_notice` 는 판정 호출에 공고일·추정가격·등록기준·등록낙찰방법명 4개를 모두 넘기고, 이 경로로 적재된 r20 결과가 (나) 재판정과 키 2,373/2,373, 판정 2,375/2,375로 일치한다. 또한 `scripts/judge_dump.py` 는 `--meta` 가 없으면 `load_db_meta` 로 DB 메타를 채우고, `scripts/judge_promote.py` 의 스냅샷 게이트는 `scripts/report_rule_coverage.py` 의 `raw_data` 기반 규칙 해석을 쓴다.
- **그래도 위험은 낮지 않게 남아 있다.** `scripts/judge_coverage.py` 의 `main()` 은 `--meta` 없이 `measure_population(keys, metas=None)` 을 부르므로, 다음 판정 버전 승격 점검에서 이 명령을 그대로 쓰면 정상 모집단 2,373키 중 252키(10.6%)가 누락되고 88키가 다른 키로 보여 키 소실처럼 오판할 수 있다. 판정 함수를 직접 부르는 새 배치 경로가 메타를 생략하거나 DB `raw_data` 메타가 비어도 같은 소실이 재발한다.
- **수정안 1**: `scripts/judge_coverage.py:main()` 이 `--meta` 를 받지 않으면 `scripts/judge_dump.py` 의 `load_db_meta(keys)` 와 같은 방식으로 DB 메타를 자동 채우거나, `measure_targets` 와 `_meta_from_target` 을 쓰도록 바꾼다. 메타 없이 측정하는 경로가 꼭 필요하면 결과에 `meta_missing` 경고를 남겨 해석 오류를 막는다.
- **수정안 2**: 승격 전 게이트에 "DB 메타 자동 적용 재판정 커버리지가 DB `rule_key` 보유 건수와 같아야 한다"는 회귀 시험을 둔다. 현재 기준값은 모집단 2,375, DB `rule_key` 보유 2,373, (나) 일치 2,373, DB에도 키가 없는 `not_qualification` 2건이다. `not_qualification` 빈 키 2건은 누락으로 세지 않는다.
- **수정안 3**: `judge_notice_texts`/`judge_pairs` 에서 기관 규칙 인용 문맥이 있는데 `notice_date` 가 `None` 인 경우 `rule_key` 대신 `missing_meta` 사유를 남기는 경고를 검토한다. 다만 이번 작업 범위에서는 코드를 고치지 않고 제안만 남긴다.
