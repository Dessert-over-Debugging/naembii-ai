# T-032 내부 도구 응답의 사용자 전사 노출 차단

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-08T02:02:04+0900 Production 재현 분석과 hotfix 인계

- Done: [GitHub issue #21](https://github.com/Dessert-over-Debugging/naembii-ai/issues/21)을 작업 정본으로 연결하고, PR #23 병합 뒤 최신 `main`의 `fbcf368`에서 `hotfix/response-exposure`를 생성했다. 코드 수정·원격 push·AWS 변경은 아직 없다.
- Done: Production Langfuse에서 2026-08-07 19:19 KST incident를 확인했다. project `cmsedi3y600hyad0ctbu8rbms`, trace `28a9e974fa30e874a8b76d212a126e70`, assistant generation observation `f249d41db4c8676c`, 대응 tool observation `0931cb582a884cf6`; 원문 전사는 이 문서에 복제하지 않는다.
- Done: assistant 전사에 내부 `response:<tool>{...}` 형태와 `video_position_ms=11230`이 노출됐지만, 같은 trace의 실제 `player.pause` client 결과는 `17122`였다. 단순 client payload 복사가 아니라 provider/ADK FunctionResponse 표현 또는 오래된 상태의 혼입 가능성이 높다.
- Done: Langfuse의 `assistant-response.output`에도 노출값이 저장되어 client UI 포맷 문제만은 아니다. AI 서버가 provider의 `output_transcription.text`를 검증 없이 기록하고 client로 전달하는 경계가 사용자 노출을 허용했다.
- Done: 조사 코드 경로는 `adapters/adk_agent_session.py`의 tool 반환·`_forward_transcripts`, `application/client_commands.py`의 `{status,error_code,client_state}` 반환, `application/connection_lifecycle.py`의 전사 기록·전송, `adapters/langfuse_observability.py`의 generation/tool 기록이다. 현재 `TelemetryConfig(capture_message_content=NO_CONTENT)`라 system prompt·전체 provider event·원본 FunctionResponse envelope는 Langfuse에 남지 않는다.
- Decided: 기존 Codex MCP의 `langfuse_prod` 이름은 실제 Production이 아닌 다른 project(dev/local 데이터)에 연결돼 있으므로 Production 근거로 사용하지 않는다. Langfuse MCP 인증은 account 단위가 아니라 project-scoped이므로 dev/prod를 각각 별도 연결해야 한다.
- Decided: Production 재조회는 일본 리전 `https://jp.cloud.langfuse.com`에서 한다. ECS task definition의 public key와 SSM `/naembii/prod/langfuse-secret-key`를 현재 AWS SSO로 읽어 process memory에서만 Basic Auth로 조합한 뒤 Observations API를 사용하며, key·Authorization header·원문 전사를 셸 출력·Git·문서에 남기지 않는다. 올바른 project-scoped MCP가 새로 연결되면 observation ID로 같은 결과를 대조한다.
- Decided: hotfix의 1차 방어는 prompt-only가 아니라 AI 서버의 untrusted output transcript 경계에 둔다. 프롬프트 변경은 행동 변경·평가 범위가 커서 deterministic guard가 불충분할 때 별도 검토한다.
- Next: provider 전사 chunk가 분할돼도 내부 protocol prefix를 놓치지 않는 turn-aware guard를 설계하고, sanitize 이후의 값만 Langfuse와 client에 전달한다. 정상 한국어 전사·유사 일반 문장 false positive·prefix 분할·중단된 turn을 회귀 테스트한다.
- Next: 최소 대상 테스트 후 `./test`, Ruff format/check, mypy, pre-commit을 통과시키고 Issue #21을 참조해 commit한다. GitHub write는 연결 앱(EunDuk2)을 사용하지 말고 local Git 작성자 `wjm`과 `git push`를 사용한다.
- Next: development에서 실제 Gemini/ADK 왕복과 Langfuse 기록을 확인한 뒤 같은 image digest를 Production으로 승격한다. AWS 배포·Production 변경은 반드시 사용자 명시 승인 후 수행하며 T-020·T-022 범위는 이 hotfix에 섞지 않는다.
- Done: Langfuse UI에서는 `name:=tool:player.pause` 필터를 지우고 [Production observation](https://jp.cloud.langfuse.com/project/cmsedi3y600hyad0ctbu8rbms/traces/28a9e974fa30e874a8b76d212a126e70?observation=f249d41db4c8676c)을 연다. tool 행이 아니라 parent/sibling `assistant-response` generation의 Output이 사용자 노출 근거다.
- Blocked: `NO_CONTENT` 정책 때문에 Gemini가 해당 문자열을 직접 생성했는지, ADK/provider가 FunctionResponse를 output transcription으로 직렬화했는지는 현재 trace만으로 확정할 수 없다. hotfix는 원인 주체와 무관하게 AI 서버 경계에서 노출을 차단해야 한다.

## 2026-08-08T02:02:48+0900 제외 범위 표기 정정

- (corrects 2026-08-08T02:02:04+0900) 마지막 Next의 `T-020·T-022`는 저장소 task ID가 아니라 GitHub issue #20·#22를 뜻한다. 이 hotfix는 [issue #21](https://github.com/Dessert-over-Debugging/naembii-ai/issues/21)만 다룬다.

## 2026-08-08T02:22:15+0900 Langfuse Dev·Prod MCP 인증 정상화

- (corrects 2026-08-08T02:02:04+0900) 사용자가 Langfuse 공식 UI에서 발급한 project-scoped 키로 Codex user config의 `langfuse_dev`와 `langfuse_prod` Authorization header를 각각 등록했다. 키·header 원문은 출력·Git·문서에 남기지 않았다.
- Done: Observations API 읽기 전용 검증에서 `langfuse_dev`는 HTTP 200, project `cms3ajarg006oad0h9wmtgotv`, environment `development`; `langfuse_prod`는 HTTP 200, project `cmsedi3y600hyad0ctbu8rbms`, environment `production`을 반환했다.
- Next: 현재 실행 중인 세션의 MCP tool inventory는 시작 시점 연결을 유지하므로 사용하지 않는다. 새 Codex 세션을 열어 `mcp__langfuse_dev__*`와 `mcp__langfuse_prod__*`가 함께 로드됐는지 확인한 뒤 T-032 조사를 재개한다.
