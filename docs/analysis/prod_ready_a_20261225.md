# 운영 compose 리눅스 기동·기능 유지 결함 수정

> **작성일**: 2026-12-25
> **주제**: 인프라·운영
> **상태**: active
> **범위**: `docker-compose.prod.yml`, `Dockerfile` 운영 빌드 대상, `src/app/api/v1/health.py`, `src/app/main.py`, `src/app/core/config.py`, `src/tasks/*`, 환경 변수 문서

---

## 1. 요약

빈 데이터 볼륨으로 운영 구성을 새 리눅스 서버에 올렸을 때 기동을 막거나 기능이 조용히 꺼지던 지점을 수정했습니다.

| 결함 | 조치 |
| --- | --- |
| Meilisearch 가 비root(`1000:1000`)로 뜨는데 새 named volume 이 root 소유라 기동 실패 | `meilisearch-init` 일회성 root 초기화 서비스가 볼륨 소유권을 맞춘 뒤 `meilisearch` 가 시작하도록 `depends_on: service_completed_successfully` 추가 |
| 예열 선택 항목(llm·vector_search·search) 실패가 영구 503 으로 고정 | 예열 종료 여부(`finished`)와 항목별 성공(`ok`)을 분리하고, 완료 뒤 선택 실패는 `degraded` 200 + 실패 상세, predictor 실패만 503 유지. 300초 타임아웃 시 남은 작업을 실패 처리 |
| 운영 compose 가 개발 설정을 누락해 기능이 조용히 꺼짐 | 개발 compose 키를 모두 전달하고 시크릿은 환경 변수로만 받음. `CHATBOT_UI_ENABLED=false`, `CHATBOT_BACKGROUND_ENABLED=false` 기본값 명시 |
| 운영 app/worker 가 Dockerfile 마지막 `backup` 스테이지로 빌드됨 | `build.target: runtime` 명시, 릴리스 워크플로 빌드에 `--target runtime` 추가 |
| 메모리 한도 2G 가 실측(앱 2.4~4.1GiB, 재학습 3.7GB)보다 작음 | `APP_MEMORY_LIMIT`·`WORKER_MEMORY_LIMIT` 환경 변수로 조정 가능, 기본 6G |
| cgroup 한도 안에서 `/proc/meminfo` 만 보고 재학습 메모리 확인 | `/sys/fs/cgroup/memory.max` 와 `memory.current` 를 함께 읽어 남은 한도와 host 가용량 중 작은 값을 사용 |

---

## 2. Meilisearch 권한 (전후 기록)

### 원인

`docker-compose.prod.yml` 은 Meilisearch 를 `user: "1000:1000"` 로 실행하지만 새 named volume `meilisearch_data` 는 Docker 가 root 소유로 만듭니다. 이미지 진입점이 `/meili_data` 에 쓰지 못해 재시작 루프에 빠집니다.

### 기준 커밋 재현 (빈 볼륨)

```text
$ docker compose -p prodready_before -f <(git show HEAD:docker-compose.prod.yml) up -d meilisearch
prodready_before-meilisearch-1  ...  Restarting (1) 1 second ago
meilisearch-1 | ERROR meilisearch: error=Permission denied (os error 13)
meilisearch-1 | Error: Permission denied (os error 13)
```

### 조치와 이유

root 실행으로 되돌리지 않고 비root 실행을 유지했습니다. `meilisearch-init` 이 같은 이미지·볼륨을 `user: "0:0"` 으로 한 번 마운트해 `mkdir -p /meili_data && chown -R 1000:1000 /meili_data` 를 수행하고 종료하면, `meilisearch` 가 `service_completed_successfully` 뒤에 시작합니다. 기존에 root 소유로 남아 있던 볼륨을 옮겨 온 경우에도 `chown -R` 이 먼저 돌기 때문에 그대로 기동합니다.

### 수정 후 (빈 볼륨)

```text
$ docker compose -p prodready_mid -f docker-compose.prod.yml up -d meilisearch
meilisearch-init-1  Exited
meilisearch-1        Up 5 seconds (healthy)
{"status":"available"}
```

---

## 3. 준비 상태와 예열

- `/api/v1/health/ready` 응답 필드 이름은 유지하고 `warmup.finished` 와 항목별 `details.*.ok/error` 를 함께 제공합니다.
- `READINESS_REQUIRE_WARMUP=true`(운영) 에서 예열 작업이 아직 진행 중이면 503(`not_ready`) 입니다.
- 모든 예열 작업이 끝났고 `llm`·`vector_search`·`search` 만 실패하면 `degraded` 200 으로 통과하며 실패 항목과 오류 분류를 응답에 남깁니다.
- `predictor` 실패는 계속 503(`not_ready`) 입니다. MySQL·Redis·모델 레지스트리 실패도 그대로 503 입니다.
- 300초(`WARMUP_TIMEOUT_SECONDS`)를 넘겨 끝나지 않은 작업은 `warmup_timeout` 실패로 간주해 응답이 무한 대기하지 않습니다.
- 개발 기본값(`READINESS_REQUIRE_WARMUP=false`)과 응답 필드 이름은 그대로 유지했습니다.

---

## 4. 운영 챗봇 기본 비활성과 배경 작업

운영 compose 기본값은 `CHATBOT_UI_ENABLED=false`, `CHATBOT_BACKGROUND_ENABLED=false` 입니다. 새 코드 기본값은 둘 다 `true` 라 개발 환경 동작은 바뀌지 않습니다.

- `CHATBOT_UI_ENABLED=false`: 일반 사용자에게 챗봇 메뉴·바로가기·페이지·API 가 404 로 숨겨집니다. 관리자(`is_staff`)는 예외로 접근할 수 있으므로 운영에서는 관리자 비밀번호 보호가 필요합니다.
- 되돌리는 법: 운영 `.env` 에 `CHATBOT_UI_ENABLED=true`, `CHATBOT_BACKGROUND_ENABLED=true` 를 넣고 app·worker 를 재기동합니다.
- `CHATBOT_BACKGROUND_ENABLED=false` 가 끄는 범위:
  - 기동 시 벡터 예열(`_warm_vector_search`)
  - 매일 06:00 RAG 통계 예열 크론(`warm_rag_region_stats_task`)
  - 수집 뒤 RAG 통계 예열 큐 적재(`_enqueue_rag_stats_warm`)와 실행 진입점(`_run_rag_stats_warm`)
  - 야간 파이프라인(`nightly_schedule`)의 `rag` 단계
- RAG 통계 캐시 사용처 확인: `src/rag/structured_data.py` 의 `retrieve_structured_data` 를 호출하는 코드는 `src/tasks/rag_stats_warm.py`(예열)와 챗봇 계획·질의 경로(`src/app/services/bid_query_tool.py`, 챗봇 포맷터)뿐입니다. 대시보드·입찰 목록 등 다른 화면은 별도 `src/app/services/dashboard.py` 캐시를 쓰며 이 캐시를 읽지 않습니다. 따라서 챗봇을 끈 운영에서 예열을 멈춰도 다른 화면 기능은 꺼지지 않습니다.

---

## 5. 환경 변수 전달과 비밀값

- 개발 compose 에만 있던 app 12개, worker 17개 키를 운영 compose 에 추가했습니다.
- `GEMINI_API_KEY`, `GEMINI_MODEL`, `LLM_API_BASE_URL`, `LLM_API_MODEL`, `LLM_API_KEY`, `LLM_API_TIMEOUT_SECONDS`, `EMBEDDING_PROVIDER`, `EMBEDDING_MODEL`, `CHATBOT_BACKGROUND_ENABLED` 도 app·worker 에 전달합니다.
- 시크릿 키는 값이 아니라 `${VAR:-}` 로 환경에서만 읽고, 기존 필수 표시(`${VAR:?}`)는 그대로 유지했습니다.
- `LLM_PROVIDER` 허용 값은 `ollama`, `gemini`, `openai_compatible`, `anthropic` 으로 문서화했습니다. `LLM_API_*` 는 이번 과업에서 설정·전달만 하며 실제 API 백엔드 연결 코드는 다음 과업에서 사용합니다.
- 두 compose 키 차이는 `tests/test_prod_ready_20261225.py` 가 허용 목록과 함께 기계 검증합니다.

---

## 6. 메모리 한도와 cgroup

- 운영 app·worker 메모리 한도를 `${APP_MEMORY_LIMIT:-6G}`, `${WORKER_MEMORY_LIMIT:-6G}` 로 바꿨습니다. 실측 app 최대 4.1GiB, 재학습 peak 3.7GB 보다 여유를 둔 값입니다.
- `src/tasks/retrain_task.py` 는 host `/proc/meminfo` 의 `MemAvailable` 과 cgroup v2 `memory.max`·`memory.current` 를 함께 읽습니다.
  - `memory.max` 가 `max` 이거나 파일이 없으면 기존처럼 host `MemAvailable` 기준입니다.
  - 한도가 있으면 `min(host MemAvailable, cgroup 남은 한도)` 를 사용합니다.
  - 진단 결과에 `cgroup_memory_limit_mb`, `cgroup_memory_current_mb`, `cgroup_memory_available_mb` 를 남깁니다.
- 기존 테스트가 `PROC_MEMINFO_PATH` 만 바꿔도 동작하도록 cgroup 파일이 없는 환경은 기존 결과와 같습니다.

---

## 7. 운영 이미지 빌드 대상과 승인

- `docker-compose.prod.yml` app·worker `build.target: runtime` 을 명시해 `backup` 전용 스테이지(mysql-client 등)가 서빙 이미지에 들어가지 않게 했습니다.
- `.github/workflows/release.yml` buildx 명령에 `--target runtime` 을 추가했습니다. 이 파일 수정은 코디네이터가 이번 과업에 한해 승인했으며 `tests/test_release_workflow.py` 단언은 약화하지 않았습니다. `ci.yml` 은 수정하지 않았습니다.

---

## 8. 검증 명령

```bash
uv run pytest tests/test_prod_ready_20261225.py -q
uv run pytest tests/ -q -m 'not data_assets'
uv run mypy src
uv run actionlint
python3 scripts/validate_agent_rules.py --quiet
```

운영 compose 스모크는 별도 프로젝트 이름과 빈 named volume(db·redis·meilisearch)으로 실행한 뒤 `docker compose down -v` 로 컨테이너·네트워크·볼륨을 정리했습니다.

- 첫 스모크(저장소의 gitignore 된 모델 가중치와 `chroma_db` 데이터가 없는 상태): db·redis·meilisearch·worker 는 `healthy`, app 은 `model_registry` 503 으로 `unhealthy` 였습니다. 이는 배포 데이터 자산 부재 때문이며 코드 결함이 아닙니다.
- 격리 스모크(커밋하지 않은 임시 `.orca` 디렉터리에 더미 `model.bin`, 테스트 서명 `MANIFEST`, 초기 `bidding_kb` Chroma 컬렉션을 만들어 app·worker 에만 bind mount): 빈 db·redis·meilisearch 볼륨에서 `db`, `redis`, `meilisearch`, `app`, `worker` 가 모두 `healthy` 가 되었고 `/api/v1/health/ready` 는 Ollama 미기동·선택 예열 실패에도 `200` 을 돌려줬습니다. 임시 데이터와 이미지는 스모크 뒤 모두 삭제했습니다.
- 컨테이너·볼륨·네트워크 잔존 여부는 `docker ps -a`, `docker volume ls`, `docker network ls` 에서 `prodready_` 이름으로 0건임을 확인했습니다. 로컬 작업공간에 실제 모델 가중치가 없어 기본 마운트만으로는 app 이 `healthy` 가 되지 않는 점은 보고서 `remaining_risks` 에 기록합니다.
