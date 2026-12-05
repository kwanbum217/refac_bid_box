"""판정 엔진 공통 계약 패키지.

이 패키지는 영역 판정 모듈을 import 하지 않습니다. 영역 모듈이 이 패키지의
자료형을 import 하고, 어댑터가 기존 판정 함수 결과를 새 계약으로 옮깁니다.
그래서 `method_reclass_rules`·`copilot.risk_scan` 과의 순환 import 가 없습니다.
"""
