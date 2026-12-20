# 판정 엔진 단일 검증 명령 (judge_verify)

> **작성일**: 2026-12-16
> **관련 도구**: `scripts/judge_verify.py`, `scripts/judge_dump.py`, `scripts/judge_coverage.py`

판정 엔진(`judge_notice_texts`) 변경을 명령 하나로 검증합니다. 기존에 워커마다
손으로 복사해 조립하던 전체 판정 덤프와 4개 업종 키 커버리지 측정을
`scripts/` 정식 도구로 옮기고, 고정 골든 공고 세트의 판정 정확도까지 같은 실행에서
냅니다.

---

## 1. 사용법

```sh
uv run python scripts/judge_verify.py --baseline .orca/evidence/base_main.tsv
uv run python scripts/judge_verify.py .orca/evidence/base_main.tsv \
    --targets .orca/evidence/fetch_targets.txt
uv run python scripts/judge_verify.py --baseline base.tsv --dump-out current.tsv \
    --json-out verify.json
```

기준 덤프 경로는 위치 인자와 `--baseline` 어느 쪽으로도 받습니다. 둘 중 하나는
필수입니다.

| 인자 | 기본값 | 설명 |
| --- | --- | --- |
| `baseline` / `--baseline` | 없음(필수) | 비교 기준이 되는 판정 덤프 TSV |
| `--text-store` | `TEXT_STORE_ROOT` 또는 주 저장소 `data/text_store` | 공고 첨부 텍스트 저장소 |
| `--meta` | DB 읽기 전용 조회 | 판정에 넘길 공고 메타 JSON |
| `--golden` | `docs/analysis/core4_cite_20261213.tsv` | 원문 인용 근거로 확정된 고정 골든 정답표 |
| `--gold-results` | `data/judge_autopilot/gold_results.json`(있으면) | 합의 골드 결과 |
| `--gold-store` | `data/judge_gold`(있으면) | 사람 검수·자동 합의 골드 JSONL 저장소 |
| `--population` | DB 조회 | 4개 업종 모집단 키 목록 파일(시험·재현용) |
| `--since` | `2026-01-01` | 모집단 공고일 하한 |
| `--until` | 없음 | 모집단 공고일 상한(포함) |
| `--targets` | 없음 | 변화가 허용된 대상 키 목록 파일 |
| `--dump-out` | 없음 | 현재 판정 덤프를 저장할 경로 |
| `--json-out` | 없음 | 검증 결과 JSON 을 저장할 경로 |

---

## 2. 출력 항목

### 2.1 골든 정확도

- `--golden` 정답표의 `판정 == 확정` 행을 기대 판정(`qualification`)과 기대
  `rule_key` 로 사용합니다. TSV 의 `공고일`·`추정가격` 은 해당 공고 메타가 없을 때만
  보충합니다.
- `--gold-results` 의 `cases`(`key`, `expected`)는 판정 코드 정확도로 합칩니다.
- `--gold-store` 의 `auto_method_reclass.jsonl`(무효화 제외)과
  `human_method_reclass.jsonl`(우선)도 판정 코드 정확도로 합칩니다.
- 기대 `rule_key` 가 있는 사례는 판정 코드와 `rule_key` 가 모두 맞아야 정답입니다.
- 정확도, 기준 덤프에서 맞았던 사례의 현재 오답(`regressed`), 누락 건수를 냅니다.

### 2.2 4개 업종 키 커버리지

- 모집단은 `scripts/reclass_batch.py:iter_core4_candidates` 정의(최신 차수, 취소
  제외, `낙030001` 또는 낙찰방법명 `적격심사`, 4개 업종 코드·제목 라벨)를 그대로
  씁니다. `--population` 파일을 주면 DB 대신 그 키 목록을 씁니다.
- 2026-12-15 사용자 결정으로 정한 분모 제외 공고번호 6건(태재대
  `R26BK01680099`·`R26BK01726855`, 한양사이버대 `R26BK01783484`·`R26BK01809122`,
  거제경찰서 `R26BK01277917`, 울산동구보건소 `R26BK01882137`)은
  `scripts/judge_coverage.py:CORE4_USER_DECIDED_EXCLUSIONS` 로 분모에서 뺍니다.
  분모 제외는 커버리지 모집단에만 적용하고 판정 자체는 그대로 둡니다.
- 최신 차수 판정 덤프에서 `rule_key` 가 채워진 키 수를 셉니다.
- 전체 모집단 대비 비율과 원문 보유 건 대비 비율을 함께 냅니다.
- 기준 덤프에서 키가 있었는데 현재 잃은 키(`lost_keys`)를 냅니다.

### 2.3 기준 덤프 비교

기준 덤프와 현재 전체 텍스트 저장소 판정을 키 단위로 비교합니다.

- 공유 키, 기준에만 있는 키, 현재에만 있는 키 수
- 판정 또는 `rule_key` 가 달라진 변화 목록과 전이표(전체 및 변화만)
- `--targets` 에 없는 변화 수(`대상 목록 밖 변화`)와 대상 키

---

## 3. 회귀 판정과 종료 코드

다음 중 하나라도 있으면 회귀입니다.

1. 기준이 맞히고 후보가 틀린 골든 사례가 1건이라도 있다(개선 사례와 상쇄하지
   않으며, 회귀 공고 키 목록을 출력한다).
2. 4개 업종 키 커버리지가 기준 덤프보다 줄었다(기준에 있던 키를 잃었다).
3. 공유 키의 판정 변화 가운데 대상 목록 밖 변화가 있다.

기준 덤프에만 있는 키(`baseline_only`)와 현재에만 있는 키(`current_only`)는
공고 수집 집합의 변동(collection_drift)으로 별도 표기만 하며 회귀 판정에서
제외합니다.

| 종료 코드 | 의미 |
| --- | --- |
| `0` | 회귀 없음 |
| `1` | 회귀 있음 |
| `2` | 기준 덤프·골든 정답표·텍스트 저장소·모집단 등 입력 문제 |

---

## 4. 덤프와 커버리지 개별 도구

`scripts/judge_verify.py` 는 아래 두 정식 도구를 함께 씁니다.

```sh
# 텍스트 저장소 전체 판정 덤프 (기존 reclass_dump.py 대체)
uv run python scripts/judge_dump.py --out .orca/evidence/dump.tsv

# 4개 업종 키 커버리지 (기존 coverage.py 대체)
uv run python scripts/judge_coverage.py --since 2026-01-01 --out coverage.json
```

`scripts/judge_coverage.py` 는 정본 모집단 정의를 부르고, 사용자 결정 분모 제외
목록(`CORE4_USER_DECIDED_EXCLUSIONS`)을 공고번호 단위로 적용합니다.

덤프 TSV 열: `key`, `verdict`, `rule_key`, `rule_id`. 키는 `공고번호_차수` 꼴이며,
읽을 때 `공고번호:차수` 표기도 같은 키로 정규화합니다.
