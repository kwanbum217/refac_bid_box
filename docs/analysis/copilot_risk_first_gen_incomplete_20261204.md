# 02 독소조항 카드 첫 생성 미완료 원인 분류 (2026-12-04)

> 작성일: 2026-12-04
> Task: `task_5c65ac6f1c59` (재작업, 리뷰 대상 커밋 `50eb1d54`)
> 기준 창: 2026-12-03 12:00 ~ 2026-12-04 02:00 KST
> 대상: 용역(`Servc`) 공고의 02 `risk` 카드 첫 생성
> 근거: 운영 MySQL 읽기 전용 SELECT 와 Redis 상태(TTL)만 사용. 수집 로그는 컨테이너 재생성으로 소실되어 DB 행과 Redis 표시로만 판정한다.
> 코드 변경: 없음. DB 스키마·데이터 변경: 없음.

---

## 1. 결론 요약

| 항목 | 결론 |
| --- | --- |
| 22시대 2/20 미완료 | 첨부 다운로드 결함이 아니다. `R26BK01873746` 은 22:15 무렵(22:14~22:15)에 24시간 재시도 억제 표시가 남아 카드가 `failed_recent` 경로로 `unavailable` 이 됐고, `R26BK01875749` 는 22:22:34에 저장이 끝나 180초 창을 1초 넘겼다. 두 건 모두 첨부 링크는 유효하다 |
| 00:07 20/20 unavailable | Redis·큐 장애가 아니다. 22:15 배치가 남긴 24시간 억제 표시 48건이 00:07까지 살아 있었고, 요청은 `collect_trigger.py` 의 `failed_key` 분기에서 `failed_recent` 를 돌려받아 `unavailable` 이 됐다. 00:07:47~50에도 새 억제 표시 5건과 저장 1건이 발생해 Redis·큐·작업 실행이 정상임을 보여 준다 |
| 22:15 억제 배치 48건 | 48건 모두 유효한 나라장터 첨부 링크가 있는데도 저장 0건으로 끝나 24시간 억제 표시가 남았다. 작업 단위 예외는 `session.rollback()` 으로 파일 행까지 지우므로 DB 에는 흔적이 없고 Redis 표시만 남는다. 예외의 구체 원인은 로그 소실로 확정할 수 없다 |
| 기록된 수집 시도 28건 | 전부 `stored` + 텍스트 1건 이상이다. `failed`·`pending` 행은 0건이다. 15건은 위험 스캔 결과가 있고 13건은 결과가 없지만 저장 첨부가 있어 카드가 `ready` 다 |
| 정당한 unavailable | 신규 입찰 중 용역 101건에서 첨부 링크가 없는 공고는 1건(`R26BK01875349`)뿐이다. 취소공고 6건은 P2-OPEN 밖이며 첨부가 없어 억제가 정당하다 |
| 회복 조건 | 억제 표시 47건은 24시간 자동 재시도가 차단된다. 표시를 지우고 다시 요청하거나 만료(2026-12-04 22:15 무렵)를 기다려야 한다. 나머지 26건은 다음 카드 요청에서 수집이 다시 걸린다 |

이전 판(커밋 `50eb1d54`)의 "00:07 은 컨테이너 재생성 시점의 Redis·큐 장애", "Redis 상태 소실로 구분 불가", "`R26BK01873746` 은 수집 요청·작업 유실" 서술은 이번 재조사에서 사실과 다름을 확인해 아래와 같이 정정한다. Redis 는 22:15에 설정된 표시가 00:07과 현재까지 TTL 만 줄어든 채 남아 있어 재시작되지 않았다.

---

## 2. 방법과 시각 규약

### 2.1 수집 수단

| 수단 | 내용 |
| --- | --- |
| DB | `scripts/db_readonly_query.py` 의 읽기 전용 SELECT 만 사용했다. 세션은 `READ ONLY` 트랜잭션이다 |
| Redis | `refac_bid_box-redis-1` 의 `copilot:collect:*:failed` 키와 TTL 을 읽었다. 값 변경·삭제는 하지 않았다 |
| 로그 | 컨테이너 재생성으로 Arq·애플리케이션 로그가 없어 사용하지 않았다 |

억제 표시 설정 시각은 `set_at = now - (86400 - ttl)` 로 역산했다. Redis 서버 시계와 호스트 시계가 수십 초 어긋날 수 있어 표시 시각은 분 단위로만 해석한다.

### 2.2 시각 규약

`bid_attachment_files.fetched_at`·`bid_risk_findings.created_at`·`bid_announcements.collected_at` 은 UTC naive 이고, `bid_ntce_dt`·`bid_clse_dt` 는 나라장터 원문 벽시계인 KST naive 다(`src/app/core/timeutil.py`). 따라서 기준 창은 UTC 로 `2026-12-03 03:00:00` 이상 `2026-12-03 17:00:00` 미만이다.

### 2.3 모집단

| 이름 | 정의 | 건수 |
| --- | --- | ---: |
| P1 기록된 수집 시도 | 기준 창 안에 `bid_attachment_files` 행이 있는 (공고번호, 차수) | 28 |
| P2 신규 용역 배치 | 2026-12-03 10:10 KST 수집분(`collected_at LIKE '2026-12-03 01:10:05.8938%'`)의 `Servc` 공고 | 127 |
| P2-OPEN 입찰 중 | P2 중 `bid_clse_dt > '2026-12-03 22:00:00'` 이고 `ntce_kind_nm <> '취소공고'` | 101 |

`bid_announcements.collected_at` 최대값은 `2026-12-03 01:37:50` UTC(10:37:50 KST)다. 10:37 KST 이후 나라장터에 새로 올라온 공고는 DB 에 없어 표본에 들어올 수 없다.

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

`failed` 행이 0건이라는 점이 이번 분류의 출발점이다. `collect_notice` 는 다운로드·압축 해제 실패를 `failed` 행과 `error` 로 남기고(`src/app/services/attachments/store.py:327`), 성공하면 `stored` 로 남긴다(`:351`). 그런데 작업 도중 예외가 나면 `collect_and_analyze_notice` 가 `session.rollback()` 으로 그때까지 쓴 `failed`·`stored` 행을 모두 지운다(`src/tasks/scheduled_tasks.py:397`). 작업 단위 예외는 DB 에 아무 행도 남기지 않는다.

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

기준 창 안 파일은 106건이고 전부 `stored` 다. A 배치는 22:14:18에 시작해 8분 16초 동안 이어졌고, 22:15:55와 22:22:02 사이에 6분의 공백이 있다. B 배치는 `R26BK01875568`(재공고, 마감 2026-12-14 11:00) 1건뿐이다.

### 3.3 텍스트 추출 손실

```sql
SELECT SUM(n = 0) AS no_text, SUM(n > 0) AS with_text, COUNT(*) AS files
FROM (
  SELECT f.id AS id, COUNT(t.id) AS n
  FROM bid_attachment_files f
  LEFT JOIN bid_attachment_texts t ON t.file_id = f.id
  WHERE f.fetched_at >= '2026-12-03 03:00:00' AND f.fetched_at < '2026-12-03 17:00:00'
  GROUP BY f.id
) x;
```

| 파일 | 텍스트 0건 | 텍스트 있음 |
| ---: | ---: | ---: |
| 106 | 0 | 106 |

기준 창의 106개 파일은 모두 텍스트 행이 1건 이상이다. 전체 기간에서 텍스트가 0건인 파일은 2건뿐이며, 둘 다 2026-12-02 수집분 `R26BK01867389`(seq 5 xlsx 미지원, seq 6 빈 텍스트 pdf)다.

### 3.4 위험 스캔 기록

```sql
SELECT COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices,
       COUNT(*) AS findings, MIN(created_at) AS mn, MAX(created_at) AS mx
FROM bid_risk_findings
WHERE created_at >= '2026-12-03 03:00:00' AND created_at < '2026-12-03 17:00:00';
```

기준 창의 스캔 결과는 29행·15공고이고 시각은 13:15:09~13:22:29 UTC(22:15~22:22 KST)다.

---

## 4. 범주별 건수와 카드 status 연결

### 4.1 P1 기록된 수집 시도 28건

| 범주 | 정의 | 건수 | 카드 status | 코드 경로 |
| --- | --- | ---: | --- | --- |
| (a) | 저장 + 텍스트 + 스캔 결과 | 15 | `ready` (조항 항목) | `src/app/services/copilot/cards.py:598`, `:720` |
| (a') | 저장 + 텍스트, 스캔 결과 0 | 13 | `ready` (조항 미검출) | `cards.py:602` |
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
    AND category = 'Servc'
    AND bid_clse_dt > '2026-12-03 22:00:00'
    AND ntce_kind_nm <> '취소공고'
) a
LEFT JOIN (
  SELECT DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk
  FROM bid_attachment_files
  WHERE fetched_at >= '2026-12-03 03:00:00' AND fetched_at < '2026-12-03 17:00:00'
) f ON f.kk = a.kk
GROUP BY a.hl, rec;
```

| 링크 | 저장 기록 | 건수 | 카드 status |
| --- | --- | ---: | --- |
| 있음 | 있음(텍스트 1건 이상) | 27 | `ready` |
| 있음 | 없음, 억제 표시 없음 | 26 | `collecting` (다음 요청에서 수집) |
| 있음 | 없음, 24시간 억제 표시 있음 | 47 | `unavailable` |
| 없음 | 없음 | 1 | `unavailable` (정당) |
| 합계 | | 101 | |

억제 표시가 있는 47건은 모두 `ntceSpecDocUrl1` 이 비어 있지 않고, `describe_announcement_links` 가 받아들이는 `https://www.g2b.go.kr` 첨부 URL 이 1건 이상 있다. 즉 "첨부가 없어서" unavailable 이 된 것이 아니다.

### 4.3 카드 status 분기

`load_cards` 는 위험 결과도 저장 첨부도 없을 때만 수집을 요청한다(`src/app/services/copilot/cards.py:252`, `:254`). 요청 결과는 다음처럼 카드 상태로 바뀐다.

| 수집 요청 결과 | 카드 status | 위치 |
| --- | --- | --- |
| `stored` (이미 저장 첨부 있음) | `ready` | `collect_trigger.py:163`~`:164`, `cards.py:602` |
| `queued`/`in_progress` | `collecting` | `cards.py:280`, `:600` |
| `failed_recent` (억제 표시, Redis·큐 장애, 전부 실패) | `unavailable` | `cards.py:282`, `:672` |
| 저장 첨부 있음 + 결과 없음 | `ready` (조항 미검출) | `cards.py:602` |
| 결과 없음 + 저장 없음(`RESULT_STORED` 경합) | `pending` | `cards.py:627` |

`has_stored_attachments` 는 `status = 'stored'` 행만 보고 텍스트 유무는 보지 않는다(`src/app/services/copilot/risk_findings.py:236`~`:247`). 따라서 저장 첨부가 있으면 텍스트가 0건이어도 `ready` 다.

---

## 5. 22시대 2/20 미완료 원인

22:00 KST 기준 신규 입찰 중 용역 상위 20건을 같은 조건으로 재구성하면 아래와 같다. 저장 시각은 `bid_attachment_files` 의 공고별 마지막 `fetched_at` 이다.

```sql
SELECT a.no, a.ord, a.dt,
       CASE WHEN f.kk IS NULL THEN '-' ELSE DATE_FORMAT(f.at, '%H:%i:%s') END AS at_txt
FROM (
  SELECT bid_ntce_no AS no, bid_ntce_ord AS ord, bid_ntce_dt AS dt,
         CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk
  FROM bid_announcements
  WHERE collected_at LIKE '2026-12-03 01:10:05.8938%'
    AND category = 'Servc'
    AND bid_clse_dt > '2026-12-03 22:00:00'
    AND ntce_kind_nm <> '취소공고'
  ORDER BY bid_ntce_dt DESC LIMIT 20
) a
LEFT JOIN (
  SELECT CONCAT(bid_ntce_no, ':', bid_ntce_ord) AS kk, MAX(fetched_at) AS at
  FROM bid_attachment_files
  GROUP BY CONCAT(bid_ntce_no, ':', bid_ntce_ord)
) f ON f.kk = a.kk
ORDER BY a.dt DESC;
```

| 순위 | 공고 | 저장 완료(KST) | 22:22:33 까지 ready |
| ---: | --- | --- | :---: |
| 1 | R26BK01863642 | 22:15:53 | 예 |
| 2 | R26BK01863643 | 22:15:54 | 예 |
| 3 | R26BK01869728 | 22:15:55 | 예 |
| 4 | R26BK01870788 | 22:14:18 | 예 |
| 5 | R26BK01875723 | 22:22:06 | 예 |
| 6 | R26BK01875446 | 22:22:02 | 예 |
| 7 | R26BK01872236 | 22:22:08 | 예 |
| 8 | R26BK01874892 | 22:22:18 | 예 |
| 9 | R26BK01872208 | 22:22:19 | 예 |
| 10 | R26BK01875756 | 22:22:21 | 예 |
| 11 | R26BK01875554 | 22:22:22 | 예 |
| 12 | R26BK01875598 | 22:22:25 | 예 |
| 13 | R26BK01875647 | 22:22:26 | 예 |
| 14 | R26BK01875292 | 22:22:28 | 예 |
| 15 | R26BK01871702 | 22:22:29 | 예 |
| 16 | R26BK01863644 | 22:22:32 | 예 |
| 17 | R26BK01875620 | 22:22:33 | 예 |
| 18 | R26BK01875675 | 22:15:07 | 예 |
| 19 | R26BK01875749 | 22:22:34 | 아니오 |
| 20 | R26BK01873746 | 저장 행 없음 | 아니오 |

180초 창의 끝이 22:22:33 부근이었다면 18건이 `ready`, 2건이 미완료다(측정 시작 시각 자체는 DB 에 남아 있지 않다). 두 건의 원인은 서로 다르다.

- `R26BK01873746`(등록공고, 마감 2026-12-09 12:00)은 `ntceSpecDocUrl1` 을 포함해 유효 첨부 URL 이 5건 있다. 그런데 `bid_attachment_files` 행이 하나도 없고, 22:15 무렵(22:14~22:15)에 `copilot:collect:R26BK01873746:000:failed` 표시가 설정됐다. 표시는 작업이 실행된 뒤에만 남으므로(`src/tasks/scheduled_tasks.py:428`~`:447`) 수집 작업은 실행됐고, 저장 0건으로 끝나 24시간 억제된 것이다. 22:19:33 이후 카드 요청은 `collect_trigger.py:172` 의 `failed_key` 분기에서 `failed_recent` 를 받아 `unavailable` 이 된다. "수집 요청·작업 유실"이 아니라 "작업 실행 후 저장 0건 + 24시간 억제"다.
- `R26BK01875749`(등록공고)는 22:22:34에 저장이 끝났다. 22:22:33 기준 1초 초과이며, A 배치가 27공고를 8분 16초에 처리한 큐 지연의 마지막 구간이다. 측정 종료 직후 `ready` 로 바뀌므로 별도 조치가 필요 없다.

---

## 6. 00:07 20/20 unavailable 원인

00:07 KST 배치에서 저장된 공고는 `R26BK01875568` 1건뿐이다. 이 공고는 P2-OPEN 74순위(공고게시 09:23:08)이며, 21순위는 `R26BK01875742`(09:53:26)다. "상위 20 다음 순번"이 아니다.

### 6.1 Redis 억제 표시

현재 남아 있는 `copilot:collect:*:failed` 키는 55건이다. TTL 을 역산한 설정 시각 분포는 아래와 같다.

| 설정 시각(KST, 분 단위) | 건수 | 공고 구성 |
| --- | ---: | --- |
| 22:14~22:15 | 48 | 등록·재공고·변경, 모두 첨부 링크 있음, 저장 행 0 |
| 23:57 | 2 | 취소공고, 첨부 링크 없음 |
| 00:07 | 5 | 취소공고 4, 등록공고 1(`R26BK01873086`, 링크 있음) |
| 합계 | 55 | 링크 있음 49, 링크 없음(취소) 6 |

55건 중 47건이 P2-OPEN(링크 있음·저장 기록 없음 73건)에 속한다. 나머지 8건은 22:00 기준 이미 마감된 공고 2건과 취소공고 6건이다.

### 6.2 왜 20건이 모두 unavailable 인가

`request_collection` 은 저장 첨부가 없고 `failed_key` 가 있으면 큐에 넣지 않고 즉시 `failed_recent` 를 돌려준다(`src/app/services/copilot/collect_trigger.py:163`~`:174`). 카드 경로는 이 값을 `unavailable` 로 매핑한다(`src/app/services/copilot/cards.py:282`).

00:07 시점의 표본 20건 공고번호는 DB 에 남아 있지 않다. 다만 아래 사실로 원인을 좁힐 수 있다.

| 관측 | 값 | 의미 |
| --- | ---: | --- |
| 22:15 배치 억제 표시 | 48건 | 00:07까지 TTL 만 줄어든 채 잔존. Redis 재시작 없음 |
| 21~40순위 중 억제 상태 | 18/20 | 나머지 2건은 22:15에 저장 완료된 공고 |
| 41~60순위 중 억제 상태 | 18/20 | 같은 분포 |
| 기준 창 `failed` 행 | 0 | `_all_attempts_failed` 경로 아님 |
| 00:07:47~50 새 억제 표시 | 5 | 작업이 실행되어 저장 0건으로 끝난 흔적 |
| 00:07:50 저장 | 1 (`R26BK01875568`, 7파일) | Redis·큐·작업 실행 정상 |

20건 전부가 `unavailable` 이 되려면 20건 모두 `failed_recent` 를 받아야 한다. `failed_recent` 는 (1) 억제 표시, (2) Redis 연결 예외, (3) 큐 등록 실패, (4) 전부 실패(`_all_attempts_failed`) 중 하나다. (4)는 `failed` 행이 0건이라 성립하지 않는다. (2)·(3)은 00:07:47~50에 새 표시 5건과 저장 1건이 발생한 사실과 모순된다. 따라서 남는 경로는 (1) 억제 표시이며, 22:15 배치가 남긴 48건이 00:07에도 유효했다는 점이 이를 직접 뒷받침한다.

이전 판의 "컨테이너 재생성 시점의 Redis·큐 장애" 설명은 채택하지 않는다. Redis 키가 22:15 설정분부터 00:07 설정분까지 TTL 만 줄어든 채 연속으로 남아 있고, 00:07에도 새 키가 쓰였다. Redis 상태 소실 전제 자체가 사실과 다르다.

억제 표시를 남긴 작업 실패의 구체적 예외 원인(다운로드 전 단계 예외, 추출 결과 0건, DB 오류 등)은 로그가 없어 확정할 수 없다. 다만 `R26BK01873746` 과 22:15 배치 48건 모두 유효 첨부 URL 이 1건 이상이므로 "첨부가 없어서" 생긴 억제는 아니다.

---

## 7. 정당한 unavailable 과 회복 가능

| 시점 | 표본 | ready | 정당한 unavailable | 자동 재시도 차단 | 즉시 회복 가능 | 회복 방법 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 22:19~22:22 | 20 | 18 | 0 | 1 (`R26BK01873746`) | 1 (`R26BK01875749`) | `R26BK01875749` 는 22:22:34 저장 완료. `R26BK01873746` 은 표시 삭제 후 재요청 또는 24시간 만료 대기 |
| 00:07 | 20 | 0 | 최대 1 | 20 (표본이 모두 억제 상태인 경우) | 0 | 표시 삭제 후 재요청. 만료는 2026-12-04 22:15 무렵 |
| 기록된 시도(P1) | 28 | 28 | 0 | 0 | 해당 없음 | 조치 불필요 |

정당한 unavailable 은 "나라장터에 첨부 링크가 아예 없는" 경우로 한정했다. P2-OPEN 101건 중 그런 공고는 `R26BK01875349`(79순위, 마감 2026-12-07) 1건뿐이다. 취소공고 6건은 P2-OPEN 에서 제외되며 첨부가 없어 억제가 정당하다.

주의할 점은 억제 표시가 걸린 47건을 "재시도하면 바로 회복"으로 셀 수 없다는 것이다. 표시가 있는 동안 `request_collection` 은 큐에 넣지 않으므로, 운영자가 `copilot:collect:<공고번호>:<차수>:failed` 키를 지우거나 24시간 만료를 기다려야 한다. 26건(링크 있음·표시 없음)만 다음 카드 요청에서 자동으로 수집이 걸린다.

---

## 8. 개선 후보와 코드 위치

| 우선 | 항목 | 위치 | 근거 | 기대 효과 |
| ---: | --- | --- | --- | --- |
| 1 | 수집 요청·작업 결과를 DB 에 남긴다 | `src/app/services/copilot/collect_trigger.py:65`, `:172`, `:226`; `src/tasks/scheduled_tasks.py:428`~`:447` | 00:07 20/20, 22:15 배치 48건, `R26BK01873746` 모두 Redis 표시만 있고 DB 행이 없다 | unavailable 원인을 사후에 구분하고 재시도 대상을 바로 찾는다 |
| 2 | 저장 0건에 24시간 억제를 걸지 말고 짧은 TTL·지수 백오프로 바꾼다 | `collect_trigger.py:50`, `:55`, `:65`~`:79`; `scheduled_tasks.py:443`~`:448` | 링크가 유효한 49건이 저장 0건 한 번으로 24시간 차단됐다 | 일시 장애 회복 시간을 줄이고 00:07 20/20 같은 대량 unavailable 을 막는다 |
| 3 | `failed_recent` 사유를 분리한다 | `collect_trigger.py:160`~`:199`; `cards.py:278`~`:283` | Redis 장애·큐 실패·억제·전부 실패가 같은 `unavailable` 로 뭉친다 | 카드 문구와 지표에서 장애와 정당한 실패를 구분한다 |
| 4 | 수집 작업을 병렬화하거나 공고 수집 시점에 미리 받는다 | `src/tasks/worker.py:196`; `src/tasks/scheduled_tasks.py:334`; `src/app/services/attachments/store.py:297` | 27건 배치가 8분 16초 걸렸고 180초 초과분이 생겼다 | 02 카드 첫 생성 P95 와 180초 내 ready 비율 개선 |
| 5 | 저장 첨부는 있는데 텍스트가 0건이면 `ready` 대신 손실 상태를 드러낸다 | `cards.py:602`; `src/app/services/copilot/risk_findings.py:236`~`:247` | 텍스트 0건 파일도 `has_stored_attachments` 가 참이라 "조항 미검출" `ready` 가 된다 | 추출 손실을 "이상 없음"으로 오인하지 않게 한다 |
| 6 | `RESULT_STORED` 경합을 `ready` 로 처리한다 | `cards.py:252`, `:266`; `collect_trigger.py:163` | 저장 확인과 요청 사이에 다른 요청이 저장하면 `pending` 1회가 난다 | 간헐적 `pending` 응답 제거 |

지표 쪽은 `src/app/services/attachments/metrics.py` 가 `stored`/`failed` 파일만 집계하므로(`:107`, `:142`), 위 1번처럼 요청 단위 상태가 DB 에 쌓이면 "수집 요청 대비 ready 전환" 지표를 같은 파일에 추가할 수 있다. 스키마 변경이 필요한 항목은 사전 승인이 필요하다.

2번과 1번은 함께 가야 한다. TTL 을 줄이면 Redis 표시로 표시 시각을 역산하는 이번 조사 수단도 약해지므로, DB 에 요청·결과를 남긴 뒤 TTL 을 줄이는 순서가 맞다.

---

## 9. 한계

| 한계 | 내용 | 영향 |
| --- | --- | --- |
| 로그 소실 | 컨테이너 재생성으로 Arq·애플리케이션 로그가 없다 | 22:15 배치 48건의 구체 예외 원인을 확정할 수 없다 |
| 요청 감사 행 없음 | 카드 요청은 DB 에 남지 않는다(`copilot_usage_events` 는 2026-12-02 6행뿐) | 22:00·00:07 표본 20건의 공고번호를 DB 로 확정할 수 없다. 순위 재구성과 저장 시각으로 추정했다 |
| 표시 시각 오차 | TTL 역산은 Redis 서버 시계에 의존한다 | 표시 시각은 분 단위로만 신뢰한다(22:14~22:15) |
| 공고 수집 정지 | `bid_announcements.collected_at` 최대값이 2026-12-03 01:37 UTC(10:37 KST)다 | 10:37 KST 이후 나라장터에 새로 올라온 공고는 DB 에 없어 표본에 들어올 수 없다 |
| 표본 재구성 | 요청 시각이 없어 180초 경계의 정확한 2건을 특정할 수 없다 | 18건 ready/2건 미완료가 되려면 창 끝이 22:22:33 부근이어야 한다는 역산만 가능하다 |

---

## 10. 재현

```bash
uv run python scripts/db_readonly_query.py --sql "SELECT status, COUNT(*) AS c FROM bid_attachment_files GROUP BY status" --format json
uv run python scripts/db_readonly_query.py --sql "SELECT CASE WHEN fetched_at < '2026-12-03 14:00:00' THEN 'A_2214' ELSE 'B_0007' END AS burst, COUNT(*) AS files, COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices, MIN(fetched_at) AS mn, MAX(fetched_at) AS mx FROM bid_attachment_files WHERE fetched_at >= '2026-12-03 03:00:00' AND fetched_at < '2026-12-03 17:00:00' GROUP BY burst" --format json
uv run python scripts/db_readonly_query.py --sql "SELECT COUNT(DISTINCT CONCAT(bid_ntce_no, ':', bid_ntce_ord)) AS notices, COUNT(*) AS findings FROM bid_risk_findings WHERE created_at >= '2026-12-03 03:00:00' AND created_at < '2026-12-03 17:00:00'" --format json
docker exec refac_bid_box-redis-1 redis-cli --scan --pattern 'copilot:collect:*:failed' | wc -l
docker exec refac_bid_box-redis-1 redis-cli ttl copilot:collect:R26BK01873746:000:failed
```

4장의 P2-OPEN 집계 질의와 5장의 상위 20 질의는 본문에 그대로 적었다. 모든 DB 질의는 `scripts/db_readonly_query.py` 의 읽기 전용 검사를 통과했고, DB 쓰기는 하지 않았다. Redis 는 읽기만 했다.
