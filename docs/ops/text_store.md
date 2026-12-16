# 공고 첨부 추출 텍스트 공유 저장소

> **작성일**: 2026-12-15
> **버전**: v1.0.0
> **코드**: `scripts/text_store.py`, `scripts/migrate_text_caches.py`
> **시험**: `tests/test_text_store_20261215.py`

---

## 1. 왜 하나로 합쳤나

공고 첨부 추출 텍스트가 실행기마다 다른 디렉터리에 쌓여 있었다.

| 디렉터리 | 만든 쪽 | 규모(2026-12-15) |
| --- | --- | --- |
| `.cache/reclass_batch/texts` | `scripts/reclass_batch.py` | 공고 18,656 / 해시 41,160 |
| `.cache/k2/texts` | k2 수집 실행기 | 공고 10,413 / 해시 30,217 |
| `.cache/manual_eval/texts` | 수동 평가 표본 | 공고 8,636 / 해시 25,063 |

세 곳의 내용이 조금씩 달라서, 어느 경로로 판정하느냐에 따라 같은 공고를 다른
텍스트로 판정했다. 판정 엔진은 reclass_batch 캐시를 먼저 보고 없으면 k2 캐시를
보는 체인(`scripts/judge_shadow_load.py` 의 `_ChainedTextCache`)을 썼고, 세 번째
캐시는 운영 판정이 읽지 않았다. 저장소를 하나로 합쳐 읽는 텍스트를 한 벌로
만든다.

---

## 2. 저장소 구조

```
data/text_store/                      # 주 저장소 루트 아래 한 벌만 둔다(gitignore)
├── notices/<공고번호>_<차수>.json.gz
├── hashes/<해시 앞 2자>/sha256_<해시>.json.gz
└── _migration/                       # 이전 도구가 남기는 진단 목록(있을 때만)
```

- 공고 파일과 해시 파일을 나눠 한 디렉터리에 수만 개 파일이 몰리지 않게 한다.
- 해시 파일은 앞 2자(256갈래)로 샤딩한다.
- 파일 내용은 옛 캐시와 같은 `units` 이고, 출처 키를 더한다.

### 2.1 파일 형식

공고 파일:

```json
{
  "units": [["공고문.pdf#쪽 1", "적격심사 기준에 따른다."], ["과업지시서.hwp#문단 2", "80점"]],
  "source": "reclass_batch",
  "extractor_version": "attachments-extract-sha256-8bfa4dae8a5b5b49"
}
```

해시 파일:

```json
{
  "units": [["paragraph", 0, "본문", null, null]],
  "source": "k2"
}
```

| 키 | 뜻 |
| --- | --- |
| `units` | 옛 캐시와 같은 본문. 이전할 때 한 글자도 바꾸지 않는다 |
| `source` | 이전해 온 원천 이름(`reclass_batch`, `k2`, `manual_eval`) 또는 `extract`(새로 추출) |
| `extractor_version` | 새로 추출한 파일에만 남기는 추출기 코드 지문(`src/app/services/attachments/extract.py` 의 sha256 앞 16자) |

읽는 쪽은 `units` 외 키를 무시하므로 `scripts/judge_llm_review.py` 처럼 옛 형식만
아는 소비자도 같은 파일을 그대로 읽는다.

### 2.2 읽기 규칙

`TextStore.load_notice` 는 새 배치를 먼저 보고, 그 파일이 없을 때만 같은 루트의
옛 평면 배치(`<루트>/<공고번호>_<차수>.json.gz`)를 본다. 새 배치 파일이 깨져
있으면 옛 파일로 넘어가지 않고 `None` 을 돌려준다. 조용히 다른 판의 텍스트로
판정하는 것을 막는다.

---

## 3. 경로 해석

| 순서 | 조건 | 결과 |
| --- | --- | --- |
| 1 | `TEXT_STORE_ROOT` 환경변수 | 그 값(상대 경로면 주 저장소 루트 기준) |
| 2 | 인자로 준 절대 경로 | 그 경로 |
| 3 | 인자로 준 상대 경로 | 주 저장소 루트 + 그 경로 |
| 4 | 아무것도 없음 | 주 저장소 루트 + `data/text_store` |

주 저장소 루트는 `git rev-parse --git-common-dir` 의 상위 디렉터리다. 메인
저장소와 격리 워크트리 모두에서 같은 값을 돌려주므로, 워크트리에서 실행해도
워크트리 아래가 아니라 주 저장소의 저장소 한 벌을 쓴다. git 을 쓸 수 없으면
시작 디렉터리를 쓴다.

```mermaid
flowchart LR
    A[실행 위치: 워크트리] --> B[git rev-parse --git-common-dir]
    B --> C[주 저장소 루트]
    C --> D[data/text_store]
    E[TEXT_STORE_ROOT] --> D
    F[--text-cache 절대 경로] --> D
```

---

## 4. 운영 판정 경로 전환

| 파일 | 바뀐 것 |
| --- | --- |
| `scripts/reclass_batch.py` | `DEFAULT_TEXT_CACHE = "data/text_store"`. 새로 추출한 파일은 `source="extract"` 와 `extractor_version` 을 남긴다 |
| `scripts/judge_shadow_load.py` | `DEFAULT_TEXT_CACHE = "data/text_store"`. `_ChainedTextCache` 는 `TextStore` 를 상속하고 기본 보조 경로가 비어 있다 |
| `scripts/judge_autopilot.py` | `GATE_TEXT_CACHE = "data/text_store"`. 골드 게이트도 저장소 경로로 파일을 찾는다 |
| `config/judge_autopilot.json` | `shadow.text_cache_fallbacks` 를 `[]` 로 비웠다 |

`--text-cache` 로 다른 경로를 주는 사용법은 그대로다. 그 경로가 옛 평면 배치여도
읽기는 동작하고, 쓰기는 그 경로 아래 `notices/`, `hashes/` 로만 간다. 옛 파일을
덮어쓰지 않는다.

`scripts/judge_llm_review.py` 와 `scripts/copilot_payment_deduction_survey.py` 도
2026-12-15 에 공유 저장소 기본값으로 전환했다(병합 67d4099b). 자동 판정 고리 수집
단계가 옛 `reclass_batch` 캐시를 읽던 경로가 이로써 끊겼다. `scripts/measure_manual_eval_pin.py`
와 `scripts/load_method_reclass.py` 는 `texts/` 가 아니라 `.cache/*/out.jsonl`,
`results*.jsonl` 을 읽으므로 대상이 아니다. 옛 캐시 세 곳(`.cache/reclass_batch/texts`,
`.cache/k2/texts`, `.cache/manual_eval/texts`)은 사용자 승인(2026-12-15)에 따라 지웠다.

---

## 5. 이전 절차

이전 도구는 원천을 읽기만 하고, 대상의 기존 파일을 덮어쓰지 않는다.

```bash
# 1. 셀 것만 세어 보기
uv run python scripts/migrate_text_caches.py \
    --dest /path/to/refac_bid_box/data/text_store --dry-run

# 2. 실제 이전(원천 우선순위 순서로 준다)
uv run python scripts/migrate_text_caches.py \
    --dest /path/to/refac_bid_box/data/text_store \
    --source /path/to/refac_bid_box/.cache/reclass_batch/texts \
    --source /path/to/refac_bid_box/.cache/k2/texts \
    --source /path/to/refac_bid_box/.cache/manual_eval/texts
```

| 인자 | 뜻 |
| --- | --- |
| `--dest` | 대상 저장소 루트(필수) |
| `--source` | 원천 캐시 경로. 여러 번 주면 앞이 우선. 기본값은 위 세 캐시 |
| `--dry-run` | 저장소에 쓰지 않고 셀 것만 센다. 진단 목록은 남긴다 |
| `--limit` | 원천 하나에서 읽을 파일 수 상한. 0 은 전체 |
| `--report-dir` | 진단 목록 디렉터리. 기본값 `<dest>/_migration` |

출력은 JSON 요약이다. 원천별 공고·해시 수, 고유 수, 이전 수, 이미 있던 수,
원천 간 내용이 다른 수와 그 목록 파일 경로, 깨진 파일 수와 목록 경로, 소요 시간을
담는다.

### 5.1 우선순위 근거

우선순위는 운영 판정이 실제로 읽는 순서와 같다.

1. `scripts/judge_shadow_load.py` 의 주 캐시가 `reclass_batch` 였다.
2. 주 캐시에 없을 때 읽는 보조 캐시 설정(`config/judge_autopilot.json` 의
   `text_cache_fallbacks`)이 `k2` 였다.
3. `manual_eval` 은 운영 판정이 읽지 않았다.

그래서 같은 공고·해시가 여러 원천에 있으면 `reclass_batch` > `k2` >
`manual_eval` 순으로 고른다. 이 순서로 고르면 운영 판정이 읽던 텍스트가 그대로
보존된다. 내용이 다른 사본은 버리지 않고 불일치 목록에 남긴다.

---

## 6. 실데이터 검증

이전 결과가 운영 판정이 읽던 텍스트와 같은지는 전수 비교로 확인한다. 비교
스크립트는 `.orca/evidence/text_store_trial_verify.py` 이고, 결과 요약은
`.orca/evidence/text_store_trial_summary.json` 에 남는다.

```bash
uv run python .orca/evidence/text_store_trial_verify.py \
    --dest /path/to/worktree/.orca/evidence/text_store_trial
```

비교 항목:

| 항목 | 비교 대상 |
| --- | --- |
| `chain_notices` | reclass_batch 또는 k2 에 있는 모든 공고: 옛 체인(reclass_batch -> k2) 결과 대 새 저장소 `load_notice` |
| `manual_only_notices` | manual_eval 에만 있는 공고: manual_eval 결과 대 새 저장소 |
| `hashes` | 세 원천의 모든 고유 해시: 우선순위 원천 결과 대 새 저장소 |
| `timing` | 공고 2,000건 표본 읽기 시간(옛 체인 대 새 저장소) |

2026-12-15 실데이터 결과는 아래 6.1 절과 같다.

### 6.1 2026-12-15 실데이터 이전 결과

주 저장소(``refac_bid_box``)의 세 캐시를 이 워크트리의
``.orca/evidence/text_store_trial/`` 로 이전했다.

| 항목 | 값 |
| --- | --- |
| 원천 공고 파일 | 18,477 / 10,413 / 8,636 |
| 원천 해시 파일 | 41,160 / 30,217 / 25,063 |
| 고유 공고 | 24,168 |
| 고유 해시 | 58,591 |
| 이전 파일 | 82,759(공고 24,168 + 해시 58,591) |
| 이미 있어 건너뜀 | 0 |
| 원천 간 내용이 다른 공고 | 866 |
| 원천 간 내용이 다른 해시 | 761 |
| 읽을 수 없거나 형식이 깨진 파일 | 0 |
| 소요 | 332초 |

전수 비교(`.orca/evidence/text_store_trial_summary.json`):

| 항목 | 건수 | 불일치 |
| --- | --- | --- |
| 옛 체인(reclass_batch -> k2) 공고 | 24,168 | 0 |
| manual_eval 에만 있는 공고 | 0 | 0 |
| 고유 해시 | 58,591 | 0 |

manual_eval 공고 8,636건은 모두 reclass_batch 또는 k2 에도 있어 "manual_eval 에만
있는 공고"가 0건이다. 그래서 운영 판정이 읽는 공고는 옛 체인과, 해시는 세 원천
전부와 비교해 불일치 0건을 확인했다.

읽기 시간(공고 2,000건 표본, 파일 캐시가 더운 상태):

| 읽는 쪽 | 합계 | 공고당 |
| --- | --- | --- |
| 옛 체인(TextCache 두 곳) | 1.191초 | 0.596ms |
| 공유 저장소(TextStore) | 1.169초 | 0.585ms |

원천 간 내용이 다른 공고가 866건, 해시가 761건 있었다. 우선순위대로 고르지 않으면
같은 공고를 다른 텍스트로 판정하게 되는 규모이며, 이번 이전은 866건 모두
`reclass_batch`(운영 주 캐시) 사본을 골랐다.

---

## 7. 옛 캐시 정리 조건

옛 캐시 세 곳은 **사용자 승인 뒤에만** 지운다. 지우기 전에 확인할 것.

1. 전수 비교 불일치 0건(`.orca/evidence/text_store_trial_summary.json`).
2. 새 저장소로 판정을 한 번 이상 실제로 돌려 결과가 같은지 확인.
3. `scripts/judge_llm_review.py`, `scripts/copilot_payment_deduction_survey.py`,
   `scripts/measure_manual_eval_pin.py`, `scripts/load_method_reclass.py` 는 아직
   옛 캐시 기본 경로를 본다. 이들을 새 저장소로 옮기기 전에 지우면 수집·표본
   단계가 캐시를 잃는다.
4. 옛 캐시를 지운 뒤 되돌릴 방법은 백업뿐이다. 백업 없이 지우지 않는다.

정리 순서는 `k2` -> `manual_eval` -> `reclass_batch` 처럼 쓰임이 적은 쪽부터
하나씩, 각 단계마다 판정을 한 번 돌려 확인한다.

---

## 8. 시험과 근거

| 시험 | 확인하는 것 |
| --- | --- |
| `test_text_store_root_env_wins` | `TEXT_STORE_ROOT` 가 기본값보다 우선 |
| `test_worktree_uses_main_repo_root` | 워크트리에서도 주 저장소 루트 아래 저장소를 쓴다 |
| `test_store_uses_sharded_layout_and_records_source` | 샤딩 배치, `source`·`extractor_version`, `units` 보존 |
| `test_store_reads_legacy_layout_but_not_past_broken_shard` | 옛 평면 배치 읽기, 깨진 새 배치에서 옛 파일로 넘어가지 않음 |
| `test_migration_follows_operating_priority` | 우선순위 이전과 불일치 보고 |
| `test_migration_keeps_existing_destination_and_sources` | 덮어쓰지 않음, 원천 불변 |
| `test_migration_reports_broken_files_and_dry_run_writes_nothing` | 깨진 파일 보고, 드라이런 무쓰기 |
| `test_operational_paths_default_to_shared_store` | 운영 기본 경로 전환과 `--text-cache` 재정의 |

실행:

```bash
uv run pytest tests/test_text_store_20261215.py -q
```

---

## 9. 운영 주의

- 저장소는 주 저장소 루트에 한 벌만 둔다. 워크트리마다 복사하지 않는다.
- 저장소 크기는 옛 캐시 세 곳을 합친 것과 비슷하다. 디스크 여유를 먼저 본다.
- `--text-cache` 로 옛 평면 디렉터리를 주면 읽기는 되지만, 새로 추출한 파일은 그
  디렉터리 아래 `notices/`, `hashes/` 로 간다. 판정 결과에는 영향이 없다.
- 저장소 파일은 git 에 넣지 않는다(`.gitignore` 의 `data/text_store/`).

---

## 10. 일일 판정 고리와 저장소 (2026-12-16)

4개 업종 일일 판정 고리(`src/tasks/judge_daily_task.py`)가 이 저장소의 두 번째
쓰기 경로가 되었습니다. 운영 절차는 [`judge_daily_loop.md`](judge_daily_loop.md) 를 봅니다.

| 항목 | 내용 |
| --- | --- |
| 쓰기 주체 | `scripts/reclass_batch.py`(수동 배치) + 일일 판정 고리(자동, KST 03:30·21:40) |
| 하루 쓰기량 | 창(3일) 안 새 공고 × 첨부 수. 모집단 650건/30일 실측 기준 하루 수십 건 |
| 읽기 우선 | 같은 공고·차수 파일이 있으면 다시 내려받지 않는다(재판정 캐시) |
| 백업 | `--refetch` 로 다시 받을 때만 기존 파일을 `.bak` 로 남긴다. 일일 고리는 `refetch=False` |
| 보존 기간 | 자동 삭제 없음. `quote` 의 원본 근거이므로 지우지 않는다 |
| 파기 조건 | 옛 평면 배치·`.bak` 은 7장 조건을 만족할 때만 지운다 |

- 첨부 URL 이 없는 공고는 저장소에 아무것도 쓰지 않고 `undetermined`
  (`no_attachment_url`)로만 기록한다. 빈 공고 파일을 쓰면 나중에 같은 공고·차수에
  첨부가 붙어도 캐시가 재추출을 막는다.
- 추출에 실패한 첨부는 해시 파일을 쓰지 않으므로 다음 실행이 다시 시도한다.
- 디스크 여유는 수동 배치와 같은 기준(`--max-disk-gb`)으로 본다. 자동 고리는
  디스크 상한을 두지 않으므로, 디스크가 빠듯하면 `JUDGE_DAILY_ENABLED=0` 으로
  멈추고 수동 배치로 돌린다.
