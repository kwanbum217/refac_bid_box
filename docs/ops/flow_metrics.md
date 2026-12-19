# 흐름 속도·품질 주간 원장

## 지표 정의

`scripts/flow_metrics.py`는 Orca 조율 DB, 로컬 `main` Git 이력, GitHub `ci.yml` 실행 이력, 현재 작업 트리의 `.orca/reports/*review*.json`을 읽어 `FLOW_METRICS_ROW_1` JSONL 행 하나를 만듭니다. Orca DB는 SQLite URI의 `mode=ro`로 열며, 원본 데이터나 스키마를 변경하지 않습니다. CI 명령을 사용할 수 없으면 CI 지표만 `null` 값으로 기록합니다.

| 구분 | 지표 | 계산 |
| --- | --- | --- |
| 속도 | 빌더 Dispatch→완료 | 비리뷰 Task 각 Dispatch부터 완료까지 분, 중앙값·p75·p90·건수 |
| 속도 | 빌더 완료→리뷰 Dispatch | 리뷰 Task의 `deps`에 연결된 선행 Task 완료부터 리뷰 Dispatch까지 분 |
| 속도 | 리뷰 Dispatch→완료 | 리뷰 Task 각 Dispatch부터 완료까지 분 |
| 속도 | 브랜치 마지막 커밋→main 병합 | 첫 번째 부모 기준 main 병합의 두 번째 부모 커밋 시각부터 병합 시각까지 분 |
| 속도 | 주간 main 병합 | 기간에 포함된 첫 번째 부모 병합 수 |
| 품질 | 재작업률 | Dispatch 2회 이상 또는 제목에 rework·redo·재작업이 있는 일반 Task 비율 |
| 품질 | 리뷰 fail 비율 | `.orca/reports/*review*.json`의 fail 판정 / 유효 verdict 수 |
| 품질 | main CI 녹색률·경과 | 기간 중 완료된 CI의 성공률과 마지막 성공 이후 경과 분 |
| 품질 | 되돌림·같은 파일 수정 | revert 제목 커밋 수와 병합 후 7일 안 같은 파일 `fix:` 커밋이 뒤따른 병합 비율 |

제목에 `judge-vote`, `judge vote`, `판정 투표`가 포함된 자동 판정 Task는 `quality.judge_vote_tasks` 별도 계열에 기록하며 일반 Task 재작업률과 속도 분모에서 제외합니다. 퍼센트형 지표는 분모가 없으면 `null`입니다. 시간은 UTC를 기준으로 조회하며 JSON 시각 값은 입력 원본 표기를 보존하고, 주간 실행의 기본 기간은 최근 7일입니다.

## 채택 규칙

속도만 좋아지고 품질이 나빠진 변경은 채택하지 않습니다. 속도나 품질 중 하나가 기준선보다 10% 넘게 나빠지면 원인을 조사하는 과업을 만듭니다. 표본 수가 다르거나 비율의 기준 분모가 0인 경우 숫자만 비교해 결론 내리지 말고 원시 건수와 경과를 함께 확인합니다.

2026-12-18 기준선은 2026-10-15부터 2026-12-18까지 실제 자료를 다시 수집해 원장에 기록했습니다. 코디네이터 참고 실측(빌더 중앙 16분, 리뷰 대기 1분, 리뷰 4분, 병합 대기 중앙 16분·p90 1.9시간, CI 60회 중 52회 실패)과 크게 다른 결과는 `.orca/reports/flow_metrics_ledger_20261218.json`의 해석 메모에서 수집 범위와 원인을 확인합니다.

## 주간 실행

```sh
uv run python scripts/flow_metrics.py --dry-run
uv run python scripts/flow_metrics.py
uv run python scripts/flow_metrics.py --since 2026-12-11 --until 2026-12-18 --dry-run
```

`make flow-metrics-dry-run`은 출력만 하고, `make flow-metrics`는 `data/flow_metrics/ledger.jsonl`(gitignore 대상)에 한 행을 추가합니다. 추적 파일에 쓰면 주간 실행이 main 작업 트리를 더럽혀 판정 자동 고리 병합을 막기 때문이며, `docs/ops/flow_metrics_ledger.jsonl` 은 2026-12-18 기준선 기록으로만 둡니다. 자동 실행 템플릿은 `ops/launchd/com.refacbidbox.flow-metrics.plist`이며 매주 월요일 09:00(기기 현지 시간)에 실행합니다. 설치 전에 저장소 루트에서 다음 명령으로 생성 결과를 확인합니다.

```sh
uv run python scripts/install_flow_metrics_launchd.py
uv run python scripts/install_flow_metrics_launchd.py --install
```

설치 스크립트는 기본적으로 plist를 표준 출력에 렌더링하고, `--install`을 준 경우에만 `~/Library/LaunchAgents`에 씁니다. 실제 설치는 운영 담당자가 검토 후 수행합니다.

기준선에서 확인한 차이: 코디네이터 참고치는 CI 60회 중 52회 실패였고, 이번 로컬 `gh` 수집은 지정된 약 65일 기간에서 완료 실행 622회 중 464회 성공(성공률 74.6%)이었습니다. 참고치와 표본 수·실패율 차이가 크며, 기간 길이와 workflow 실행 가시성 차이 중 무엇이 원인인지 이 자료만으로 구분할 수 없습니다. 기준선 명령은 기간 필터를 적용한 CI 실행 전체(최대 1,000건)를 가져오므로 다음 주에도 실행 수와 성공·실패 원시 건수를 확인합니다. 이번 실행은 `.orca/reports`의 fail 판정 1건을 확인해 리뷰 fail 비율을 1/1로 기록했습니다. 이전 수집보다 빌더 Dispatch 표본은 908건에서 914건, 리뷰 완료 표본은 520건에서 523건, main 병합은 683건에서 698건으로 늘었습니다. Orca 기록 DB가 수집 시점에 따라 달라질 수 있으므로 기준선 원장 행은 마지막 실제 수집 결과를 사용합니다.
