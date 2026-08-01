# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

- [ ] T-030 현행 Backend JWT 계약으로 AI 인증 최소 정렬 — 새 인증·JWKS·token-introspection API와 DB 변경 없이 `../naembii-be`가 현재 발급하는 HS256 access JWT를 AI가 로컬 검증한다. Backend 계약: 사용자 키 `JWT_SECRET`은 `GUEST`·`MEMBER`, 별도 `ADMIN_SECRET`은 `ADMIN`에 사용하고 키와 role 조합이 어긋난 토큰은 거부한다. access claim은 `sub`(UUID)·`role`·`iat`·`exp`이며 `iss`·`aud`·`token_type`·`kid`는 없고, refresh는 JWT가 아닌 256비트 불투명 토큰(SHA-256 해시만 DB 저장)이다. 최소 구현 범위: `AuthSettings`의 issuer/audience/JWKS/token-type 설정을 환경별 user shared secret으로 교체, `JwksSigningKeyResolver`를 제거하고 HS256만 허용하는 로컬 검증으로 변경, `exp`·`sub`·`iat`·`role` 필수 검증과 UUID 형식·`GUEST|MEMBER` allowlist 적용(`ADMIN` 거부), composition root와 배포 secret 주입 수정. AI에는 Backend와 같은 user `JWT_SECRET`만 주고 `ADMIN_SECRET`은 주지 않는다. 기존 WebSocket 인증·`VerifiedPrincipal`·backend bootstrap 서비스 자격증명·공개 이벤트·Backend API는 변경하지 않는다. Backend 모양의 유효/만료/다른 키/알고리즘 혼동/claim 누락·오형식/ADMIN 거부/토큰 비노출 테스트와 수동 하네스의 HS256 test secret 주입을 함께 갱신한다. 내부 테스트의 다중 Task가 같은 secret을 쓰도록 T-024의 배포 주입 범위도 이 작업과 함께 해소한다. 공유 키를 가진 AI 프로세스가 침해되면 일반 사용자 JWT 서명이 가능하다는 위험은 사용자 결정으로 수용하며, 관리자 키 분리와 30분 access TTL을 현재 완화책으로 둔다 (2026-08-01)

## Next
- [ ] T-025 설정 소유권 정리 — `config.yaml` 제거, 값마다 소유자를 하나로. 근거: `config.yaml`은 이미지에 복사되므로(deploy/Dockerfile) 코드 기본값과 릴리스 주기가 같아 별도 계층이 유연성을 주지 못하고, 지금 fail-closed가 거꾸로임 — 프레임·큐·타임아웃 12개는 이미지가 항상 채워 줘 "필수"가 형식적이고, 정작 보편 기본값이 없어야 할 `max_connections`는 100 fallback으로 fail open. 정리 기준: 이식 가능한 가드레일 → 코드 기본값, 보편 정답 없는 값(자격증명·엔드포인트·모델·environment·max_connections) → 기본값 없는 필수, 환경마다 실제로 다른 값만 → 배포 오버라이드. 파급: config.py 12개 필드, config.yaml 삭제, Dockerfile COPY, config.local.yaml 템플릿 2곳(docs/runbooks/local-run.md·tests/README.md), tests/unit/test_config.py. 코덱스 자문 후 결정 (2026-07-26)
- [ ] T-024 하네스 서명키를 배포 주입(Secrets Manager)으로 전환 — kid 지문화는 완료되어 재시작 자체는 스스로 복구되지만, 키가 여전히 Task 메모리에 있어 Task가 둘 이상이면 한쪽이 발급한 토큰을 다른 쪽이 검증하지 못함. desiredCount를 늘리기 전 선행 필요, adr: docs/adr/0002-internal-test-deployment-on-ecs.md
- [ ] T-028 전사·도구 호출 외부 반출 ADR 작성 — 모듈 `AGENTS.md`가 "결정 배경과 국외 이전·보존 정책은 해당 ADR을 따릅니다"라고 참조하는데 그 문서가 없음. 담아야 할 것: 대화 내용을 외부 관측 도구로 내보내기로 한 결정과 근거, 반출 항목 목록(전사·토큰·도구 인자와 결과·레시피 제목·가명 식별자)과 제외 항목(오디오·토큰·원본 식별자), 보존 기간, 국외 이전(현재 Langfuse 일본 리전), kill switch 운용. 보존 기간과 국외 이전 고지는 제품·법무 결정이라 사용자 확인 필요 (2026-07-29)
- [ ] T-012 에이전트 프롬프트 평가 시나리오 구축(정상·모호·위험 요청, 레시피 텍스트 주입 시도, 도구 실패·클라이언트 명령 실패) — 사용자 결정(2026-07-25)으로 T-008 선행 조건 해제, 사용자가 별도 평가 파이프라인 구축 예정

## Later

- [ ] T-020 발화 시점 문맥 주입의 프롬프트 비용 측정과 정책 결정 — 주입 1회는 약 48자지만 발화마다 대화 이력에 남아 긴 요리 세션에서 입력 토큰이 누적됨. 재검토 대상은 두 가지: ① T-019가 안전을 위해 의도적으로 두지 않은 중복 억제(근거: docs/contracts/cooking-assistant-websocket-v1.md "발화 시점 문맥 주입"), ② 주입 줄에 남길 필드(레시피 메타는 이미 attach 시 시스템 프롬프트로 한 번 들어감). 실제 세션 길이 분포에서 비용을 먼저 측정한 뒤 결정 — 사용자 코드 리뷰 중 제기 (2026-07-26)
- [ ] T-018 끼어들기 이후 "새 응답" 구분용 인과 표식 제안 — 클라이언트가 옛 응답 이벤트를 로컬 근거(id 집합·발화 종료 시점)로만 걸러내고 있어, 지연이 발화 길이를 넘으면 구분 불가. 응답 이벤트에 발화 세대를 싣거나 발화 경계 처리 확인 이벤트를 두는 안을 클라이언트·백엔드와 합의 후 계약 반영 (spec: docs/contracts/cooking-assistant-websocket-v1.md open questions)
- [ ] T-017 준비 단계 전체에서 종료 요청 관측 — T-015가 업스트림 대기 구간을 해결했지만 backend bootstrap 호출 구간(최대 request_timeout_seconds)은 여전히 `assistant.close`·연결 해제를 관측하지 못함. 같은 race 패턴을 bootstrap에도 적용할지 결정
- [ ] T-016 ADK 세션 메모리 성장 대응 — ADK 2.5.0이 입력 오디오를 세션 내내 무제한 리스트에 캐시하고(`flows/llm_flows/audio_cache_manager.py`의 `input_realtime_cache`), `send_content`로 넣는 텍스트도 `append_event`로 세션 이벤트 목록에 계속 쌓임(`base_llm_flow.py`의 live 요청 처리). 후자는 발화마다 약 48자로 오디오·응답 이벤트에 비해 미미하지만 상한이 없다는 성질은 같음. SDK 업그레이드 추적 또는 live 연결 주기적 갱신 정책으로 세션 메모리 상한 확보
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain)
- [ ] T-027 가명화 HMAC 키의 최소 길이 상향 제안 — 지금 하한은 5자이며 실수로 비워 둔 값만 막습니다. 5자 키는 원본↔가명 쌍이 하나만 알려져도 전수 대입으로 복구되고, 키가 복구되면 그 키로 만든 Langfuse의 모든 가명이 함께 되짚힙니다(요리 세션·사용자 식별자). 실사용자 데이터가 들어가기 전에 32자 이상으로 올리거나, 로컬·테스트와 배포 환경을 나눠 배포에만 강한 하한을 두는 안을 검토(선례: 진단 로그의 환경별 분기). 사용자 결정으로 지금은 빈 값 차단만 적용 (2026-07-29)

## Done

- [x] T-029 배포 이미지 빌드 스크립트와 실서비스 이미지 타깃 분리 — Dockerfile을 `production`(서비스만)·`internal-test`(서비스+하네스) 두 stage로 나누고 `deploy/build-image` 하나로 통합, 두 이미지 실빌드 검증(작업 트리에 `.env`가 있는 상태에서 이미지에 안 들어감 확인), 코덱스 2라운드 10건 전건 반영, 350 tests — AWS 자동배포는 사용자 검토 중이라 CI 미착수 — 2026-07-30

- [x] T-026 Langfuse 연결 — 연결별 격리 관측(session=가명 요리 세션/trace=연결/generation=응답 턴), 전사·토큰·도구 호출 기록, 실제 청구 대조로 토큰 회계 정정(2.76배 → 1.13배), 코덱스 8라운드·Copilot 1라운드 전건 반영, PR #16 머지, 326 tests — 전사·도구 반출 ADR은 여전히 없어 모듈 AGENTS.md의 참조가 비어 있음(T-028) — 2026-07-29

- [x] T-011 구조화 로깅 인프라 — core/logging.py(JSON·redaction·안전한 예외 요약·연결 문맥), 종료 진단 문구 16곳, 서드파티 본문 차단, 코덱스 3라운드 전건 반영, 236 tests — 2026-07-27

- [x] T-023 iOS mock 레시피와 하네스 fixture 대조 — 클라이언트 팀 실기기 테스트 통과로 대조가 결과로 확인됨 — 2026-07-27

- [x] T-021 내부 테스트용 컨테이너 이미지·ECS 배포 정의와 하네스 토큰 발급 API — 서울 리전 배포 완료, 토큰 발급→WS 101→assistant.ready→정상 종료 확인(Gemini Live 연결 실증), 코덱스 4라운드 — 실제 음성 왕복은 iOS 대기 — 2026-07-27

- [x] T-019 발화마다 갱신되는 client_context를 모델 대화에 주입 — 발화 경계 안·첫 오디오 직전에 ADK realtime 텍스트로 한 줄 주입(중복 억제 없음, 모델 교체 fail-closed 가드, 렌더 경계의 길이·따옴표 방어), 하네스에 앱 화면 조작 컨트롤을 더해 사용자가 실모델 왕복 확인, 코덱스 설계 2라운드·확인 1라운드 수렴 — 평가 시나리오는 사용자 결정으로 제외되어 AGENTS.md 요건은 여전히 미충족(T-012) — 2026-07-26
- [x] T-009 UI 툴 호출 브리지 — 동기(blocking) 브리지(tool.call 발급→tool.result 상관, 결과·취소·타임아웃 3자 race, 끼어들기 시 대기 명령 취소와 미전송 tool.call 회수, 모델 인자 불신 검증, 프롬프트의 도구 사용 지침), 코덱스 4라운드 수렴·실모델 왕복 검증, PR #13 머지 — 평가 시나리오는 여전히 없어 AGENTS.md 요건 미충족(T-012/T-019에서 해소) — 2026-07-26
- [x] T-015 barge-in 마무리와 ready 시점 보강(중단 응답의 대기 출력 선별 폐기, 하네스 재생 중단 레퍼런스, assistant.ready와 업스트림 준비 정렬, 실모델 검증) — 2026-07-25
- [x] T-008 음성 인터랙션 루프 — 오디오 왕복·활동 신호·턴 이벤트·interaction_id·최소 barge-in, 코덱스 4라운드 수렴 — 2026-07-25
- [x] T-014 웹 로컬 테스트 하네스(스텁 서버+프록시+브라우저 페이지, 프록시 경유 assistant.ready 실검증) — 2026-07-25
- [x] T-013 실시간 전사 이벤트 — Swagger 1.1.0 additive 등록·서버 전사 파이프라인 구현 — 2026-07-24
- [x] T-007 ADK run_live 어댑터·시스템 프롬프트 조립·프로덕션 엔트리포인트 main.py — 2026-07-24
- [x] T-006 SessionRuntime 연결별 bounded 큐·backpressure·태스크 소유권 — 2026-07-23
- [x] T-005 Backend bootstrap 내부 API 클라이언트 어댑터(POST /internal/v1/ai-sessions/bootstrap) — 2026-07-23
- [x] T-004 JWT Access Token 검증 어댑터(JWKS·알고리즘 allowlist·issuer/audience/만료) — 2026-07-23
- [x] T-003 연결 수명주기 유스케이스와 앱 조립(ConnectionHandler 구현·composition root·헬스체크) — 2026-07-23
- [x] T-001 WebSocket v1 쿠킹 어시스턴트 프로토콜 계약 정의 — 2026-07-23
- [x] T-002 에이전트 워크플로 스킬 4종(naembii-tasks/naembii-progress/naembii-docs/codex-review) 구축 — 2026-07-23
