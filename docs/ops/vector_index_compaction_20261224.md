# 벡터 색인 압축 도구 (2026-12-24)

> **작성일**: 2026-12-24
> **도구**: `scripts/compact_vector_index.py`
> **시험**: `tests/test_vector_index_compact_20261224.py`
> **범위**: 벡터 색인 **복사본**에서 삭제된 자리를 제거한 새 색인을 만들고 원본과 검색 품질을 비교한다. 운영 `chroma_db` 는 읽지도 쓰지도 않는다.

---

## 1. 안전 경계

| 대상 | 규칙 |
| --- | --- |
| 운영 경로 | 저장소의 `chroma_db` 와 설정/env 의 `CHROMA_DB_PATH` 를 심볼릭 링크까지 해석해 보호한다. |
| 원본 `--source` | 운영 경로와 같거나 겹치면(안쪽·바깥쪽 포함) 시작하지 않고 종료 코드 `2` 로 거부한다. |
| 출력 `--output` | 이미 있거나(깨진 링크 포함), 원본·운영 경로와 겹치면 종료 코드 `2` 로 거부한다. |
| 교체 기능 | 없다. 원본이나 운영 경로를 지우거나 교체하지 않고 새 폴더에만 쓴다. |
| 임베딩 모델 | 호출하지 않는다. 원본에 저장된 벡터를 그대로 읽어 쓴다. |
| 실행 메모리 | 문서·벡터는 `limit/offset` 묶음으로만 다루며 전체 벡터를 한 번에 올리지 않는다. |

운영 서버를 멈추지 않고 작업하려면 먼저 운영 `chroma_db` 의 **복사본**을 별도 경로에 만든 뒤,
그 복사본을 `--source` 로 지정한다. `--source` 자체가 운영 경로이면 도구가 거부한다.

---

## 2. 사용법

```bash
# 1) 운영 chroma_db 를 작업용 경로로 복사한다. (복사본은 도구가 만들지 않는다)
#    예: rsync -a <운영 chroma_db>/ <작업폴더>/source/

# 2) 복사본에서 압축 색인을 만들고 검증 보고서를 남긴다.
uv run python scripts/compact_vector_index.py \
  --source <작업폴더>/source \
  --output <작업폴더>/compact \
  --report <작업폴더>/compact_report.json

# 3) 이미 만든 출력을 다시 검증만 한다. (원본·출력 읽기 전용)
uv run python scripts/compact_vector_index.py \
  --source <작업폴더>/source \
  --output <작업폴더>/compact \
  --verify-only \
  --report <작업폴더>/verify_report.json
```

### 2.1 주요 인자

| 인자 | 기본값 | 설명 |
| --- | --- | --- |
| `--source` | 필수 | 원본 Chroma 폴더. 운영 경로 금지. |
| `--output` | 필수 | 새 색인 폴더. 기본 모드에서는 없어야 하며 `--verify-only` 에서는 있어야 한다. |
| `--report` | 없음 | JSON 보고서 파일 경로. 표준출력에도 항상 JSON 을 쓴다. |
| `--collection` | 자동 | 컬렉션이 하나면 그 이름, 여럿이면 `bidding_kb` 를 고른다. 필요 시 명시한다. |
| `--batch-size` | `1000` | 읽기·쓰기·비교 묶음 크기. |
| `--query-count` (`--sample-queries`) | `64` | 원본 벡터에서 고정 시드로 뽑을 표본 질의 수. |
| `--top-k` (`--k`) | `10` | 검색 비교 상위 k. |
| `--seed` | `20261224` | 표본 추출과 질의 잡음의 고정 시드. |
| `--verify-only` | 꺼짐 | 복사하지 않고 기존 출력을 검증한다. |

종료 코드는 `0`(통과), `1`(검증 실패 또는 실행 오류), `2`(경로 계약 거부·인자 오류)다.
복사 모드에서 검증이 실패하면 출력 폴더는 남지만 통과로 보지 않으며, `--report` 파일에는 실패 보고서가 기록된다.

---

## 3. 복사 내용

| 항목 | 처리 |
| --- | --- |
| 컬렉션 이름 | 원본과 같은 이름으로 새 폴더에 만든다. |
| 컬렉션 메타데이터 | `hnsw:space`, HNSW 파라미터, 사용자 키를 그대로 전달한다. |
| 컬렉션 설정 | `configuration_json` 을 `CollectionConfigurationInternal` 로 복원해 전달한다. |
| 문서 | `None`, 빈 문자열 `""`, 유니코드 본문을 구분해 그대로 복사한다. |
| 메타데이터 | 레코드별 `None` 과 값의 타입(문자열/정수/실수/불리언)을 그대로 복사한다. |
| 벡터 | `float32` bit 내용을 기준으로 해시 검증한다. |
| 삭제된 자리 | 출력에는 살아 있는 레코드만 넣으므로 HNSW 원소 수가 살아 있는 문서 수와 같아진다. |

거리 함수가 `cosine` 인 색인은 `chroma-hnswlib` 가 추가 시 정규화 왕복으로 `float32` 최하위 비트가
1 ULP 수준으로 달라질 수 있다. 이 경우에만 `rtol=1e-6, atol=1e-7` 허용오차로 벡터를 비교하고,
그 밖의 거리 함수(`l2`, `ip`)는 bit 단위 일치를 요구한다. 허용오차 정보는 보고서의
`data_match.vector_tolerance` 에 기록한다.

---

## 4. 검증 절차

```mermaid
flowchart LR
    A[원본 색인 복사본] --> B[묶음 단위 읽기]
    B --> C[새 색인에 묶음 쓰기]
    C --> D[색인 flush]
    D --> E[문서 수·id 집합·묶음 해시 비교]
    D --> F[HNSW 원소 수 확인]
    D --> G[표본 질의 검색 비교]
    G --> H[원본 벡터 전수 정답 재현율]
    E --> I[보고서 JSON·종료 코드]
    F --> I
    H --> I
```

1. **문서 수와 id 집합**: 원본·출력 `count()` 와 스트리밍 id 집합 지문을 비교한다.
2. **본문·메타데이터·벡터 묶음 해시**: 같은 `batch-size` 로 두 색인을 읽어 레코드별 해시와 묶음 해시를 비교한다.
3. **컬렉션 설정**: 메타데이터와 HNSW 설정 JSON 이 같은지 확인한다.
4. **HNSW 원소 수**: 출력 HNSW 인덱스의 원소 수가 살아 있는 문서 수와 같은지 확인한다.
5. **표본 질의**: 원본 저장 벡터에서 고정 시드로 표본을 뽑고, 고정 시드 잡음(벡터 노름의 5%)을 더해 자기 자신만 맞히는 질의를 피한다.
6. **검색 비교**: 원본과 출력의 상위 k 일치율을 보고하고, 별도로 **원본 벡터 전체를 전수 계산한 정확 top-k** 대비 재현율을 각각 구한다.
7. **실패 판정**:
   - 문서 수·id 집합·본문·메타데이터·벡터가 다르면 실패
   - 컬렉션 메타데이터 또는 HNSW 설정이 다르면 실패
   - 출력 HNSW 원소 수가 살아 있는 문서 수와 다르면 실패
   - 출력 재현율이 원본 재현율보다 **0.5%p 초과** 하락하면 실패 (`recall_drop_pp > 0.5`)
   - 상위 k 목록 차이 자체는 근사 탐색 차이로 보고하며, 전수 정답 대비 재현율 하락과 구분한다.

---

## 5. 보고서 필드

| 필드 | 내용 |
| --- | --- |
| `schema`, `passed`, `failures` | `vector_index_compaction_v1`, 통과 여부, 실패 사유 코드 목록 |
| `counts` | `source_documents`, `output_documents`, `source_hnsw_elements`, `output_hnsw_elements` |
| `collection_settings` | 메타데이터·설정 일치 여부와 원본/출력 값 |
| `data_match` | `id_set_match`, `content_match`, `text_match`, `vectors_exact_match`, `vectors_close_match`, 묶음 해시 일치 여부, 지문, 불일치 표본 id |
| `queries` | 표본 수, k, 시드, 거리 함수, 두 색인의 재현율, 재현율 하락(%p), top-1/top-k 일치율 |
| `copy` | 복사 모드에서만 기록하는 묶음 크기, 쓴 묶음 수, 쓴 레코드 수 |

실패 사유 문자열은 `count_mismatch`, `id_set_mismatch`, `content_mismatch`,
`collection_metadata_mismatch`, `collection_configuration_mismatch`,
`hnsw_element_count_mismatch`, `recall_drop` 중 해당 항목으로 시작한다.

---

## 6. 검증 명령

```bash
uv run pytest tests/test_vector_index_compact_20261224.py -q
uv run ruff check scripts/compact_vector_index.py tests/test_vector_index_compact_20261224.py
uv run mypy src
uv run python scripts/validate_agent_rules.py
```

시험은 운영 `chroma_db` 대신 임시 폴더의 합성 색인만 사용하며, 다음을 단언한다.
- 경로 계약: 운영 경로, 상대 경로, 심볼릭 링크, 기존 출력, 원본·운영 경로와 중첩된 출력 거부
- 데이터 보존: `None`·빈 본문·유니코드 문서, 레코드별 `None` 메타데이터, 컬렉션 메타데이터·HNSW 설정
- HNSW 원소 수: 출력 HNSW 원소 수와 살아 있는 문서 수 일치
- 실패 탐지: 출력 벡터 또는 메타데이터 변조 시 `--verify-only` 종료 코드 `1`
- 품질 기준: 재현율 0.5%p 하락 판정 함수
