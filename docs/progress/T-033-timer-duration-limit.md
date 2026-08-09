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

## 2026-08-09T13:44:58+0900 사용자 결정으로 구현 방식 변경 후 구현 완료

- Decided: (corrects 2026-08-09T13:35:00+0900의 Decided) 별도 `domain/timer_policy.py`는 만들지 않는다 — 사용자 결정. 상수 하나짜리 파일은 과하고, `_reject_unknown_step`도 브리지 안에서 검사하는 선례가 있다. AGENTS.md의 "이름 있는 도메인 정책" 요건은 `client_commands.py`의 이름 있는 상수 `_MAX_TIMER_DURATION_MS`(설정 아님) + 테스트로 충족.
- Decided: timer.start 도구 설명에 24시간 상한 안내 추가 — 사용자 결정(대기 중이던 항목). 모델이 초과 요청을 호출 전에 거르고 허용 범위를 안내하게 한다.
- Done: `client_commands.py`에 `_MAX_TIMER_DURATION_MS`(86,400,000ms)·`_TIMER_DURATION_EXCEEDED` 추가, `_reject_excessive_timer`를 `_reject_unknown_step`과 같은 자리에서 검사(초과 시 tool.call 미발행). `command_descriptions.py` timer.start 설명에 상한 안내. 계약 문서 발행 조건 절에 상한 규칙 병기(docs/contracts/cooking-assistant-websocket-v1.md).
- Done: 회귀 테스트 `test_timer_beyond_24_hours_is_rejected_without_publishing`(상한+1ms 거부·미발행, 정확히 상한은 발행) 추가 (`uv run pytest` → 400 passed; ruff format·check, mypy 통과)
- Next: codex-review 후 커밋·PR.

## 2026-08-09T13:49:11+0900 codex-review 1라운드 수렴

- Done: Codex 읽기 전용 리뷰(범위: main merge-base 15f5a04 대비 브랜치 전체 + 미커밋 변경) — 발견 1건(low), 코드 결함 0건. 상한 산술·경계 포함 판정·발행 전 거부 순서·계약 호환·비밀 유출 없음이 확인됨.
- Decided: F-001(도구 설명 변경에 평가 시나리오 없음) → deferred — AGENTS.md 요건은 맞지만 평가 시나리오 구축은 사용자 결정(2026-07-25)으로 이미 T-012에 위임된 사안. T-009·T-019와 같은 선례로 기록만 남긴다.
- Blocked: Codex의 확인 요청 — Swagger MCP 등록 1.0.0의 `duration_ms`가 양수 제약뿐인지 실등록부 대조는 이번 세션에서 미수행(스키마를 바꾸지 않아 호환은 유지되나, 등록부 확인은 인증 필요).
- Next: 사용자 승인 시 커밋·PR.

## 2026-08-09T14:03:13+0900 커밋·PR 생성과 교차 리뷰 토론 게시

- Done: 사용자 승인으로 fix 커밋 `2e8f5dd`(src 2·테스트 1·계약 문서 1) 후 [PR #25](https://github.com/Dessert-over-Debugging/naembii-ai/pull/25) 생성(base `main`). 커밋 전 pre-commit 전체 훅·400 tests 재확인.
- Done: Codex 스레드에서 쟁점 4건(F-001 보류 판정, 브리지 단일 강제 vs 스키마 상한, 24시간 세 곳 중복의 드리프트 위험, 경계 포함 해석) 토론 — 전건 수렴, 기록을 PR 댓글로 게시.
- Decided: 미래 조건 합의 — `tool.call` 발행 지점이 브리지 밖에 하나 더 생기는 변경은 그 변경이 먼저 상한 불변식을 중앙화하거나 브리지 경유를 증명해야 한다.
- Next: PR 리뷰·머지 대기. 머지 후 tasks.md Done 이동.

## 2026-08-09T14:07:04+0900 main 머지 확인과 태스크 완료

- Done: 사용자가 PR #25를 main에 머지(머지 커밋 `12d9d4e`), issue #22 자동 종결 확인. 머지된 main에서 `uv run pytest` → 400 passed 재확인.
- Done: tasks.md에서 T-033을 Now → Done으로 이동(같은 변경).
- Next: 없음 — 태스크 종료. 배포 반영은 T-032의 dev 검증·prod 승격과 함께 사용자 승인 하에 진행.
