# Tasks

작업 상태의 단일 진실 공급원. 상태 변경은 이 파일에서만 한다.
실행 이력과 증거는 docs/progress/T-NNN-*.md, 결정 기록은 docs/adr/.

## Now

## Next

- [ ] T-050 배포 Live 모델 이행 — `gemini-3.1-flash-live-preview`가 2026-11-17에 종료되어 대체 모델 `gemini-3.8-live`로 옮겨야 함(Google Gemini API deprecations 페이지, 2026-10-26 확인), 3.8은 함수 호출 기본값이 NON_BLOCKING이라 이 저장소의 BLOCKING 명시 유지 확인, 대기 전환(ADR-0008)을 포함한 실모델 평가를 이행 모델에서 다시 실행, adr: docs/adr/0008-silent-standby-client-command.md (2026-10-27)

- [ ] T-047 AI 운영 자동 확장 1~5개와 음성 연결 종료 보호 — 운영 반영·455 tests·실제 2→1 자동 축소 검증 완료(dev:16/prod:8), 소스는 main 병합(PR #48), 2026-10-27부터 운영은 이 소스의 main 빌드(`naembii-ai-prod:10`)로 돌며 보호 확인·연결 수 보고 정상, 독립 MCP 검토 미실행(도구 미연결), progress: [docs/progress/T-047-ai-autoscaling.md](progress/T-047-ai-autoscaling.md)

- [ ] T-040 프롬프트 변경 후 동시 사용자 스트레스 테스트 — 30명 단기 부하는 통과했으나 60초 간격 동일 음성 장기 부하에서 30명 전원과 1명 대조군 모두 Gemini Provider `1008` → Client `1011` 종료를 재현해 ECS 동시성은 필수 원인에서 제외, periodic-audio 실행기 보강 완료, Vertex AI 경로 A/B 또는 tool.call 없는 음성 대조와 Backend 신규 사용자 session start MySQL lock 경합 해소 대기, blocked-by: T-039(해소), issue: [GitHub #38](https://github.com/Dessert-over-Debugging/naembii-ai/issues/38), progress: [docs/progress/T-040-concurrent-load-test.md](progress/T-040-concurrent-load-test.md)

## Later

- [ ] T-025 설정 소유권 정리 — `config.yaml` 제거, 값마다 소유자를 하나로. 근거: `config.yaml`은 이미지에 복사되므로(deploy/Dockerfile) 코드 기본값과 릴리스 주기가 같아 별도 계층이 유연성을 주지 못하고, 지금 fail-closed가 거꾸로임 — 프레임·큐·타임아웃 12개는 이미지가 항상 채워 줘 "필수"가 형식적이고, 정작 보편 기본값이 없어야 할 `max_connections`는 100 fallback으로 fail open. 정리 기준: 이식 가능한 가드레일 → 코드 기본값, 보편 정답 없는 값(자격증명·엔드포인트·모델·environment·max_connections) → 기본값 없는 필수, 환경마다 실제로 다른 값만 → 배포 오버라이드. 파급: config.py 12개 필드, config.yaml 삭제, Dockerfile COPY, config.local.yaml 템플릿 2곳(docs/runbooks/local-run.md·tests/README.md), tests/unit/test_config.py. 코덱스 자문 후 결정 (2026-07-26)
- [ ] T-028 전사·도구 호출 외부 반출 ADR 작성 — 모듈 `AGENTS.md`가 "결정 배경과 국외 이전·보존 정책은 해당 ADR을 따릅니다"라고 참조하는데 그 문서가 없음. 담아야 할 것: 대화 내용을 외부 관측 도구로 내보내기로 한 결정과 근거, 반출 항목 목록(전사·토큰·도구 인자와 결과·레시피 제목·가명 식별자)과 제외 항목(오디오·토큰·원본 식별자), 보존 기간, 국외 이전(현재 Langfuse 일본 리전), kill switch 운용, 그리고 사용자에게 전달되지 않은 중단 응답 콘텐츠도 반출 범위에 포함한다는 결정(사용자 결정 2026-08-29, T-038·issue #31, 모듈 `AGENTS.md`에 반영됨). 보존 기간과 국외 이전 고지는 제품·법무 결정이라 사용자 확인 필요 (2026-07-29)
- [ ] T-012 에이전트 프롬프트 평가 시나리오 구축(정상·모호·위험 요청, 레시피 텍스트 주입 시도, 도구 실패·클라이언트 명령 실패) — 사용자 결정(2026-07-25)으로 T-008 선행 조건 해제, 사용자가 별도 평가 파이프라인 구축 예정. T-039에 필요한 범위는 해당 작업에서 먼저 검증하고, 이 항목은 전체 평가 체계로 유지
- [ ] T-017 준비 단계 전체에서 종료 요청 관측 — T-015가 업스트림 대기 구간을 해결했지만 backend bootstrap 호출 구간(최대 request_timeout_seconds)은 여전히 `assistant.close`·연결 해제를 관측하지 못함. 같은 race 패턴을 bootstrap에도 적용할지 결정
- [ ] T-016 ADK 세션 메모리 성장 대응 — ADK 2.5.0이 입력 오디오를 세션 내내 무제한 리스트에 캐시하고(`flows/llm_flows/audio_cache_manager.py`의 `input_realtime_cache`), `send_content`로 넣는 텍스트도 `append_event`로 세션 이벤트 목록에 계속 쌓임(`base_llm_flow.py`의 live 요청 처리). 후자는 발화마다 약 48자로 오디오·응답 이벤트에 비해 미미하지만 상한이 없다는 성질은 같음. SDK 업그레이드 추적 또는 live 연결 주기적 갱신 정책으로 세션 메모리 상한 확보, issue: [GitHub #12](https://github.com/Dessert-over-Debugging/naembii-ai/issues/12)
- [ ] T-010 종료 경로 완성(assistant.close·SIGTERM drain) — issue: [GitHub #5](https://github.com/Dessert-over-Debugging/naembii-ai/issues/5)
- [ ] T-042 영상 seek 후 요리 단계 동기화 협의 — player state 소유자인 클라이언트와 타임라인·단계 매핑 및 책임을 합의한 뒤 계약화, issue: [GitHub #20](https://github.com/Dessert-over-Debugging/naembii-ai/issues/20)
- [ ] T-043 prod 이미지 ECR 취약점 재검토 — 실제 승격 대상 digest의 최신 스캔·도달 가능성·기반 이미지 대응을 검증, issue: [GitHub #19](https://github.com/Dessert-over-Debugging/naembii-ai/issues/19)
- [ ] T-045 계약 생성기·드리프트 게이트 견고화 — PR #39 교차 리뷰에서 수용·유예한 항목: `discriminator`라는 이름의 dict 키를 위치 불문 삭제하는 `_rewrite_definition_references` 수정(현재 tool.call·tool.result 유니온의 태그 정보가 스펙에서 빠짐), messages 딕셔너리의 이벤트 키 중복 시 조용한 덮어쓰기 가드, 오디오 포맷·제목의 모델 파생 전환, 수기 작성된 인증·호스트·close 코드 서술의 원본 교차 검증(테스트 또는 pre-commit 범위 확대), `x-*` 의미론 계약 테스트 추가, CI의 드리프트 검사 3중 중복 제거와 npm 캐시·CLI 버전 리터럴 단일화, `/v1/ai/realtime` 하드코딩 사본 정리(deploy/ecs/task-definition.json·tests 2곳) (2026-08-27)
- [ ] T-049 iOS·Android 앱의 `assistant.standby` 처리 — 앱이 이 tool.call을 받으면 바로 `SUCCEEDED`를 회신하고 재생을 비운 뒤 호출어 대기로 전환, 앱 저장소 작업이며 사용자 결정(2026-10-26)으로 나중에. 그때까지 구버전 앱은 `UNSUPPORTED_COMMAND`를 회신하고, 서버는 그 응답을 내보내지 않으며, 앱은 기존 follow-up 창이 끝나면 대기로 돌아감, spec: docs/contracts/cooking-assistant-websocket-v1.md, adr: docs/adr/0008-silent-standby-client-command.md (2026-10-27)
- [ ] T-051 배포 문서의 기존 불일치 정리 — 2026-10-27 배포 기록 점검에서 찾은, 이번 변경과 무관한 항목: 연결 상한이 2026-08-29 `naembii-ai-prod:5`부터 50인데 deploy/README §6은 30이고 변경 기록이 없음(변경 이유 사용자 확인 필요), internal-test 전용 ALB가 삭제됐는데 시점 기록이 없음(§2·§7), tests/README의 `client_context` 모델 반영이 T-019로 구현됐는데 '부분 구현'으로 남음, build-and-deploy 워크플로 주석의 'AI dev를 없앴다' 표현(워크플로 파일 변경은 운영 배포를 일으키므로 다음 이미지 변경과 함께), progress: [docs/progress/T-041-retire-dev-deploy-main.md](progress/T-041-retire-dev-deploy-main.md) (2026-10-27)

## Done

- [x] T-048 호출어 대기 전환 도구 `assistant.standby`와 서버 무음 — 모델이 대화를 마치려는 뜻을 판단해 호출하고, 서버는 발행 순간부터 결과와 무관하게 그 응답과 다음 발화 전까지 음성·자막을 보내지 않음, WebSocket 계약 1.2.0·ADR-0008, 477 tests·실제 Gemini 10개 시나리오 통과·독립 리뷰 반영, PR #48 main 병합 후 main 빌드 `d14984d`를 `naembii-ai-prod:10`으로 운영 배포, iOS·Android 처리는 T-049로 분리, `gemini-3.8-live` 이행 재평가는 T-050, progress: [docs/progress/T-048-assistant-standby.md](progress/T-048-assistant-standby.md) — 2026-10-27

- [x] T-041 AI dev 중지와 main 머지 시 prod 자동 배포 — 사용자 결정(2026-10-26)으로 dev 서버 자동 배포안 대신 AI dev 서비스를 desired 0으로 중지(리소스 유지)하고 main 머지를 곧바로 prod 배포로 전환, 워크플로·ADR-0009(ADR-0004 대체)·문서 반영, prod CI 사용자에 task role PassRole과 등록 시 태그 권한 추가, 첫 자동 배포(`naembii-ai-prod:9`)의 태그 누락 실패를 워크플로 수정(PR #49)으로 고친 뒤 `d14984d`가 `naembii-ai-prod:10`으로 자동 배포·검증됨, issue: [GitHub #36](https://github.com/Dessert-over-Debugging/naembii-ai/issues/36)(제목·범위 갱신과 종료는 GitHub 쓰기 승인 대기), progress: [docs/progress/T-041-retire-dev-deploy-main.md](progress/T-041-retire-dev-deploy-main.md) — 2026-10-27

- [x] T-046 Sulafat 음성 전환·뽀글이 대화 범위 완화와 dev/prod 배포 — 자기소개·기능 설명·인사·가벼운 잡담 허용, 조리 안전·명령 성공 확인 유지, 전체 437 tests·CI와 실제 Gemini 15개 시나리오·dev 음성/타이머 왕복 통과, PR #46 main 병합과 동일 digest의 prod `v0.2.1` 승격 완료, progress: [docs/progress/T-046-sulafat-conversation.md](progress/T-046-sulafat-conversation.md) — 2026-10-13

- [x] T-038 중단 응답의 Langfuse 전사 기록 — export 활성 시 중단된 응답도 그때까지 받은 안전한 assistant 전사를 `output`으로 generation 종료에 기록(빈 전사·kill switch 비활성 시 미반출), 중단 사실은 기존 `outcome`·`status_message`가 이미 담으므로 파생 표식은 두지 않음(초안의 `output_transcript_partial`은 사용자·Codex 리뷰에서 `outcome`+`output` 존재로 완전히 파생되고 Provider 완료 후 무효화 경로에서는 "partial"이 거짓임을 확인해 제거), `output` 계산을 `update` 인자로 되돌려 실패 시에도 `finally`가 span을 닫는 불변식 복구(실패 주입 0→1 span), truncation·sanitized 표식이 중단과 독립임을 두 결말로 회귀 고정, Codex 교차검증 low 4건 전부 수용, 전체 430 tests·format·lint·type 통과, [PR #44](https://github.com/Dessert-over-Debugging/naembii-ai/pull/44)에 포함되어 dev 병합 시 유효, issue: [GitHub #31](https://github.com/Dessert-over-Debugging/naembii-ai/issues/31), progress: [docs/progress/T-038-langfuse-partial-transcript.md](progress/T-038-langfuse-partial-transcript.md) — 2026-08-29
- [x] T-037 `player.seek` 영상 범위 가드 — 발행 전 거절 가드로 상한 검사 추가(초과 시 모델 전용 `SEEK_POSITION_OUT_OF_RANGE`, 공개 payload 변경 없음), 상한은 backend 단계 `videoEndMs` 최댓값(팀 확인에 따라 모든 단계 필수로 강화, 누락 시 bootstrap fail-closed), 계약 문서 2곳 갱신(websocket-v1 상한 규칙·클라이언트 clamp 책임, backend-internal-api 필수 필드), Codex 교차검증 2라운드 수렴·사용자 직접 리뷰 승인, [PR #41](https://github.com/Dessert-over-Debugging/naembii-ai/pull/41) dev 병합으로 완료(이 항목은 그 PR에 포함되어 병합 시점에 유효), [GitHub #32](https://github.com/Dessert-over-Debugging/naembii-ai/issues/32)는 병합 후 종료, progress: [docs/progress/T-037-player-seek-range.md](progress/T-037-player-seek-range.md) — 2026-08-28
- [x] T-039 호출어 `뽀글아` 프롬프트·전사 안정화 — 프롬프트에 호출어 정체성·오전사 허용·응답 최소화·전역 요리 주제 잠금 반영(Codex 교차검증 2라운드 수렴), 음성 Kore 고정, 실전사 검증으로 프롬프트 한계 확정 후 호출어 오디오 클라이언트 절단 결정·인계, PR #40 dev 병합, [GitHub #37](https://github.com/Dessert-over-Debugging/naembii-ai/issues/37) 완료 종료, progress: [docs/progress/T-039-wake-word-prompt.md](progress/T-039-wake-word-prompt.md) — 2026-08-28

- [x] T-036 코드 기반 API 명세 생성·공개 — Pydantic→AsyncAPI 3.1.0 생성기·pre-commit/CI 드리프트 게이트·프로덕션 HTTP 문서 비활성화 구현(1.1.0 재기준선), 교차 리뷰 합의 반영 후 PR #39 dev 병합, SwaggerHub·SwaggerHub MCP 영구 폐기, [GitHub #33](https://github.com/Dessert-over-Debugging/naembii-ai/issues/33) 사용자 결정으로 종료 — 공개 링크는 다음 dev→main 반영 시 활성화되고 prod 문서 라우트 검증은 승격 절차에서 확인, progress: [docs/progress/T-036-api-contract-generation.md](progress/T-036-api-contract-generation.md) — 2026-08-27

- [x] T-044 커밋·PR task/progress 동기화 규칙 구축 — 저장소 스킬과 root 규칙, ADR-0005를 추가하고 현재 로드맵·GitHub 이슈를 양방향 동기화, progress: [docs/progress/T-044-change-synchronization.md](progress/T-044-change-synchronization.md) — 2026-08-27

- [x] T-035 요리 세션 ID를 UUID에서 문자열로 전환 — 3개 경계 타입·하네스·계약 문서를 Backend PK Long 마이그레이션에 맞게 수정, PR #34 dev 병합 후 PR #35 main 병합, `v0.1.1` production 승격 완료, progress: [docs/progress/T-035-cooking-session-id-string.md](progress/T-035-cooking-session-id-string.md) — 2026-08-27

- [x] T-034 음성 타이머 상한을 99분 59초로 정정 — [PR #30](https://github.com/Dessert-over-Debugging/naembii-ai/pull/30) main 머지(2026-08-10), progress: [docs/progress/T-034-timer-cap-99m59s.md](progress/T-034-timer-cap-99m59s.md) — 2026-08-24

- [x] T-032 내부 도구 응답의 사용자 전사 노출 차단 — assistant 전사 가드와 Langfuse 발동 표식 구현·회귀 테스트, [GitHub #21](https://github.com/Dessert-over-Debugging/naembii-ai/issues/21) 완료 종료, PR #24 main 병합 후 `v0.1.1` production 승격 완료, progress: [docs/progress/T-032-response-exposure.md](progress/T-032-response-exposure.md) — 2026-08-27

- [x] T-031 dev·prod CI/CD 경계 설계 및 구축 — trunk-keyed 단일 빌드·digest 승격 설계(코덱스 자문 수렴, adr: docs/adr/0004-trunk-keyed-dev-rollout.md), PR·push CI 검증 + main 머지 시 빌드·ECR(+스캔)·dev 자동 롤아웃 + prod 승격 workflow_dispatch(태그·릴리스 자동 생성) 구축, 샌드박스 SCP의 STS 차단으로 OIDC 대신 dev·prod 분리 IAM 사용자 2명+Secrets 인증, 파이프라인 3회 실전 성공(빌드 2분45초·롤아웃 3분30초), PR #26·#27·#28·#29 — 첫 prod 승격은 운영 행위로 T-032에 이관 — 2026-08-10

- [x] T-033 음성 타이머 24시간 상한 초과 생성 차단 — 브리지 단일 강제(전용 실패 코드 `TIMER_DURATION_EXCEEDED`, 정확히 24시간은 허용), timer.start 도구 설명 상한 안내, 계약 문서 병기, 회귀 테스트 포함 400 tests, 코덱스 리뷰 1라운드·쟁점 4건 토론 수렴, [PR #25](https://github.com/Dessert-over-Debugging/naembii-ai/pull/25) main 머지로 [#22](https://github.com/Dessert-over-Debugging/naembii-ai/issues/22) 종결 — 평가 시나리오는 T-012 소유로 미충족 유지 — 2026-08-09

- [x] T-030 현행 Backend JWT 계약으로 AI 인증 최소 정렬 — HS256 공유 비밀 로컬 검증(exp·sub·iat·role 필수, sub UUID, GUEST|MEMBER만 허용), JWKS 제거, jwt_secret 32자 하한·clock-skew leeway, adr: docs/adr/0003-hs256-local-token-verification.md, 자체 리뷰 8건·코덱스 1라운드+검증 수렴, 362 tests — 2026-08-01

- [x] T-024 하네스 서명키를 배포 주입(Secrets Manager)으로 전환 — T-030에서 HS256 공유 비밀(`user-jwt-secret`)을 두 컨테이너에 주입하는 방식으로 해소, 다중 Task·재시작에도 토큰 유효 — 2026-08-01

- [x] T-029 배포 이미지 빌드 스크립트와 실서비스 이미지 타깃 분리 — Dockerfile을 `production`(서비스만)·`internal-test`(서비스+하네스) 두 stage로 나누고 `deploy/build-image` 하나로 통합, 두 이미지 실빌드 검증(작업 트리에 `.env`가 있는 상태에서 이미지에 안 들어감 확인), 코덱스 2라운드 10건 전건 반영, 350 tests — AWS 자동배포는 사용자 검토 중이라 CI 미착수 — 2026-07-30

- [x] T-026 Langfuse 연결 — 연결별 격리 관측(session=가명 요리 세션/trace=연결/generation=응답 턴), 전사·토큰·도구 호출 기록, 실제 청구 대조로 토큰 회계 정정(2.76배 → 1.13배), 코덱스 8라운드·Copilot 1라운드 전건 반영, PR #16 머지, 326 tests — 전사·도구 반출 ADR은 여전히 없어 모듈 AGENTS.md의 참조가 비어 있음(T-028) — 2026-07-29

- [x] T-011 구조화 로깅 인프라 — core/logging.py(JSON·redaction·안전한 예외 요약·연결 문맥), 종료 진단 문구 16곳, 서드파티 본문 차단, 코덱스 3라운드 전건 반영, 236 tests — 2026-07-27

- [x] T-023 iOS mock 레시피와 하네스 fixture 대조 — 클라이언트 팀 실기기 테스트 통과로 대조가 결과로 확인됨 — 2026-07-27

- [x] T-021 내부 테스트용 컨테이너 이미지·ECS 배포 정의와 하네스 토큰 발급 API — 서울 리전 배포 완료, 토큰 발급→WS 101→assistant.ready→정상 종료 확인(Gemini Live 연결 실증), 코덱스 4라운드 — 실제 음성 왕복은 iOS 대기 — 2026-07-27

- [x] T-019 발화마다 갱신되는 client_context를 모델 대화에 주입 — 발화 경계 안·첫 오디오 직전에 ADK realtime 텍스트로 한 줄 주입(중복 억제 없음, 모델 교체 fail-closed 가드, 렌더 경계의 길이·따옴표 방어), 하네스에 앱 화면 조작 컨트롤을 더해 사용자가 실모델 왕복 확인, 코덱스 설계 2라운드·확인 1라운드 수렴 — 평가 시나리오는 사용자 결정으로 제외되어 AGENTS.md 요건은 여전히 미충족(T-012) — 2026-07-26
- [x] T-009 UI 툴 호출 브리지 — 동기(blocking) 브리지(tool.call 발급→tool.result 상관, 결과·취소·타임아웃 3자 race, 끼어들기 시 대기 명령 취소와 미전송 tool.call 회수, 모델 인자 불신 검증, 프롬프트의 도구 사용 지침), 코덱스 4라운드 수렴·실모델 왕복 검증, PR #13 머지 — 평가 시나리오는 여전히 없어 AGENTS.md 요건 미충족(T-012/T-019에서 해소) — 2026-07-26
- [x] T-015 barge-in 마무리와 ready 시점 보강(중단 응답의 대기 출력 선별 폐기, 하네스 재생 중단 레퍼런스, assistant.ready와 업스트림 준비 정렬, 실모델 검증) — 2026-07-25
