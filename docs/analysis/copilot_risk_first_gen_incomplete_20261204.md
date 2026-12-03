# 02 독소조항 카드 첫 생성 미완료 원인 분류 (2026-12-04)

> 작성일: 2026-12-04
> Task: `task_800ff15973c2`
> 기준 창: 2026-12-03 12:00 ~ 2026-12-04 02:00 KST
> 대상: 용역(`Servc`) 공고의 02 `risk` 카드 첫 생성
> 근거: 운영 MySQL 읽기 전용 질의만 사용. 수집 로그는 컨테이너 재생성으로 소실되어 DB 기록만 쓴다.
> 코드 변경: 없음. DB 스키마·데이터 변경: 없음.

---

## 1. 결론 요약

| 항목 | 결론 |
| --- | --- |
| 22시대 2/20 미완료 | 첨부 결함이 아니다. 20건 중 19건은 저장 첨부가 있고, 1건(`R26BK01873746`)은 첨부 링크가 유효한데도 수집 기록이 전혀 없다. 나머지 1건은 22:22:33~34에야 저장이 끝난 지연 완료분으로 본다. 둘 다 재시도로 회복 가능하다 |
| 00:07 20/20 unavailable | 다운로드 실패나 첨부 없음이 아니다. 같은 창에서 `failed` 행은 0건이고, 00:07:50에 1건(`R26BK01875568`)만 저장된 뒤 추가 기록이 없다. 수집 요청 경로가 `failed_recent` 를 돌려준 장애(Redis·큐, 또는 24시간 억제)로 보이며, DB 행을 남기지 않아 사후 추적이 불가능하다 |
| 기록된 수집 시도 28건 | 전부 `stored` + 텍스트 1건 이상이다. `failed`·`pending` 행은 0건이다. 15건은 위험 스캔 결과가 있고 13건은 결과가 없지만 저장 첨부가 있어 카드가 `ready` 다 |
| 정당한 unavailable | 신규 입찰 중 용역 101건 중 첨부 링크가 없는 공고는 1건(1.0%)뿐이다. 따라서 새 공고 20건 표본에서 정당한 unavailable 은 최대 1건이다 |
| 회복 가능 비율 | 22시대 2/2 = 100%, 00:07 표본은 최소 19/20 = 95% 이상이다. 링크가 있는데 저장 기록이 없는 공고 73건이 재시도 대상이다 |

---

## 2. 시각 규약과 모집단

### 2.1 시각 규약

`bid_attachment_files.fetched_at`·`bid_risk_findings.created_at`·`bid_announcements.collected_at` 은 UTC naive 이고, `bid_ntce_dt`·`bid_clse_dt` 는 나라장터 원문 벽시계인 KST naive 다(`src/app/core/timeutil.py`). DB 세션 `NOW()` 도 UTC 를 돌려줬다(2026-12-03 18:10 UTC = 2026-12-04 03:10 KST). 따라서 기준 창은 UTC 로 `2026-12-03 03:00:00` 이상 `2026-12-03 17:00:00` 미만이다.

### 2.2 모집단

| 이름 | 정의 | 건수 |
| --- | --- | ---: |
| P1 기록된 수집 시도 | 기준 창 안에 `bid_attachment_files` 행이 있는 (공고번호, 차수) | 28 |
| P2 신규 용역 배치 | 2026-12-03 10:10 KST 수집분(`collected_at LIKE '2026-12-03 01:10:05.8938%'`)의 `Servc` 공고 | 127 |
| P2-OPEN 입찰 중 | P2 중 `bid_clse_dt > '2026-12-03 22:00:00'` 이고 `ntce_kind_nm <> '취소공고'` | 101 |

P2-OPEN 101건의 구성은 저장 기록 27건, 링크 있음·기록 없음 73건, 링크 없음 1건이다. P1 28건 중 `R26BK01875805` 는 마감(2026-12-03 13:30)이 지나 P2-OPEN 에서 빠진다.

---

## 3. DB 관측 결과

### 3.1 첨부 수집 기록 전체

```sql
SELECT status, COUNT(*) AS c FROM bid_attachment_files GROUP BY status;
```

| status | 건수 |
| --- | ---: |
| stored | 121 |
| failed | 0 |
| pending | 0 |

`failed` 행이 0건이라는 점이 이번 분류의 출발점이다. 수집 함수는 다운로드·압축 해제 실패를 `bid_attachment_files` 의 `failed` 행과 `error` 로 남기고(`src/app/services/attachments/store.py:313`, `:327`), 성공하면 `stored` 로 남긴다(`:351`). 따라서 다운로드 단위 실패는 이 창에 없었다.

### 3.2 두 측정 시점의 저장 완료 배치

```sql
SELECT CASE WHEN fetched_at < '2026-12-03 14:00:00' THEN 'A_2214' ELSE 'B_0007' END AS burst,
       COUNT(*) AS files,
       COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices,
       MIN(fetched_at) AS mn, MAX(fetched_at) AS mx
FROM bid_attachment_files
WHERE fetched_at >= '2026-12-03 03:00:00' AND fetched_at < '2026-12-03 17:00:00'
GROUP BY burst;
```

| 배치 | 파일 | 공고 | 첫 저장(UTC) | 마지막 저장(UTC) | KST |
| --- | ---: | ---: | --- | --- | --- |
| A 22:14 | 99 | 27 | 2026-12-03 13:14:18 | 2026-12-03 13:22:34 | 22:14:18 ~ 22:22:34 |
| B 00:07 | 7 | 1 | 2026-12-03 15:07:50 | 2026-12-03 15:07:50 | 00:07:50 |

기준 창 안 파일은 106건이고 전부 `stored` 다. A 배치는 22:00 측정 직후 시작해 8분 16초 동안 이어졌고, 22:15:55와 22:22:02 사이에 6분의 공백이 있다. B 배치는 `R26BK01875568`(재공고, 마감 2026-12-14 11:00) 1건뿐이다. 그 뒤로 기준 창 안에 새 저장 기록이 없다.

### 3.3 텍스트 추출 손실

```sql
SELECT status, COUNT(*) AS files, SUM(n = 0) AS no_text, SUM(n > 0) AS with_text
FROM (
  SELECT f.id AS id, f.status AS status, COUNT(t.id) AS n
  FROM bid_attachment_files f
  LEFT JOIN bid_attachment_texts t ON t.file_id = f.id
  WHERE f.fetched_at >= '2026-12-03 03:00:00' AND f.fetched_at < '2026-12-03 17:00:00'
  GROUP BY f.id, f.status
) x
GROUP BY status;
```

| status | 파일 | 텍스트 0건 | 텍스트 있음 |
| --- | ---: | ---: | ---: |
| stored | 106 | 0 | 106 |

기준 창의 106개 파일은 모두 텍스트 행이 1건 이상이다. 전체 기간에서 텍스트가 0건인 파일은 2건뿐이며, 둘 다 2026-12-02 수집분 `R26BK01867389`(seq 5 xlsx 미지원, seq 6 빈 텍스트 pdf)다.

### 3.4 위험 스캔 기록

```sql
SELECT COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices,
       COUNT(*) AS findings, MIN(created_at) AS mn, MAX(created_at) AS mx
FROM bid_risk_findings
WHERE created_at >= '2026-12-03 03:00:00' AND created_at < '2026-12-03 17:00:00';
```

기준 창의 스캔 결과는 29행·15공고이고 시각은 13:15:09~13:22:29 UTC(22:15~22:22 KST)다. P1 28건을 스캔 결과 유무로 나누면 아래와 같다.

| 구분 | 공고 |
| --- | ---: |
| 저장 첨부 + 텍스트 + 위험 스캔 결과 있음 | 15 |
| 저장 첨부 + 텍스트 + 스캔 결과 없음(조항 미검출) | 13 |
| 저장 첨부 + 텍스트 0건 | 0 |
| 저장 첨부 0건 | 0 |
| 합계 | 28 |

스캔 결과가 없는 13건도 `bid_risk_findings` 를 지우고 다시 스캔한 뒤 남은 행이 없는 경우이므로(`src/app/services/copilot/risk_findings.py:154`, `:162`) 카드 기준으로는 정상 `ready` 다.

---

## 4. 범주별 건수와 카드 status 연결

### 4.1 P1 기록된 수집 시도 28건

| 범주 | 정의 | 건수 | 카드 status | 코드 경로 |
| --- | --- | ---: | --- | --- |
| (a) | 저장 + 텍스트 + 스캔 결과 | 15 | `ready` (조항 항목) | `src/app/services/copilot/cards.py:598`, `:720` |
| (a') | 저장 + 텍스트, 스캔 결과 0 | 13 | `ready` (조항 미검출) | `src/app/services/copilot/cards.py:602` |
| (b) | 저장됐으나 텍스트 0 | 0 | (발생 시) `ready` | `cards.py:602` |
| (c) | 첨부 저장 0건 | 0 | (발생 시) `unavailable` | `cards.py:600`, `:660` |
| (d) | 실패·대기 행 또는 기타 | 0 | (발생 시) `unavailable`/`pending` | `cards.py:278`, `:627` |

P1 에서 `ready` 가 아닌 공고는 0건이다. 22시대 표본 20건은 P1 27건(22:14 배치)과 00:07 배치 1건을 합친 28건 안에서 고른 것으로 보이며, 이 중 19건이 저장 완료됐다.

### 4.2 P2-OPEN 신규 입찰 중 용역 101건

```sql
SELECT a.hl AS has_link,
       CASE WHEN f.kk IS NULL THEN 'no_files' ELSE 'files' END AS rec,
       COUNT(*) AS notices
FROM (
  SELECT CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk,
         CASE WHEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(raw_data, '$.ntceSpecDocUrl1')), '') = ''
              THEN 'no_link' ELSE 'has_link' END AS hl
  FROM bid_announcements
  WHERE collected_at LIKE '2026-12-03 01:10:05.8938%'
    AND bid_clse_dt > '2026-12-03 22:00:00'
    AND ntce_kind_nm <> '취소공고'
) a
LEFT JOIN (
  SELECT DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk
  FROM bid_attachment_files
  WHERE fetched_at >= '2026-12-03 03:00:00' AND fetched_at < '2026-12-03 17:00:00'
) f ON f.kk = a.kk
GROUP BY a.hl, CASE WHEN f.kk IS NULL THEN 'no_files' ELSE 'files' END;
```

| 링크 | 저장 기록 | 건수 | 범주 | 카드 status |
| --- | --- | ---: | --- | --- |
| 있음 | 있음(텍스트 1건 이상) | 27 | (a)/(a') | `ready` |
| 있음 | 없음 | 73 | (c2) 수집 시도·기록 없음 | `collecting` 또는 `unavailable` |
| 없음 | 없음 | 1 | (c1) 나라장터 첨부 없음 | `unavailable` (정당) |
| 합계 | | 101 | | |

27건 중 15건은 스캔 결과가 있고 12건은 결과가 없다. 링크가 있는데 기록이 없는 73건은 다운로드 행이 없다는 뜻이므로 "다운로드 실패"가 아니라 "수집 작업이 저장 단계에 도달하지 못함"이다. 재시도로 회복 가능한 범주다.

### 4.3 카드 status 분기

`load_cards` 는 위험 결과도 저장 첨부도 없을 때만 수집을 요청한다(`src/app/services/copilot/cards.py:252`). 요청 결과는 다음처럼 카드 상태로 바뀐다.

| 수집 요청 결과 | 카드 status | 위치 |
| --- | --- | --- |
| `queued`/`in_progress` | `collecting` | `cards.py:280`, `:660` |
| `failed_recent` (Redis·큐 장애, 24시간 억제, 전부 실패) | `unavailable` | `cards.py:282`, `:672` |
| 저장 첨부 있음 + 결과 없음 | `ready` (조항 미검출) | `cards.py:602` |
| 결과 없음 + 저장 없음(`RESULT_STORED` 경합) | `pending` | `cards.py:627` |

`should_suppress_retry` 는 `status != success` 또는 `stored <= 0` 이면 24시간 억제 표시를 남긴다(`src/app/services/copilot/collect_trigger.py:65`, `:73`). 이 표시와 중복 잠금은 Redis 에만 있어 컨테이너 재생성으로 사라지고, DB 에는 흔적이 남지 않는다.

---

## 5. 22시대 2/20 미완료 원인

22:00 KST 기준 신규 입찰 중 용역 상위 20건을 같은 조건(`bid_clse_dt > '2026-12-03 22:00:00'`, `ntce_kind_nm <> '취소공고'`)으로 재구성하면 아래와 같다.

```sql
SELECT a.no, a.ord, a.dt,
       CASE WHEN f.kk IS NULL THEN '-' ELSE DATE_FORMAT(f.at, '%H:%i:%s') END AS at_txt
FROM (
  SELECT bid_ntce_no AS no, bid_ntce_ord AS ord, bid_ntce_dt AS dt,
         CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk
  FROM bid_announcements
  WHERE collected_at LIKE '2026-12-03 01:10:05.8938%'
    AND bid_clse_dt > '2026-12-03 22:00:00'
    AND ntce_kind_nm <> '취소공고'
  ORDER BY bid_ntce_dt DESC LIMIT 20
) a
LEFT JOIN (
  SELECT CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk, MIN(fetched_at) AS at
  FROM bid_attachment_files
  GROUP BY CONCAT(bid_ntce_no, ':', bid_ntce_ord)
) f ON f.kk = a.kk
ORDER BY a.dt DESC;
```

| 결과 | 건수 | 근거 |
| --- | ---: | --- |
| 저장 완료 | 19 | 22:14:18~22:22:34 UTC |
| 저장 기록 없음 | 1 | `R26BK01873746` |
| 합계 | 20 | |

- `R26BK01873746`(등록공고, 마감 2026-12-09 12:00)은 `ntceSpecDocUrl1` 이 `https://www.g2b.go.kr` 로 시작하는 유효 링크다. 링크 필터(`src/app/services/announcement_attachments.py:13`)를 통과하므로 수집 작업이 실행됐다면 `stored` 또는 `failed` 행이 남아야 한다. 두 행 모두 없다는 것은 작업이 저장 단계에 도달하지 못했다는 뜻이다.
- 19건 중 마지막 저장은 `R26BK01875749` 22:22:34, 그 직전이 `R26BK01875620` 22:22:33 이다. 22:00 시작 180초 기준으로는 18건만 `ready` 였고, 이 늦은 완료 1건이 두 번째 미완료로 보인다. 요청별 시각이 DB 에 없어 어느 쪽인지는 확정할 수 없다.
- 즉 2건 모두 첨부 결함이 아니다. 1건은 수집 요청·작업 유실(재시도 필요), 1건은 큐 지연에 따른 180초 초과(대기로 해결)다.

---

## 6. 00:07 20/20 unavailable 원인

00:07 KST 배치에서 저장된 공고는 `R26BK01875568` 1건뿐이고, 그 뒤 기준 창 안에 저장·실패·스캔 기록이 전혀 없다. `R26BK01875568` 은 22:00 표본 상위 20에 들지 않는 다음 순번(공고게시 09:23:08)이다.

DB 로 확인되는 사실은 다음과 같다.

| 관측 | 값 | 의미 |
| --- | ---: | --- |
| 기준 창 `failed` 행 | 0 | 다운로드 단위 실패 없음 |
| 00:07:50 이후 저장 행 | 0 | 이후 요청은 저장까지 가지 못함 |
| 00:07:50 저장 공고 | 1 (`R26BK01875568`) | 수집 경로가 완전히 죽은 것은 아님 |
| 신규 입찰 중 링크 없는 공고 | 1/101 | 정당한 unavailable 상한 |

20건이 모두 `unavailable` 이 되려면 각 요청이 `collecting` 이 아니라 `failed_recent` 를 돌려받아야 한다(`cards.py:282`). `failed_recent` 는 Redis 연결 실패, 큐 등록 실패, 24시간 억제 표시, 전부 실패 중 하나다(`collect_trigger.py:166`~`:199`). 그런데 `failed` 행이 0건이고, 24시간 억제 표시는 작업이 한 번 실행되어 `stored <= 0` 이어야 남는다(`collect_trigger.py:73`, `:226`). 따라서 "첨부가 없어서" 또는 "다운로드가 실패해서" 20건이 모두 unavailable 이 된 것이 아니다. 가장 일관된 설명은 컨테이너 재생성 시점의 Redis·큐 장애로 요청 경로가 `failed_recent` 를 돌려준 것이다.

이 경로는 DB 행을 남기지 않으므로 사후에 공고별로 구분할 수 없다. 00:07 표본이 신규 입찰 중 용역에서 나왔다면 정당한 unavailable 은 최대 1건이고, 최소 19건(95%)은 재시도로 회복 가능하다.

---

## 7. 정당한 unavailable 과 회복 가능

| 시점 | 표본 | ready | 정당한 unavailable | 회복 가능 | 회복 가능 비율 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 22:00 | 20 | 18 | 0 | 2 | 2/2 = 100% |
| 00:07 | 20 | 0 | 최대 1 | 최소 19 | 19/20 = 95% 이상 |
| 기록된 시도(P1) | 28 | 28 | 0 | 0 | 해당 없음 |

정당한 unavailable 은 "나라장터에 첨부 링크가 아예 없는" 경우로 한정했다. P2-OPEN 101건 중 그런 공고는 `R26BK01875349` 1건뿐이다. 나머지 73건은 링크가 있으므로 수집을 다시 걸면 `ready` 로 갈 수 있다.

---

## 8. 개선 후보와 코드 위치

| 우선 | 항목 | 위치 | 근거 | 기대 효과 |
| ---: | --- | --- | --- | --- |
| 1 | 수집 요청·작업 상태를 DB 에 남긴다 | `src/app/services/copilot/collect_trigger.py:65`, `:172`, `:226`; `src/tasks/scheduled_tasks.py:443` | 00:07 20/20, 22:00 `R26BK01873746` 모두 Redis 표시만 있고 DB 행이 없다 | unavailable 원인을 사후에 구분하고 재시도 대상 73건을 바로 찾는다 |
| 2 | `failed_recent` 사유를 분리한다 | `collect_trigger.py:166`~`:199`; `cards.py:278` | Redis 장애·큐 실패·억제·전부 실패가 같은 `unavailable` 로 뭉친다 | 카드 문구와 지표에서 장애와 정당한 실패를 구분한다 |
| 3 | 수집 작업을 병렬화하거나 공고 수집 시점에 미리 받는다 | `src/tasks/worker.py:551`; `src/tasks/scheduled_tasks.py:334`; `src/app/services/attachments/store.py:303` | 27건 배치가 8분 16초 걸렸고 180초 초과분이 생겼다 | 02 카드 첫 생성 P95 와 180초 내 ready 비율 개선 |
| 4 | 저장 첨부는 있는데 텍스트가 0건이면 `ready` 대신 손실 상태를 드러낸다 | `cards.py:602`; `src/app/services/copilot/risk_findings.py:236`, `:323` | 텍스트 0건 파일도 `has_stored_attachments` 가 참이라 "조항 미검출" `ready` 가 된다 | 추출 손실을 "이상 없음"으로 오인하지 않게 한다 |
| 5 | 다운로드 실패의 24시간 억제를 줄이거나 지수 백오프로 바꾼다 | `collect_trigger.py:49`~`:55`, `:242` | 일시 실패 1회로 하루 종일 unavailable 이 될 수 있다 | 일시 장애 회복 시간 단축 |
| 6 | `RESULT_STORED` 경합을 `ready` 로 처리한다 | `cards.py:252`, `:266`; `collect_trigger.py:163` | 저장 확인과 요청 사이에 다른 요청이 저장하면 `pending` 1회가 난다 | 간헐적 `pending` 응답 제거 |

지표 쪽은 `src/app/services/attachments/metrics.py` 가 `stored`/`failed` 파일만 집계하므로(`:96`, `:145`), 위 1번처럼 요청 단위 상태가 DB 에 쌓이면 "수집 요청 대비 ready 전환" 지표를 같은 파일에 추가할 수 있다. 스키마 변경이 필요한 항목은 사전 승인이 필요하다.

---

## 9. 한계

| 한계 | 내용 | 영향 |
| --- | --- | --- |
| 로그 소실 | 컨테이너 재생성으로 Arq·Redis 로그가 없다 | 요청별 결과와 시각을 DB 로만 추정한다 |
| 요청 감사 행 없음 | 카드 요청은 DB 에 남지 않는다(`copilot_usage_events` 는 2026-12-02 6행뿐) | 22:00·00:07 표본 20건의 공고번호를 DB 로 확정할 수 없다. 상위 20 재구성과 배치 시각으로 추정했다 |
| Redis 상태 소실 | 중복 잠금과 24시간 억제 표시가 Redis 에만 있다 | 00:07 unavailable 이 억제인지 장애인지 DB 로 구분할 수 없다 |
| 공고 수집 정지 | `bid_announcements.collected_at` 최대값이 2026-12-03 01:37 UTC(10:37 KST)다 | 10:37 KST 이후 나라장터에 새로 올라온 공고는 DB 에 없어 표본에 들어올 수 없다 |
| 표본 재구성 | 요청 시각이 없어 180초 경계의 정확한 2건을 특정할 수 없다 | 1건은 `R26BK01873746`, 1건은 22:22:33~34 완료분으로 추정한다 |

---

## 10. 재현

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT status, COUNT(*) AS c FROM bid_attachment_files GROUP BY status" --format json
uv run python scripts/db_readonly_query.py --sql "SELECT CASE WHEN fetched_at < '2026-12-03 14:00:00' THEN 'A_2214' ELSE 'B_0007' END AS burst, COUNT(*) AS files, COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices, MIN(fetched_at) AS mn, MAX(fetched_at) AS mx FROM bid_attachment_files WHERE fetched_at >= '2026-12-03 03:00:00' AND fetched_at < '2026-12-03 17:00:00' GROUP BY burst" --format json
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices, COUNT(*) AS findings FROM bid_risk_findings WHERE created_at >= '2026-12-03 03:00:00' AND created_at < '2026-12-03 17:00:00'" --format json
```

4장의 P2-OPEN 집계 질의와 5장의 상위 20 질의는 본문에 그대로 적었다. 모든 질의는 `scripts/db_readonly_query.py` 의 읽기 전용 검사를 통과했고, DB 쓰기는 하지 않았다.
