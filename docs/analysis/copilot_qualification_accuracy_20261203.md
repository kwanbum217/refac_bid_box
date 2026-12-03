# AI 입찰 코파일럿 01 카드 면허·지역 판정 실데이터 검증

> **작성일**: 2026-12-03
> **대상 설계**: [`docs/design/ai_bid_copilot_stages_design_20261130.md`](../design/ai_bid_copilot_stages_design_20261130.md) 5.2, 5.2.2, 5.2.4, 5.10
> **대상 코드**: [`src/app/services/copilot/qualification.py`](../../src/app/services/copilot/qualification.py) (`judge_qualification`, `region_codes_for_name`, `normalize_region_name`, `_license_row_codes`, `load_notice_facts_bulk`)
> **데이터**: 운영 DB 읽기 전용 조회, 2026-12-03
> **표본 시드**: `20261203`
> **코드 변경**: 없음

---

## 1. 목적과 기준

01 카드의 면허·지역 범위 판정(`judge_qualification`)이 실제 G2B 면허제한·참가가능지역 행과 맞는지 확인합니다. 설계서 5.10 정확도 기준과 5.2.4 착수 전 확인 세 가지를 같은 데이터로 검증합니다.

| 기준 | 설계서 내용 | 통과 조건 | 이 보고서의 확인 |
| --- | --- | --- | --- |
| 5.10 정확도 | 최근 공고 50건의 01 판정을 원문과 대조 | 면허·지역 오판 0 | 3장, 150판정 오판 0 |
| 5.2.4 (a) `lmt_grp_no` | 그룹 2개 이상 공고 30건 원문 대조 | 그룹 간 OR/AND 확정, 구현 일치 | 4장, 그룹 간 OR·그룹 내 AND 확정 |
| 5.2.4 (b) 코드 추출 | 최근 공고 200건 제한 행의 코드 추출 실패율 | 5% 이하, 실패 형태 목록 | 5장, 0% |
| 5.2.4 (c) 지역 별칭 | 참가 지역명 고유값 전수 매핑 | 매핑 실패 0 또는 별칭 추가 | 6장, 실패 0 |

검증 범위는 1단계 01 카드의 **면허·지역 범위 판정**입니다. 실적·부정당 항목은 설계 5.2.2 에 따라 항상 `unknown`("준비 중")으로 두고 판정에서 제외합니다. 공고문 본문의 실적 제한·공동수급 방식·지역의무공동도급 조항은 이 카드의 판정 입력이 아니므로 대조 대상에서 뺐습니다.

---

## 2. 표본과 가상 사용자

### 2.1 모집단

| 항목 | 값 | 재현 |
| --- | --- | --- |
| 최근 용역 공고(2026-11-01 이후) | 22,680건 | 8.1 |
| 그중 면허 제한 행이 있는 공고 | 15,557건 | 8.2 |
| 그중 참가 가능 지역 행이 있는 공고 | 9,070건 | 8.2 |
| 면허·지역 제한을 모두 가진 공고 | 7,230건 | 8.2 |

“최근”은 이 Task 지시의 2026-11-01 이후로 잡았습니다. 공고 차수(`bid_ntce_ord`)까지 키로 써서 같은 공고번호의 다른 차수를 섞지 않았습니다.

### 2.2 층화 표본 50건

무작위 표본에서 면허·지역 제한이 모두 30건 이상이 되도록 층을 나눴습니다. 각 층은 키를 사전순으로 정렬한 뒤 `random.Random(20261203).sample(sorted(keys), n)` 으로 뽑았습니다.

| 층 | 뽑은 수 | 표본 안 면허 제한 | 표본 안 지역 제한 |
| --- | --- | --- | --- |
| 면허·지역 모두 있음 | 10건 | 10 | 10 |
| 면허만 있음 | 20건 | 20 | 0 |
| 지역만 있음 | 20건 | 0 | 20 |
| 합계 | 50건 | 30 | 30 |

### 2.3 가상 사용자 3명

면허 코드는 최근 용역 면허 행 34,021건에서 코드별 등장 행 수를 세어 골랐습니다. 1468 은 3,869행으로 가장 흔하고, 4152 는 2행뿐인 희귀 코드입니다.

| 사용자 | 관심 업종 코드 | 코드 등장 행 수 | 관심 지역 | 의도 |
| --- | --- | --- | --- | --- |
| A | `1468` 소프트웨어사업자(컴퓨터관련서비스사업) | 3,869 | `seoul` | 표본에 흔한 업종 + 서울 |
| B | `1468` 소프트웨어사업자(컴퓨터관련서비스사업) | 3,869 | `busan` | 표본에 흔한 업종 + 지방 |
| C | `4152` 유아숲체험원 | 2 | `jeju` | 드문 업종 + 제한 지역 밖 |

C 의 4152 는 표본 50건 중 1건(예일유치원 유아숲체험원 선정용역)에만 나옵니다. 이 공고에서 C 가 실제로 `GO_SCOPE` 를 받아, 드문 코드 일치 경로도 대조표에 들어갔습니다.

---

## 3. 50건 대조표

### 3.1 요약

| 항목 | 값 |
| --- | --- |
| 대조 판정 수 | 150건(공고 50 × 사용자 3) |
| 기대와 실제가 다른 판정 | 0건 |
| `GO_SCOPE` | 8건 |
| `NO_GO` | 142건 |
| `CHECK` | 0건 |
| 면허 항목 `ok` / `fail` | 63 / 87 |
| 지역 항목 `ok` / `fail` | 68 / 82 |
| 면허 항목 `unknown` | 0 |
| 지역 항목 `unknown` / `warn` | 0 / 0 |

기대 판정은 각 공고의 면허제한 행과 참가가능지역 행을 읽어 4장의 확정 규칙으로 매겼습니다. 실제 판정은 `judge_qualification` 을 같은 입력으로 호출해 얻었습니다. 표의 각 칸은 `기대/실제` 입니다.

`CHECK` 가 0건인 이유는 세 사용자 모두 면허 코드와 유효한 지역 코드를 가지고 있고, 표본 50건의 지역명이 전부 시·도 코드로 매핑됐기 때문입니다. 시·군·구 단위 일치로 인한 `WARN` 은 3.4 의 추가 사용자 E 에서 확인했습니다.

### 3.2 50건 대조표

면허 칸은 `lmt_grp_no` 그룹별 코드를 `+`(그룹 안 AND)로, 그룹 사이는 `|`(OR)로 적었습니다. 코드는 `lcns_lmt_nm` 의 `/4자리` 입니다. 지역 칸은 `prtcpt_psbl_rgn_nm` 원문입니다. 칸이 길면 앞부분만 적고 `…` 로 줄였습니다.

| 연번 | 공고번호-차수 | 공고명 | 면허 제한(원문 요약) | 참가 지역(원문) | A 기대/실제 | B 기대/실제 | C 기대/실제 | 오판 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | R26BK01875508-000 | 2027년 공사장 생활폐기물(혼합건설폐기물) … | 1253+6728 | 서울특별시, 인천광역시, 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 2 | R26BK01813988-000 | 600톤 환경에너지시설 대기오염물질 자가측정 … | 1175 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 3 | R26BK01805377-000 | 정읍동초 강당 리모델링공사 가연성폐기물처리용역… | 6728+6770 \| 6728+6778 \| 6728+6786 \| 1257+6728 \| 6728+1143 \| 6770 \| 6778 \| 678… | 전북특별자치도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 4 | R26BK01819037-000 | 풍암중 석면철거공사 감리용역 수의계약 안내공고 | 7472 | 전남광주통합특별시 동구, 전남광주통합특별시 서구, 전남광주통합특별시 남구, 전남광… | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 5 | R26BK01832296-001 | 27학년도 울산고 2학년 제주도 수학여행 위탁… | 1261 \| 1262 \| 1263 | 울산광역시, 제주특별자치도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 6 | R26BK01828603-000 | 새만금 농업용수 공급공사(2공구) 지하안전영향… | 4735 | 전북특별자치도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 7 | R26BK01832227-000 | 하계청솔아파트 재건축사업 공공지원 추진위원회 … | 4712 | 서울특별시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 8 | R26BK01809823-000 | `26~27년 제설장비 임차용역(4권역-이충구… | 4901 \| 4902 | 경기도 평택시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 9 | R26BK01852033-000 | 2027년 버스탑재형 이동단속시스템 유지관리 … | 0036 | 인천광역시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 10 | R26BK01836999-000 | 2027년 영종구 365 생활안전센터 CCTV… | 1164 | 인천광역시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 11 | R26BK01818299-000 | 산업R&D 정보 활용성 제고를 통한 기술금융플… | 1468 | 제한 없음 | GO_SCOPE/GO_SCOPE | GO_SCOPE/GO_SCOPE | NO_GO/NO_GO | - |
| 12 | R26BK01813175-000 | 2027년-2028년 국립아시아문화전당 전산시… | 0036+1468 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 13 | R26BK01861829-000 | 2027년 글로벌 과학기술정책 동향 수집·분석 | 1169 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 14 | R26BK01864279-000 | 2027~2028년 김포시 생활폐기물 수집·운… | 1224 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 15 | R26BK01821055-000 | 2027년 전광판 국가광고 표출 지원 사업 용역 | 1169+2604+3244 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 16 | R26BK01861477-000 | 2027년도 생활폐기물 수집·운반 대행 용역(… | 1224 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 17 | R26BK01843646-000 | 국가 희귀암 정밀의료 연구개발사업 기획연구 | 1169 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 18 | R26BK01824264-000 | [정보,001] ’27년 정보통계데이터담당관 … | 0036+1468 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 19 | R26BK01838431-000 | 2027년 서울 외신 모니터링 용역 | 9999 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 20 | R26BK01864266-000 | 2026학년도 2차년도 1-1 지역특화형 대학… | 1261 \| 1262 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 21 | R26BK01818393-000 | 2027년 행정정보통신시스템 유지보수 용역 | 0036+1468 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 22 | R26BK01856679-000 | 2027~2028년 네트워크 및 정보보호시스템… | 1468+0036 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 23 | R26BK01805102-000 | 국가과학기술연구망 주요백본장비 유지보수 | 0036+1468 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 24 | R26BK01856794-000 | 2027년 오산시 정보화시스템 통합유지보수 용역 | 0036+1468 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 25 | R26BK01867711-000 | 마음에온 고성 통합공공임대주택 건설공사 정기안… | 1397 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 26 | R26BK01805568-000 | 2026년 노후 경찰장비(근접분사기)  불용처분 | 7137 \| 5533 \| 1257 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 27 | R26BK01865835-000 | 산학협력단 2027년도 ERP과제관리원 도급 … | 9999 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 28 | R26BK01777730-000 | 2027년 예일유치원 유아숲체험 활동을 위한 … | 4152 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | GO_SCOPE/GO_SCOPE | - |
| 29 | R26BK01864169-001 | 유네스코 국제무예센터 10주년 백서 발간 | 1169+1517+1518+4440+4444+9901+9902 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 30 | R26BK01823178-000 | 최중증 발달장애인 통합돌봄 주말서비스 운영 모… | 1169 | 제한 없음 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 31 | R26BK01827592-000 | 2027학년도 풍덕초등학교 방과후학교 프로그램… | 제한 없음 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 32 | R26BK01827431-000 | 2027년 도봉구 소식지「도봉뉴스」제작 및 발행 | 제한 없음 | 서울특별시 | GO_SCOPE/GO_SCOPE | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 33 | R26BK01866913-000 | 인천운남고 통학로 주변 보행환경 개선사업 폐기… | 제한 없음 | 인천광역시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 34 | R26BK01850527-000 | 2026년 영농폐기물 수거·위탁처리 용역(4차) | 제한 없음 | 경상남도 진주시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 35 | R26BK01822929-000 | 2027년 이온분석기(MARGA) 유지보수 용역 | 제한 없음 | 서울특별시, 경기도 | GO_SCOPE/GO_SCOPE | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 36 | R26BK01825325-001 | 석문산단 공업용수 가압시설 기본 및 실시설계용역 | 제한 없음 | 충청남도 당진시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 37 | R26BK01871959-000 | [긴급] 2027년 고양시 적환장 생활폐기물(… | 제한 없음 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 38 | R26BK01829880-000 | 군도 및 농어촌도로 시특법 교량(개운교(2) … | 제한 없음 | 강원특별자치도 홍천군 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 39 | R26BK01824352-000 | 기장군 공영차고지 타당성 조사 및 기본계획 수… | 제한 없음 | 부산광역시 | NO_GO/NO_GO | GO_SCOPE/GO_SCOPE | NO_GO/NO_GO | - |
| 40 | R26BK01838391-000 | 2027학년도 교동초등학교 방과후학교 프로그램… | 제한 없음 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 41 | R26BK01806217-000 | 내면 자운3리(경천) 소규모수도시설 개량사업 … | 제한 없음 | 강원특별자치도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 42 | R26BK01811403-000 | 구천동천 하천기본계획 재수립 및 하천시설관리대… | 제한 없음 | 전북특별자치도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 43 | R26BK01871112-000 | 2027년 양주권 자원회수시설 정기보수기간 등… | 제한 없음 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 44 | R26BK01839425-000 | 2027년 오염물질 배출삭감시설 모니터링 용역 | 제한 없음 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 45 | R26BK01816342-000 | 2026학년도 대원외국어고등학교 겨울방학 리더… | 제한 없음 | 서울특별시 | GO_SCOPE/GO_SCOPE | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 46 | R26BK01810733-000 | 합파교 정비공사 기본 및 실시설계 용역 | 제한 없음 | 울산광역시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 47 | R26BK01862839-000 | 2027년 보령시 다회용기 수거,세척,재공급 … | 제한 없음 | 충청남도 보령시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 48 | R26BK01827592-001 | 2027학년도 풍덕초등학교 방과후학교 프로그램… | 제한 없음 | 경기도 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 49 | R26BK01863460-000 | 율현사거리~밤고개교차로 도로 재포장공사 폐기물… | 제한 없음 | 경기도 이천시 | NO_GO/NO_GO | NO_GO/NO_GO | NO_GO/NO_GO | - |
| 50 | R26BK01808313-000 | 해양환경공단 제주지사 온바당호 TOBS-50 … | 제한 없음 | 제주특별자치도 | NO_GO/NO_GO | NO_GO/NO_GO | GO_SCOPE/GO_SCOPE | - |

### 3.3 오판 목록

오판 0건입니다. 오판이 있었다면 `공고번호-차수 / 사용자 / 기대 / 실제 / 원인` 형식으로 아래에 적었을 것입니다. 해당 없음.

### 3.4 경계 사례 추가 확인

본 대조표의 세 사용자 조합 밖에서, 판정이 `CHECK` 로 남아야 하는 경로를 따로 확인했습니다. 같은 50건에 사용자 D(관심 업종·지역 없음)와 E(1468 + 경기도)를 적용했습니다.

| 사용자 | 조건 | `GO_SCOPE` | `NO_GO` | `CHECK` | 지역 `warn` | 해석 |
| --- | --- | --- | --- | --- | --- | --- |
| D | 코드·지역 미등록 | 0 | 0 | 50 | 0 | 제한이 있는 모든 공고에서 확인 필요 |
| E | 1468 + `gyeonggi` | 8 | 41 | 1 | 2 | 경기도 이천시 공고는 지역 `warn` 으로 `CHECK` |

E 의 `warn` 2건 중 1건(경기도 평택시 제설장비 임차)은 면허가 `fail` 이어서 최종 `NO_GO` 가 됐고, 나머지 1건(경기도 이천시 도로 재포장 폐기물처리)은 면허 제한이 없어 `CHECK` 가 됐습니다. 시·군·구 단위 지역명을 시·도 일치만으로 `ok` 처리하지 않는 동작이 의도대로 나옵니다.

---

## 4. `lmt_grp_no` 의미

### 4.1 확정한 규칙

| 단위 | 관계 | 내용 |
| --- | --- | --- |
| 같은 `lmt_grp_no` 안의 행 | AND | 그룹 안 모든 행을 충족해야 그룹이 충족됩니다. |
| 각 행 | OR | `lcns_lmt_nm` 의 코드 또는 `permsn_indstryty_list` 의 허용업종 코드 중 하나를 보유하면 그 행을 충족합니다. |
| 서로 다른 `lmt_grp_no` | OR | 그룹은 대안 패키지입니다. 어느 한 그룹만 충족하면 면허 조건을 만족합니다. |

즉 `lmt_grp_no` 는 “필요한 업종 묶음의 번호”이고, 공고 전체 조건은 그룹들의 논리합(DNF)입니다.

### 4.2 실데이터 근거

최근 용역 공고 15,557건 중 그룹이 2개 이상인 공고는 4,706건(30.3%)입니다. 그중 시드 `20261204` 로 30건을 뽑아 그룹 구성을 읽었습니다.

| 항목 | 값 |
| --- | --- |
| 표본 | 다중 그룹 공고 30건 |
| 그룹 수 분포 | 2그룹 20건, 3그룹 8건, 6그룹 1건, 8그룹 1건 |
| 그룹 크기 분포 | 1행 53개, 2행 17개, 3행 6개, 4행 2개 |
| 한 공고 안에서 다른 그룹에도 다시 나오는 코드가 있는 공고 | 20건 |
| 그룹 구성이 완전히 같은 중복 그룹이 있는 공고 | 0건 |

대표 사례입니다. 왼쪽 읽기(그룹 간 OR)가 원문 취지와 맞고, 오른쪽 읽기(그룹 간 AND)는 같은 업종의 상위·하위 자격을 동시에 요구하게 되어 맞지 않습니다.

| 공고 | 그룹 구성(코드) | 그룹 간 OR 로 읽은 조건 | 그룹 간 AND 로 읽으면 |
| --- | --- | --- | --- |
| 2027학년도 호암중학교 2학년 수학여행 용역 | `1261` / `1262` / `1263` | 종합·국내외·국내 여행업 중 하나 | 세 여행업을 모두 보유 |
| 2027년 부평구청 직원 단체보장보험 가입 | `3823` / `3833` | 생명보험업 또는 손해보험업 | 생명·손해보험을 모두 보유 |
| 한강 노벨문학상 수상 2주년 기념포럼 운영 | `5720` / `9901` | 국제회의기획업 또는 행사대행업 | 두 업종을 모두 보유 |
| 매리취수장 6차 침사지 준설공사 폐기물처리용역 | `1226+6770` / `1226+6778` / `1226+6786` / `6770` / `6778` / `6786` | 수집·운반업과 재활용업(중간·최종·종합 중 하나)의 조합, 또는 재활용업 단독 | 여섯 그룹을 모두 충족 |
| 경상공업고등학교 공간재구조화사업 리모델링 건설폐기물 처리용역 | `1253+6728+1257` / `1253+6728+6770` / `1253+6728+6786` | 건설폐기물 중간처리업 + 수집·운반업 + 처분·재활용업 중 하나 | 세 그룹의 모든 업종을 동시에 보유 |

`1226` 이 여러 그룹에 반복되고, 같은 코드가 단독 그룹(`6770` 등)으로도 나오는 구조는 “그룹 = 대안 패키지”로 읽어야만 의미가 있습니다. 그룹 안 행을 OR 로 바꾸면 `1253+6728` 같은 2행 그룹이 “둘 중 하나”가 되어 패키지 구분 자체가 사라집니다.

### 4.3 30건 전수

| 연번 | 공고번호-차수 | 그룹 구성(그룹 안 `+`, 그룹 사이 `/`) | 그룹 수 | 그룹 간 반복 코드 |
| --- | --- | --- | --- | --- |
| 1 | R26BK01864920-000 | 3823 / 3833 | 2 | - |
| 2 | R26BK01798747-000 | 5720 / 9901 | 2 | - |
| 3 | R26BK01847490-000 | 1261 / 1262 / 1263 | 3 | - |
| 4 | R26BK01810252-001 | 1226+6770 / 1226+6778 / 1226+6786 / 6770 / 6778 / 6786 | 6 | 1226,6770,6778,6786 |
| 5 | R26BK01827143-000 | 1253+6728+1257 / 1253+6728+6770 / 1253+6728+6786 | 3 | 1253,6728 |
| 6 | R26BK01822914-000 | 1253+6728 / 1253 | 2 | 1253 |
| 7 | R26BK01812713-000 | 1263 / 1262 / 1261 | 3 | - |
| 8 | R26BK01869683-000 | 1169+4440 / 1169+4444 | 2 | 1169 |
| 9 | R26BK01873782-000 | 4166 / 4167 | 2 | - |
| 10 | R26BK01827047-000 | 1227+1388 / 1227+6770 | 2 | 1227 |
| 11 | R26BK01849904-001 | 4501 / 4502 | 2 | - |
| 12 | R26BK01823501-000 | 3823 / 3833 / 9999 | 3 | - |
| 13 | R26BK01872385-000 | 1253+6728 / 1253 | 2 | 1253 |
| 14 | R26BK01845085-000 | 1253+6728 / 1253 | 2 | 1253 |
| 15 | R26BK01803008-002 | 1229+1389+1254 / 1229+1254 | 2 | 1229,1254 |
| 16 | R26BK01849873-000 | 4501 / 4502 | 2 | - |
| 17 | R26BK01809501-000 | 1469 / 6527 / 6529 | 3 | - |
| 18 | R26BK01824106-000 | 1257+1227 / 1143+1227 / 6770+1227 / 6786+1227 / 1257 / 1143 / 6770 / 6786 | 8 | 1143,1227,1257,6770,6786 |
| 19 | R26BK01850541-001 | 1260+1164+4636 / 1260+1164+7144 | 2 | 1164,1260 |
| 20 | R26BK01798921-001 | 4966 / 4967 / 4969 | 3 | - |
| 21 | R26BK01861951-000 | 1261 / 1262 | 2 | - |
| 22 | R26BK01866340-000 | 5023+5029+5031+1468 / 5021+5029+5031+1468 | 2 | 1468,5029,5031 |
| 23 | R26BK01872426-000 | 3823 / 3833 / 9999 | 3 | - |
| 24 | R26BK01853333-000 | 4901 / 4902 | 2 | - |
| 25 | R26BK01826039-000 | 3244 / 3230 | 2 | - |
| 26 | R26BK01786432-001 | 4442 / 4444 | 2 | - |
| 27 | R26BK01874541-000 | 1224 / 4050 / 4001 | 3 | - |
| 28 | R26BK01839389-000 | 7466+5529 / 7466+7468 | 2 | 7466 |
| 29 | R26BK01835772-002 | 6786 / 6770 | 2 | - |
| 30 | R26BK01821832-000 | 4166 / 4167 | 2 | - |

### 4.4 구현 일치

| 규칙 | 구현 위치 | 확인 |
| --- | --- | --- |
| 그룹 안 모든 행 필요 | [`qualification.py:301`](../../src/app/services/copilot/qualification.py) 그룹 묶기, [`qualification.py:407`](../../src/app/services/copilot/qualification.py) `_group_status` | 30건 구성과 일치 |
| 그룹 사이 OR | [`qualification.py:311`](../../src/app/services/copilot/qualification.py) 충족 그룹이 하나라도 있으면 `ok` | 일치 |
| 행 안 코드·허용업종 OR | [`qualification.py:384`](../../src/app/services/copilot/qualification.py) `_license_row_status` | 일치 |
| 코드 없음 → `unknown` | [`qualification.py:386`](../../src/app/services/copilot/qualification.py) | 일치 |

표본 50건에는 `0036+1468` 처럼 한 그룹에 두 코드가 든 공고가 6건 있습니다. 사용자 A·B(1468 단독)는 이 6건에서 `NO_GO` 를 받았습니다. 이는 같은 그룹의 두 업종을 모두 요구하는 확정 규칙의 결과이며 오판이 아닙니다. 6건은 국립아시아문화전당 전산시스템 운영, 정보통계데이터담당관, 행정정보통신시스템 유지보수, 네트워크 및 정보보호시스템, 국가과학기술연구망 백본장비 유지보수, 오산시 정보화시스템 통합유지보수 공고입니다.

### 4.5 판정

통과. 그룹 간 OR, 그룹 내 AND 로 확정했고 구현과 일치합니다.

---

## 5. 코드 추출 실패율

실패 행은 `lcns_lmt_nm` 과 `permsn_indstryty_list`(문자열 `None`·빈 값은 제외) 어디에서도 `/(\d{4})` 코드를 하나도 뽑지 못한 행으로 정의했습니다. 판정 함수와 같은 `extract_license_codes` 패턴을 씁니다.

| 표본 | 공고 | 제한 행 | 추출 실패 행 | 실패율 | 기준(5% 이하) |
| --- | --- | --- | --- | --- | --- |
| 최근 용역 200건(시드 20261203) | 200 | 404 | 0 | 0.00% | 통과 |
| 최근 용역 전체(2026-11-01 이후) | 15,557 | 34,021 | 0 | 0.00% | 참고 |

| 실패 형태 | 건수 |
| --- | --- |
| `lcns_lmt_nm` 이 비어 있음 | 0 |
| `lcns_lmt_nm` 에 숫자가 없음 | 0 |
| `lcns_lmt_nm` 에 `/4자리` 코드가 없음 | 0 |
| `permsn_indstryty_list` 만 있고 코드가 없음 | 0 |

보조 관찰입니다.

| 항목 | 값 |
| --- | --- |
| `permsn_indstryty_list` 가 `None` 문자열이거나 빈 값인 행 | 24,793행(34,021행의 72.9%) |
| 한 행의 `lcns_lmt_nm` 에 코드가 2개 이상인 행 | 0행 |

대체 업종 목록이 비어 있는 행이 많아 `_clean_alternate_list` 의 `None` 정규화가 실제로 자주 쓰입니다. 한 행에 코드가 여러 개인 경우는 없어 “행 안 코드 OR”이 표본에서는 단일 코드 비교로 동작합니다.

판정: 통과. 실패율 0% 로 5% 기준을 만족하고 실패 형태가 없습니다.

---

## 6. 지역 별칭 매핑 실패

최근 1년(`collected_at >= 2025-12-03`) 참가가능지역 행 전체를 지역명으로 묶어 `region_codes_for_name` 에 넣었습니다.

| 항목 | 값 |
| --- | --- |
| 참가가능지역 행 | 518,777행 |
| 지역명 고유값 | 402개 |
| 문자열 `None` 지역명 | 3행(고유값 1개, 제한 없음으로 정규화) |
| 시·도 코드 매핑 실패 | 0건 |
| 두 시·도 코드에 걸리는 이름 | 1개(`전남광주통합특별시`, 2,033행, `gwangju`·`jeonnam`) |
| 시·도 단위 지역명 행 | 256,357행(49.4%) |
| 시·군·구 단위 지역명 행 | 262,417행(50.6%) |

상위 지역명입니다.

| 지역명 | 행 수 | 공고 수 |
| --- | --- | --- |
| 경기도 | 37,590 | 37,590 |
| 서울특별시 | 30,953 | 30,953 |
| 부산광역시 | 18,508 | 18,508 |
| 경상남도 | 17,491 | 17,491 |
| 경상북도 | 17,486 | 17,486 |
| 대구광역시 | 15,138 | 15,138 |
| 인천광역시 | 14,548 | 14,548 |
| 전북특별자치도 | 14,513 | 14,513 |
| 충청남도 | 12,745 | 12,745 |
| 울산광역시 | 12,070 | 12,070 |

`전남광주통합특별시` 는 둘째 토큰이 광주 자치구면 `gwangju`, 그 밖의 시·군이면 `jeonnam`, 둘째 토큰이 없으면 두 코드로 매핑됩니다. 표본 50건의 `전남광주통합특별시 동구·서구·남구·북구·광산구` 5행도 모두 `gwangju` 로 매핑됐습니다. 시·군·구 단위 행이 절반을 넘지만 `is_province_level_region_name` 이 시·도 단위만 `ok` 로 두고 나머지는 `warn` 으로 남겨, 본사 소재지 확인이 필요한 공고를 `GO_SCOPE` 로 올리지 않습니다.

판정: 통과. 매핑 실패 0건입니다.

---

## 7. 판정과 고칠 것

| 기준 | 측정 결과 | 판정 |
| --- | --- | --- |
| 5.10 정확도(50건·150판정) | 오판 0건 | 통과 |
| 5.2.4 (a) 그룹 의미 | 그룹 간 OR·그룹 내 AND, 구현 일치 | 통과 |
| 5.2.4 (b) 코드 추출 실패율 | 0.00%(404행 중 0행, 전체 34,021행 중 0행) | 통과 |
| 5.2.4 (c) 지역 별칭 매핑 | 고유값 402개 중 실패 0건 | 통과 |

**종합 판정: 통과.** 운영 코드를 고칠 항목은 없습니다. `qualification.py` 의 그룹·지역·코드 규칙은 이번 측정값과 일치합니다.

남은 위험과 재확인 시점입니다. 결함이 아니라 이번 표본의 한계입니다.

| 항목 | 내용 | 재확인 시점 |
| --- | --- | --- |
| 표본 범위 | 50건·150판정과 다중 그룹 30건은 표본입니다. 모집단 전수 대조가 아닙니다. | 2단계 착수 전 또는 표본을 늘릴 때 |
| 원문 범위 | 원문은 G2B 면허제한·참가가능지역 행입니다. 공고문 본문의 실적·공동수급·지역의무공동도급은 01 카드 범위 밖입니다. | 2단계 보유 면허·본사 소재지 도입 시 |
| 시·군·구 지역 | `WARN` 으로 남겨 `CHECK` 를 유도하는 동작은 의도된 것입니다. | 지역 세분화 판정을 넣을 때 |
| 코드 체계 | 추출은 `/4자리` 고정 패턴입니다. 새 코드 체계가 생기면 실패율을 다시 재야 합니다. | G2B 코드 체계 변경 시 |
| 그룹 의미 | API 행 구조로 확정했습니다. 공고문 본문과의 전수 대조는 30건 범위입니다. | 다중 그룹 공고가 늘어날 때 |

---

## 8. 재현 명령

모든 조회는 저장소 루트에서 실행하며 `scripts/db_readonly_query.py` 의 읽기 전용 세션만 씁니다. 표본 추출·판정 스크립트는 `.cache/r17/` 에 두고 커밋하지 않았습니다. 아래 SQL 과 같은 시드를 쓰면 같은 표본을 얻습니다.

### 8.1 모집단

```sh
uv run python scripts/db_readonly_query.py --format json --sql "SELECT COUNT(*) AS c FROM bid_announcements WHERE category='Servc' AND bid_ntce_dt >= '2026-11-01'"
```

### 8.2 제한 행이 있는 공고 수

```sh
uv run python scripts/db_readonly_query.py --format json --sql "SELECT COUNT(DISTINCT l.bid_ntce_no, l.bid_ntce_ord) AS notices FROM bid_announcement_license_limits l JOIN bid_announcements a ON a.bid_ntce_no=l.bid_ntce_no AND a.bid_ntce_ord=l.bid_ntce_ord WHERE a.category='Servc' AND a.bid_ntce_dt >= '2026-11-01'"

uv run python scripts/db_readonly_query.py --format json --sql "SELECT COUNT(DISTINCT r.bid_ntce_no, r.bid_ntce_ord) AS notices FROM bid_announcement_participation_regions r JOIN bid_announcements a ON a.bid_ntce_no=r.bid_ntce_no AND a.bid_ntce_ord=r.bid_ntce_ord WHERE a.category='Servc' AND a.bid_ntce_dt >= '2026-11-01'"
```

두 결과의 교집합이 7,230건입니다. 층화 표본은 다음 코드로 재현합니다.

```python
import random
both = sorted(license_keys & region_keys)
only_license = sorted(license_keys - region_keys)
only_region = sorted(region_keys - license_keys)
rng = random.Random(20261203)
sample = rng.sample(both, 10) + rng.sample(only_license, 20) + rng.sample(only_region, 20)
```

### 8.3 50건 판정

표본 50건의 `(bid_ntce_no, bid_ntce_ord)` 로 두 제한 테이블을 읽어 `LicenseRow`·`RegionRow` 로 바꾸고, 사용자 A(`["1468"]`, `seoul`), B(`["1468"]`, `busan`), C(`["4152"]`, `jeju`)로 `judge_qualification` 을 호출합니다. 기대 판정은 4.1 규칙을 코드와 별도로 구현해 매겼습니다. 호출 예시는 다음과 같습니다.

```python
from src.app.services.copilot.qualification import judge_qualification, LicenseRow, RegionRow

out = judge_qualification(license_rows, region_rows, user_license_codes=["1468"], user_region_code="seoul")
print(out.verdict["code"], out.items[0]["status"], out.items[1]["status"])
```

### 8.4 다중 그룹 공고 수와 30건 표본

```sh
uv run python scripts/db_readonly_query.py --format json --sql "SELECT COUNT(*) AS c FROM (SELECT l.bid_ntce_no, l.bid_ntce_ord FROM bid_announcement_license_limits l JOIN bid_announcements a ON a.bid_ntce_no=l.bid_ntce_no AND a.bid_ntce_ord=l.bid_ntce_ord WHERE a.category='Servc' AND a.bid_ntce_dt >= '2026-11-01' GROUP BY l.bid_ntce_no, l.bid_ntce_ord HAVING COUNT(DISTINCT l.lmt_grp_no) >= 2) t"
```

30건은 위 조건의 공고 키를 사전순으로 정렬한 뒤 `random.Random(20261204).sample(sorted(keys), 30)` 으로 뽑았습니다. 그룹 구성은 아래 질의 결과를 `lmt_grp_no`·`lmt_sno` 순으로 읽었습니다.

```sh
uv run python scripts/db_readonly_query.py --format json --sql "SELECT bid_ntce_no, bid_ntce_ord, lmt_grp_no, lmt_sno, lcns_lmt_nm, permsn_indstryty_list FROM bid_announcement_license_limits WHERE bid_ntce_no='R26BK01827143' AND bid_ntce_ord='000' ORDER BY lmt_grp_no, lmt_sno"
```

### 8.5 코드 추출 실패율 200건

```sh
uv run python scripts/db_readonly_query.py --format json --sql "SELECT l.bid_ntce_no, l.bid_ntce_ord, l.lmt_grp_no, l.lmt_sno, l.lcns_lmt_nm, l.permsn_indstryty_list FROM bid_announcement_license_limits l JOIN bid_announcements a ON a.bid_ntce_no=l.bid_ntce_no AND a.bid_ntce_ord=l.bid_ntce_ord WHERE a.category='Servc' AND a.bid_ntce_dt >= '2026-11-01' AND (l.bid_ntce_no, l.bid_ntce_ord) IN (SELECT bid_ntce_no, bid_ntce_ord FROM (SELECT l2.bid_ntce_no, l2.bid_ntce_ord FROM bid_announcement_license_limits l2 JOIN bid_announcements a2 ON a2.bid_ntce_no=l2.bid_ntce_no AND a2.bid_ntce_ord=l2.bid_ntce_ord WHERE a2.category='Servc' AND a2.bid_ntce_dt >= '2026-11-01' GROUP BY l2.bid_ntce_no, l2.bid_ntce_ord ORDER BY RAND(20261203) LIMIT 200) t) ORDER BY l.bid_ntce_no, l.bid_ntce_ord, l.lmt_sno"
```

결과 404행을 `extract_license_codes(lcns_lmt_nm, permsn_indstryty_list)` 에 넣어 빈 결과가 나온 행을 셉니다. 전체 34,021행은 같은 질의에서 200건 제한을 빼고 세면 됩니다.

### 8.6 지역명 전수 매핑

```sh
uv run python scripts/db_readonly_query.py --format json --sql "SELECT prtcpt_psbl_rgn_nm AS nm, COUNT(*) AS c FROM bid_announcement_participation_regions WHERE collected_at >= '2025-12-03' GROUP BY prtcpt_psbl_rgn_nm ORDER BY c DESC"
```

각 `nm` 을 `normalize_region_name` 으로 정리한 뒤 `region_codes_for_name` 에 넣고 빈 목록이 나온 값을 셉니다. `None` 문자열은 지역 제한 없음으로 정규화되므로 매핑 실패에서 제외합니다.
