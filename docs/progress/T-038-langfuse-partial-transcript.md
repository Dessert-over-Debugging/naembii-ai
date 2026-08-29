# T-038 중단 응답의 Langfuse 부분 전사 기록

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-29T15:34:58+0900 중단 시점의 안전한 부분 전사를 generation에 보존

- Done: `LangfuseCookingAssistantTelemetry._close_interaction`이 export 가능한
  assistant buffer를 outcome과 무관하게 기록하고, 중단·비어 있지 않은 output에만
  `output_transcript_partial=true`를 추가하도록 수정. 변경:
  `adapters/langfuse_observability.py`, 모듈 `AGENTS.md`.
- Done: completed·interrupted·빈 전사·export disabled와 partial/truncated/sanitized/
  usage 조합을 실제 in-memory Langfuse exporter 속성으로 회귀 검증. 변경:
  `tests/unit/modules/cooking_assistant/adapters/test_langfuse_observability.py`.
- Done: `uv run pytest` → 427 passed, `uv run ruff format --check .` → 67 files
  formatted, `uv run ruff check .` → 통과, `uv run mypy src` → 41 files 통과.
- Decided: interruption에서 generation을 즉시 update/end하되 SDK `flush()`는 호출하지
  않는다 — 외부 전송 대기로 실시간 출력 태스크를 막지 않고 기존 실패 격리를 유지.
- Decided: 공개 WebSocket·Backend 계약은 불변이며, issue #31은 dev 병합 후 종료한다.

## 2026-08-29T15:37:09+0900 dev 대상 PR 생성

- Done: 구현·테스트·문서를 커밋 `4a79d25`로 푸시하고
  [PR #44](https://github.com/Dessert-over-Debugging/naembii-ai/pull/44)를 dev 대상으로
  생성. 본문에 문제 원인, 수정 방식, 검증 결과, T-038과 `Relates to #31`을 기록.
- Next: PR #44를 dev에 병합한 뒤 issue #31에 병합 증거를 남기고 종료한다.

## 2026-08-29T16:18:00+09:00 (corrects 2026-08-29T15:34:58+0900) partial 표식 제거와 span 종료 보장 복구

- Decided: `output_transcript_partial`을 제거한다. 이 표식은
  `outcome == "interrupted" && output != null`로 완전히 파생되어 같은 span의 기존
  필드가 이미 담고 있고, 무엇보다 "partial"이 거짓인 경로가 있다 —
  `connection_lifecycle`은 Provider가 끝낸 턴도 클라이언트 발화 시작이 그 응답을
  먼저 무효화했으면 `interrupted`로 마감하므로(늦은 완료 경로,
  `test_completion_after_invalidation_is_recorded_as_interrupted`) 버퍼에 전문이
  들어 있다. 중단 사실은 기존 `outcome`·`status_message`가 말한다.
- Fixed: `output` 계산이 `generation.update`를 감싼 `try` 밖에 있어, 그 계산이
  실패하면 `finally`의 `end()`가 돌지 않고 `_close_interaction`이 이미
  `self._interaction`을 비운 뒤라 `_give_up()`도 회수하지 못했다. 실패 주입으로
  확인: 이전 상태 exported generation span 0개(응답이 통째로 사라짐), 수정 후 1개.
  전사 값을 `update` 인자로 되돌려 `try` 안에서 계산한다. 변경:
  `adapters/langfuse_observability.py`.
- Done: 모듈 `AGENTS.md`를 정정. `interrupted`는 "완전히 전달되지 않았다"는 뜻이지
  "전혀 닿지 않았다"는 뜻이 아니다 — 공개 계약이 이미 소켓에 쓴 오디오는 되돌릴 수
  없다고 명시한다(barge-in 절). 생성 도중 잘린 조각과 늦은 완료의 전문이 같은
  결말로 기록된다는 사실도 함께 남겼다.
- Done: 회귀 범위 재구성. 중단 턴의 전사·사용량·결말, 전사 없는 중단, 중단 결말의
  전문 보존, barge-in 시 두 턴의 output 귀속을 고정하고, truncation과 sanitized는
  중단과 독립임을 completed·interrupted 두 결말로 parametrize. kill switch도 두
  결말로 확인. 변경:
  `tests/unit/modules/cooking_assistant/adapters/test_langfuse_observability.py`.
- Done: Codex 교차검증 1라운드(read-only, base origin/dev, 커밋 2개 + 미커밋 변경).
  low 4건 전부 수용 — tasks/progress 동기화 누락, AGENTS.md의 "닿지 않았다" 과장,
  truncation·sanitized의 interrupted 커버리지 상실, barge-in 테스트의 output 미검증.
  Codex도 partial 제거가 옳다고 동의했고, 잘못된 turn 반출·가드 우회·kill switch
  우회·span 종료 상실·계약 비호환은 없다고 보고.
- Done: `uv run pytest` → 430 passed, `uv run ruff format --check .` → 67 files
  formatted, `uv run ruff check .` → 통과, `uv run mypy src` → 41 files 통과.
- Blocked: Codex가 제기한 질문 — issue #31의 승인이 "중단되어 전달되지 않은
  assistant 콘텐츠"의 반출까지 명시적으로 포함하는지, 현행 Langfuse 보존·국외
  이전 조건에서 확인 필요. T-028(반출 ADR)이 아직 없어 근거 문서가 비어 있다.
  사용자 확인 대상이며 이 PR의 병합 조건으로 보지 않는다.

## 2026-08-29T16:29:28+09:00 dev 병합과 반출 범위 승인

- Done: [PR #44](https://github.com/Dessert-over-Debugging/naembii-ai/pull/44)를 dev에
  병합(머지 커밋 `f22d092`). 병합 후 dev에서 `uv run pytest` → 430 passed,
  `uv run mypy src` → 41 files 통과로 재확인.
- Decided: 앞선 엔트리의 Blocked 항목 해소. **사용자에게 전달되지 않은 중단 응답
  콘텐츠도 Langfuse 반출 범위에 포함한다**(사용자 결정). 근거 — Langfuse는 개발자
  전용 관측이고, 끼어들기로 끊긴 대화가 프롬프트·응답 길이 문제를 읽는 자리다.
  반출 항목 자체는 넓어지지 않는다: 대상은 이미 반출 중인 assistant 전사와 같은
  종류이고 오디오·token·원본 식별자는 그대로 제외다. 모듈 `AGENTS.md`에 반영했고,
  T-028(반출 ADR) 작성 시 담을 항목으로 태스크 항목에 남겼다.
- Done: issue #31 종료. 이슈 본문이 완료 조건으로 명시한
  `output_transcript_partial` 표식은 리뷰 결과 넣지 않았고, 그 차이와 이유를
  종료 코멘트에 남겼다.
