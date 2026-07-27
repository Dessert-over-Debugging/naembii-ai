# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

- (없음)

## Next
- [ ] T-026 Langfuse 연결(무내용 ADK 추적 내보내기) — `langfuse` 4.14.1과 opentelemetry 1.42.1이 이미 의존성으로 설치돼 있으나 import하는 코드는 0곳. ADK의 `google.adk.telemetry.tracer`가 import 시점에 ProxyTracer라서(실측 확인) 기동 중 Langfuse가 실제 TracerProvider를 설치하면 ADK span이 그대로 흘러감 — 수동 계측 불필요. 콘텐츠는 코드 불변 정책으로 차단: ADK의 `ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS`가 기본 ON이고 Langfuse의 `LANGFUSE_MEDIA_UPLOAD_ENABLED`도 기본 True라, 그냥 붙이면 프롬프트·전사·오디오가 외부로 나감(AGENTS.md 위반). T-011 선행 필요, blocked-by: T-011
- [ ] T-025 설정 소유권 정리 — `config.yaml` 제거, 값마다 소유자를 하나로. 근거: `config.yaml`은 이미지에 복사되므로(deploy/Dockerfile) 코드 기본값과 릴리스 주기가 같아 별도 계층이 유연성을 주지 못하고, 지금 fail-closed가 거꾸로임 — 프레임·큐·타임아웃 12개는 이미지가 항상 채워 줘 "필수"가 형식적이고, 정작 보편 기본값이 없어야 할 `max_connections`는 100 fallback으로 fail open. 정리 기준: 이식 가능한 가드레일 → 코드 기본값, 보편 정답 없는 값(자격증명·엔드포인트·모델·environment·max_connections) → 기본값 없는 필수, 환경마다 실제로 다른 값만 → 배포 오버라이드. 파급: config.py 12개 필드, config.yaml 삭제, Dockerfile COPY, config.local.yaml 템플릿 2곳(docs/runbooks/local-run.md·tests/README.md), tests/unit/test_config.py. 코덱스 자문 후 결정 (2026-07-26)
- [ ] T-024 하네스 서명키를 배포 주입(Secrets Manager)으로 전환 — kid 지문화는 완료되어 재시작 자체는 스스로 복구되지만, 키가 여전히 Task 메모리에 있어 Task가 둘 이상이면 한쪽이 발급한 토큰을 다른 쪽이 검증하지 못함. desiredCount를 늘리기 전 선행 필요, adr: docs/adr/0002-internal-test-deployment-on-ecs.md
- [ ] T-011 구조화 로깅 인프라 — core structlog 셋업(JSON stdout·레벨 설정 연동·redaction 프로세서), 연결 스코프 문맥 바인딩(bind/contextvars)으로 수명주기 `_log` 반복 제거, `_CloseConnection`의 진단 메시지를 redaction 후 로그에 포함. FastAPI+structlog 표준 구성 관례 준수
- [ ] T-012 에이전트 프롬프트 평가 시나리오 구축(정상·모호·위험 요청, 레시피 텍스트 주입 시도, 도구 실패·클라이언트 명령 실패) — 사용자 결정(2026-07-25)으로 T-008 선행 조건 해제, 사용자가 별도 평가 파이프라인 구축 예정

## Later

- [ ] T-020 발화 시점 문맥 주입의 프롬프트 비용 측정과 정책 결정 — 주입 1회는 약 48자지만 발화마다 대화 이력에 남아 긴 요리 세션에서 입력 토큰이 누적됨. 재검토 대상은 두 가지: ① T-019가 안전을 위해 의도적으로 두지 않은 중복 억제(근거: docs/contracts/cooking-assistant-websocket-v1.md "발화 시점 문맥 주입"), ② 주입 줄에 남길 필드(레시피 메타는 이미 attach 시 시스템 프롬프트로 한 번 들어감). 실제 세션 길이 분포에서 비용을 먼저 측정한 뒤 결정 — 사용자 코드 리뷰 중 제기 (2026-07-26)
- [ ] T-018 끼어들기 이후 "새 응답" 구분용 인과 표식 제안 — 클라이언트가 옛 응답 이벤트를 로컬 근거(id 집합·발화 종료 시점)로만 걸러내고 있어, 지연이 발화 길이를 넘으면 구분 불가. 응답 이벤트에 발화 세대를 싣거나 발화 경계 처리 확인 이벤트를 두는 안을 클라이언트·백엔드와 합의 후 계약 반영 (spec: docs/contracts/cooking-assistant-websocket-v1.md open questions)
- [ ] T-017 준비 단계 전체에서 종료 요청 관측 — T-015가 업스트림 대기 구간을 해결했지만 backend bootstrap 호출 구간(최대 request_timeout_seconds)은 여전히 `assistant.close`·연결 해제를 관측하지 못함. 같은 race 패턴을 bootstrap에도 적용할지 결정
- [ ] T-016 ADK 세션 메모리 성장 대응 — ADK 2.5.0이 입력 오디오를 세션 내내 무제한 리스트에 캐시하고(`flows/llm_flows/audio_cache_manager.py`의 `input_realtime_cache`), `send_content`로 넣는 텍스트도 `append_event`로 세션 이벤트 목록에 계속 쌓임(`base_llm_flow.py`의 live 요청 처리). 후자는 발화마다 약 48자로 오디오·응답 이벤트에 비해 미미하지만 상한이 없다는 성질은 같음. SDK 업그레이드 추적 또는 live 연결 주기적 갱신 정책으로 세션 메모리 상한 확보
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain)

## Done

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
