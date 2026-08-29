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
