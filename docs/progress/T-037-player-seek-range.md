# T-037 `player.seek` 영상 범위 점검

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-28T00:20:47+0900 seek 상한 가드 구현 (기존 tool call 가드 패턴 재사용)

- Done: `ClientCommandBridge`에 `_reject_out_of_range_seek` 추가 —
  `_reject_excessive_timer`·`_reject_unknown_step`과 같은 발행 전 거절 패턴.
  상한은 backend bootstrap의 단계 영상 구간에서 도출
  (`max_seek_position_ms_from_video_ends`): **모든** 단계에 `video_end_ms`가
  있을 때만 그 최댓값, 하나라도 없으면 상한 없음(클라이언트 판정). 초과 시
  `SEEK_POSITION_OUT_OF_RANGE`를 FunctionResponse로만 반환(공개 payload 변경
  없음, AsyncAPI 재생성 불필요). 변경: application/client_commands.py,
  application/connection_lifecycle.py(배선), agent/command_descriptions.py
  (실패 시 안내 한 줄), docs/contracts/cooking-assistant-websocket-v1.md
  (서버 상한·클라이언트 clamp/reject 책임 명시),
  tests/unit/.../test_client_commands.py(경계값 3종 + 상한 도출 파라미터라이즈).
  검증: `uv run pytest` → 428 passed, `uv run ruff format --check .`·
  `uv run ruff check .`·`uv run mypy src` 통과.
- Decided: 서버는 영상 길이를 추정하지 않는다 — 신뢰 근거는 backend가 준
  단계 영상 구간뿐이므로 완전 매핑일 때만 상한을 걸고, 실제 영상 길이의 진실
  원천(클라이언트)의 clamp/reject 책임을 계약 문서에 명시. issue #32의
  "서버가 임의 영상 길이를 추정하지 않음" 조건과 #20(단계 동기화) 분리 유지.
- Next: Codex 교차 리뷰 후 커밋·PR (사용자 지시 대기).

## 2026-08-28T00:27:17+0900 사용자 결정: videoEndMs는 모든 단계에 필수 — 조건 분기 제거

- Done: 사용자 확인("모든 단계에 무조건 video_end_ms 있음")에 따라 재구현.
  `RecipeStepContext.video_end_ms`·bootstrap 어댑터 `videoEndMs`를 필수로
  올리고(누락 시 SessionBootstrapError, fail-closed), 상한 도출 헬퍼
  `max_seek_position_ms_from_video_ends`와 브리지의 None 분기를 제거 —
  배선은 `max(step.video_end_ms ...)` 한 줄. 계약 문서 2곳 갱신
  (websocket-v1: 상한 서술 단순화, backend-internal-api: videoEndMs 필수
  semantics 기록). 테스트: videoEndMs 누락 bootstrap 실패 테스트 추가,
  None-상한 테스트 2종 제거, 픽스처 4곳에 video_end_ms 보강.
  검증: `uv run pytest` → 424 passed, ruff format/check·mypy 통과.
- Decided: 상한 미지(None) 경로는 계약상 존재하지 않는 상태이므로 코드에서
  표현하지 않는다 — 백엔드가 계약을 어기면 조용한 우회 대신 bootstrap 실패.
- Next: Codex MCP read-only 교차 리뷰(브랜치 전체, base dev) 후 결과 반영.

## 2026-08-28T00:35:46+0900 Codex 교차 리뷰 수렴 — low 2건(수용 1·유예 1), 구현 결함 0건

- Done: Codex MCP read-only 리뷰(scope: 브랜치 전체 미커밋 변경, base dev
  6ba425b). 구현 결함·계약·런타임 안전·보안 문제 없음 확인(경계값 수락/거절,
  발행 전 거절 경로의 상태 격리, 공개 AsyncAPI 불변, 생성 지점 이관 완전성).
  F-002(수용, low): max() 배선 회귀 테스트 부재 →
  `test_wired_seek_bound_is_the_maximum_video_end_across_steps` 추가, 검증
  라운드 지적(최댓값이 첫 단계면 첫 단계 배선 오류를 못 잡음) 반영해 3단계
  가운데 최댓값(480k·600k·300k)으로 수정, Codex 확인 완료. 검증:
  `uv run pytest` → 425 passed, ruff format/check·mypy 통과.
- Decided: F-001(유예, low): 도구 설명 한 문장 추가에 대한 실모델 평가는
  T-012 유예 결정(2026-07-25, 사용자 별도 평가 파이프라인)이 덮는다 —
  T-039의 실모델 평가 유예(F-004)와 같은 처리.
- Next: 사용자 지시에 따라 커밋·PR 진행.

## 2026-08-28T16:58:39+0900 사용자 리뷰 완료, 커밋·PR 생성

- Done: 사용자가 전체 변경 직접 리뷰(계약 강화 결정 2건 포함 승인, 도메인
  모델에 배경 NOTE 주석 추가). 커밋 `f952f38`로 브랜치
  fix/player-seek-range-guard 푸시(커밋·푸시 훅 통과), dev 대상
  [PR #41](https://github.com/Dessert-over-Debugging/naembii-ai/pull/41)
  생성. PR 본문에 문제·수정·검증·태스크 동기화 기록, Relates to #32.
- Next: PR #41 dev 병합 후 issue #32 종료, T-037 Done 이동.

## 2026-08-28T17:00:08+0900 태스크 완료 문서를 PR에 선반영 (사용자 지시)

- Done: 사용자 지시("문서 작업하고 commit 해서 읽고 머지할 수 있게")에 따라
  `docs/tasks.md`의 T-037 Done 이동과 T-038 blocked-by 해소를 이 PR 브랜치에
  포함. Done 항목은 PR #41 자체에 실려 있어 병합되는 시점에 사실과 일치하며,
  병합 전 dev에는 존재하지 않으므로 선기록이 아님을 항목에 명시.
- Decided: 병합 후 별도 북키핑 커밋(dev 직접 푸시) 없이 이 PR 하나로 태스크
  문서까지 완결한다 — T-039 때의 병합 후 커밋 방식 대신 사용자 요청 반영.
- Next: 병합 후 남는 유일한 작업은 GitHub issue #32 종료(완료 코멘트 포함).
