# T-007 ADK run_live 어댑터·프롬프트 조립·프로덕션 엔트리포인트

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-24T15:32:15+0900 ADK 어댑터·프롬프트·main.py 구현 완료

- Done: AgentSettings/ServerSettings(config.py), 시스템 프롬프트 조립(agent/prompt.py — 도메인 PromptContext만
  입력받는 순수 함수), ADK 어댑터(adapters/adk_agent_session.py — 연결별 Agent·Runner·InMemorySessionService·
  LiveRequestQueue, RunConfig=BIDI·AUDIO·클라이언트 VAD·session_resumption·context compression),
  AgentSessionError 하위 계층(Start/Close/Stream) + lifecycle except 축소, AgentSession 포트에 wait_for_failure
  추가(_receive가 socket·runtime·agent 실패를 race), 포트 확장(start에 VerifiedPrincipal 주입), create_app
  shutdown_hooks(훅별 grace 제한), main.py(설정 검증→실어댑터 조립→uvicorn, console script naembii-ai).
  검증: ruff/mypy(33 files)/`uv run pytest -q` 91 passed/pre-commit all-files 통과.
- Decided: 프롬프트는 agent/ 패키지에 격리(capability별 프롬프트 격리 규칙, ADK 타입 미사용) — ADK 세션 ID는
  검증된 cooking_session_id, user_id는 토큰 검증 주체만 사용. Gemini 인증은 배포 주입 환경변수
  (GOOGLE_API_KEY 또는 Vertex 3종)를 google-genai가 직접 읽음 — Settings에 중복 보관하지 않음.
- Codex 리뷰(read-only, base dev): high 1·medium 3 → 전부 수용 수정(스트림 실패 전파, 취소 안전 close,
  시작 실패 Runner 정리, 종료 훅 제한). F-001 잔여(ready와 setupComplete 시점 불일치)는 ADK 미노출 한계로
  계약 문서 open question 등록 후 T-008로 보류. 검증 라운드 2회로 수렴, 잔여 회귀 없음 확인.
- Next: T-008 음성 인터랙션 루프(barge-in, ready 시점 보강), T-011 구조화 로깅.

## 2026-07-24T15:46:44+0900 Codex 2차 독립 검증(fresh session) 및 보강

- Done: 사용자 요청으로 새 Codex 세션에서 커밋된 T-007 전체(base dev) 재검증 — high 1·medium 2 발견,
  전부 수용 수정: `_finish_close`의 runner.close 시간 제한, 소유권 이전 전(start 반환 전) 취소 시 세션 정리
  (`_probe_startup_failure` 분리), 프롬프트 데이터 경계([데이터 취급 원칙] 섹션 + 외부 필드 개행·제어문자
  정규화 `_sanitize_field`). 검증 라운드에서 F-001·F-002 확정, F-003 구조 방어 확정.
  ruff/mypy/`uv run pytest -q` 95 passed. changed: adapters/adk_agent_session.py, agent/prompt.py,
  해당 테스트 2종.
- Decided: 모델 행동 평가 시나리오(F-003A, low)는 T-012로 보류 — 현재 단계에서는 이벤트를 폐기하므로
  프롬프트가 실제 모델 행동에 노출되지 않으며, T-008 착수 전 또는 동시 완료를 조건으로 tasks.md Next에 명시.
- Next: T-012(프롬프트 평가 시나리오) → T-008 순서로 진행.
