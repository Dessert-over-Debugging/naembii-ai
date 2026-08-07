# T-014 웹 로컬 테스트 하네스(브라우저 마이크→서버 왕복·이벤트 로그)

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-25T02:58:00+0900 하네스 구현·端-to-端 스모크 완료

- Done: tests/manual/harness_server.py(FastAPI 스텁 서버 — 메모리 생성 RS256 키의
  JWKS(/jwks.json)·토큰 발행, 백엔드 bootstrap 계약(camelCase) 스텁, 브라우저가
  헤더를 못 넣는 제약을 대신하는 Authorization 부착 WS 프록시 /proxy) +
  tests/manual/harness.html(push-to-talk 마이크 16kHz PCM 캡처(AudioWorklet),
  24kHz 재생 큐, 사용자/AI 전사 패널, 타임스탬프 이벤트 로그).
  검증: 하네스 단독 스모크(jwks·bootstrap·페이지 200) 및 프록시 경유 端-to-端 —
  AI 서버를 env로 하네스에 연결(NAEMBII_AI_AUTH__*·BACKEND__BASE_URL)한 상태에서
  session.attach → `session.attached` → `assistant.ready` 실수신
  (Gemini Live 실연결, model=gemini-3.1-flash-live-preview). ruff format/check 클린,
  pytest 124 passed(수동 도구라 자동 테스트 비대상).
- Decided: 서명 키는 시작 시 메모리 생성·비영속(비밀 커밋 금지 규칙 준수).
  하네스는 개발 보조 도구로 프로덕션 엔드포인트 사용 금지를 런북에 명시.
- Next: 브라우저에서 실음성 왕복 확인은 사용자 수동 절차(runbook "Browser voice
  harness" 섹션).
