# T-033 음성 타이머 24시간 상한 초과 생성 차단

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-09T13:35:00+0900 태스크 시작과 원인 확정

- Done: [GitHub issue #22](https://github.com/Dessert-over-Debugging/naembii-ai/issues/22)를 작업 정본으로 연결하고, `main`(`15f5a04`, v0.1.0)에서 `hotfix/timer-duration-limit`을 생성했다.
- Done: 원인 확정 — `api/v1/protocol/tool_events.py`의 `TimerStartArguments.duration_ms`가 `PositiveInt`(하한 1만 있음)라 상한 검증이 없다. 모델이 9,000분(540,000,000ms)을 보내도 `client_commands.py`의 `_build_call_payload` 계약 검증을 통과해 tool.call이 클라이언트로 발행되고, 클라이언트가 그대로 타이머를 생성한다.
- Done: 수정 위치 선례 확인 — `client_commands.py`의 `_reject_unknown_step`(계약 검증 통과 후 도메인 규칙 검사, 위반 시 `STEP_NOT_IN_RECIPE` 실패 코드 반환·tool.call 미발행)이 동일 패턴이다.
- Decided: 24시간(1,440분 = 86,400,000ms) 상한은 환경별로 달라질 값이 아닌 제품 불변식이므로 설정이 아니라 이름 있는 도메인 정책(`domain/timer_policy.py`, 신규)에 둔다 (AGENTS.md 규칙).
- Decided: 계약 스키마(`PositiveInt`)는 바꾸지 않는다 — 스키마에 상한을 넣으면 위반이 범용 `INVALID_ARGUMENTS`로 뭉개지는데, 전용 실패 코드(`TIMER_DURATION_EXCEEDED`)를 돌려줘야 모델이 원인을 알고 사용자에게 허용 범위를 안내할 수 있다.
- Next: 도메인 정책 + `client_commands.py` 거부 검사 + 테스트 구현. timer.start 도구 설명에 상한 안내를 추가할지는 프롬프트성 변경이라 사용자 결정 대기.
