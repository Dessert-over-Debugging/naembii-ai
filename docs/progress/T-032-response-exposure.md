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

## 2026-08-08T02:31:28+0900 노출 문자열의 생성 주체를 모델로 확정

- Done: Claude Code에도 Langfuse dev/prod MCP를 project-scoped 키로 등록했다(`claude mcp add --scope local`, `~/.claude.json`). 최초 등록 시 prod에 구 키(pk-lf-03fe…, dev 데이터 project)를 복사하는 실수가 있었고 조회 URL의 project ID 불일치로 발견해 신 키로 교체했다. 키 원문은 출력·Git·문서에 남기지 않았다.
- Done: Production trace `28a9e974fa30e874a8b76d212a126e70`의 46개 observation을 Observations API 읽기 전용으로 전수 대조했다(한글 전사는 마스킹). incident generation `f249d41db4c8676c`(10:19:40.500Z)의 usage는 `response_by_modality={"AUDIO":351}`로 응답이 오디오 전용이며, 전사는 provider `output_transcription`에서만 나온다.
- Done: 노출값 `video_position_ms:11230`은 trace 내 어떤 tool output과도 일치하지 않는다(실제 pause 10:19:42.653Z → 17122, 직전 pause 10:16:04 → 31087, seek → 101000/183000). 서버가 만든 적 없는 payload이므로 서버측 문자열 결합으로는 생성 불가능하다.
- Done: 표기 형식도 서버 직렬화와 다르다 — 서버 tool 결과는 따옴표 있는 JSON에 `error_code`/`timer` null 포함, 노출 문자열은 무따옴표·null 필드 탈락·키 순서 상이·`response:<tool>{...}` prefix. 저장소 전체에 해당 prefix를 만드는 코드 없음(`grep -rn "response:" src/` → 없음). 시간상으로도 generation 시작(40.5s)이 실제 pause 실행(42.65s)보다 앞서 모델이 실제 결과 수신 전에 응답 형식을 발화했다.
- Decided: (corrects 2026-08-08T02:02:04+0900 Blocked) 생성 주체는 Gemini Live 모델로 확정한다 — 모델이 FunctionResponse 문법을 흉내 내 fabricated 값(11230)으로 발화했고 provider가 이를 그대로 전사했다. 코드가 문자열을 만든 버그는 아니며, 코드의 책임은 무검증 전사 전달 경계(`adk_agent_session.py:736` `_forward_transcripts`)에 한정된다. 기존 방침대로 hotfix는 turn-aware sanitize guard를 유지한다.
- Next: guard 설계 시 실제 노출 형태(`response:<tool>{`, 무따옴표 key, chunk 분할)를 회귀 케이스로 사용한다. Claude Code 세션 재시작 후 MCP로 동일 observation ID를 재확인한다.

## 2026-08-08T02:48:08+0900 Codex 교차검증 결과와 생성 주체 표현 정정

- Done: Codex MCP 읽기 전용 교차검증 완료(파일 미수정). 핵심 방침 "코드 가드 필수 + 프롬프트 가드 hotfix 보류"에 동의, 세 가지 정정 접수.
- (corrects 2026-08-08T02:31:28+0900) 생성 주체는 "Gemini Live 모델이 발화"가 아니라 "provider `output_transcription` 경로에서 생성"까지만 확정한다. 근거: generation 시작 시각은 서버가 턴을 연 시각이라 chunk 방출 시각 증거가 아니고(`adk_agent_session.py:600`), google-genai SDK가 output transcription은 model turn과 독립·비순서라고 명시하며, 사고 전사 223자(내부 문법 120자+한국어 103자)를 351 AUDIO 토큰(≈14초)에 담기 어렵다는 길이 정황상 전사 계층 삽입 가설이 유력하나 원본 오디오 없이는 미확정.
- (corrects 2026-08-08T02:31:28+0900) `11230`은 "서버가 만든 적 없는 tool payload"는 맞지만 "서버가 본 적 없는 값"은 아니다 — client snapshot(`video_position_ms`)은 attach·`input_audio.started`로 들어오고 Langfuse에는 남지 않으며, 모델에는 초 단위로 축약 전달된다(`prompt.py:124`). 실제 FunctionResponse 복사본이 아니라는 결론만 유지한다.
- Decided: sanitizer는 단순 brace-matching이 아니라 세션별 상태기계(PROBING/PASS/DROPPING + interrupt/turn_complete/close finalize hook)로 설계한다 — 사고 문자열 자체가 `{` 2개·`}` 1개의 미완결 구조라 균형 스캔은 한국어 tail을 삼키거나 무한 보류한다. tool 이름은 escape하고, 중복 판정 기준은 "raw delta 수신"이 아니라 "sanitized delta 방출"로 바꾸며, 전량 차단 시에도 `finished=True`는 보존한다.
- Decided: sanitizer 발동 관측은 원문 재전달 없이 `AgentTranscript` 확장 또는 별도 내부 신호로 `sanitized`/`rule_id`/`dropped_chars`만 내려보낸다. Langfuse adapter에서 재검사하는 방식은 단일 경계를 깬다.
- Next: 후속 후보로 tool 결과 payload 최소화(`client_commands.py:448`의 전체 `client_state` 반환 축소)를 issue #21 범위 밖 별도 태스크로 검토한다.

## 2026-08-08T16:02:51+0900 가드 설계 합의 (사용자 피드백 + Codex 2라운드 토론)

- Done: 사용자 피드백 반영(콜론 숫자:숫자 예외 제거 — 모든 allowlist 밖 문자 즉시 트리거, 프롬프트 변경 안 함, `AgentSettings.transcript_guard_enabled` 추가, 최소 수정 원칙) 후 Codex MCP와 2라운드 설계 토론을 거쳐 합의 도달.
- Decided: allowlist는 명시 코드포인트(U+AC00–D7A3, A-Za-z, 0-9, 공백 4종, `. , ? !`)로 정의하고 `\s`·NFKC 정규화를 쓰지 않는다 — 유니코드 광역 공백·전각·분수 문자가 허용되는 구멍 차단.
- Decided: 턴 전체 버퍼링(Codex 1안)은 기각 — 실시간 자막 폐기와 신규 버퍼·설정이 필요해 최소 수정 원칙에 반한다. 채택안: 즉시 방출 유지 + 트리거 포함 chunk 통째 폐기 + 첫 트리거 전환 순간 빈 `finished=True, sanitized=True`를 정확히 1회 방출(provider finished 미도착 대비) + 같은 턴 후속 전사 전부 무시.
- Decided: Langfuse는 sanitized 수신 시 `_TranscriptBuffer`의 committed·pending을 소급 삭제하고 이후 조각을 무시해 관측 측은 턴 전체 폐기가 성립한다. sanitized boolean은 `transcript_export_enabled=False`여도 안전 운영 metadata로 기록한다. output은 `None`이 된다.
- Decided: 잔여 위험 수용 — 트리거 chunk 이전의 clean chunk는 회수 불가하며, allowlist 문자만으로 구성된 평문/CSV형 표현(예: `response.player.pause,11230`)은 이론상 통과할 수 있다. 관측된 colon/brace 렌더링과 다른 가상 경로로, leakage 모니터링으로 감시한다.
- Decided: guard 상태는 차단 bool 1개(연결별 상수 메모리), 신규 버퍼 설정 불필요. reset은 interrupted/turn_complete에서 `_turn_open` 조건과 무관하게 무조건, finished에서는 유지. `_transcript_delta_seen` 기준은 "실제 방출"로 변경하고 차단 턴 finished는 기존 공식을 우회한다(raw final 재노출 버그 방지).
- Next: 사용자 최종 승인 후 구현 — domain/transcript_guard.py 신설, ports·adk_agent_session·langfuse_observability·config 수정, 합의된 회귀 테스트 작성.

## 2026-08-08T16:32:00+0900 가드 구현 완료·Codex 리뷰 수렴 — 사용자 코드 리뷰 대기

- Done: 합의 설계 그대로 구현했다. 신설 `domain/transcript_guard.py`(명시 코드포인트 allowlist 판정, 잔여 위험 문서화), `ports.py` `AgentTranscript.sanitized: bool = False`, `adk_agent_session.py` `_forward_transcripts` assistant 전용 가드(차단 bool, 전환 시 빈 `finished=True, sanitized=True` 1회 방출, 차단 턴 finished는 기존 공식 우회해 전량 폐기)와 interrupted/turn_complete 무조건 reset(`_turn_open` 게이트 밖), factory에서 `transcript_guard_enabled` 주입, `langfuse_observability.py` `_TranscriptBuffer.discard()`·`_Interaction.transcript_sanitized`·export 조기반환 앞 sanitized 처리·`output=None`+`output_transcript_sanitized` metadata, `config.py` `AgentSettings.transcript_guard_enabled: bool = True`.
- Done: 계약 문서(`docs/contracts/cooking-assistant-websocket-v1.md`)에 서버 전사 가드 동작을 추가했다 — 빈 완료 조각은 기존 계약이 허용하는 값이라 공개 payload 변경 없음.
- Done: 검증 전부 통과 — pre-commit 전체 훅, `ruff format --check`, `ruff check`, `mypy src`, `pytest` 401개. 신규 테스트: 도메인 판정 25(허용/차단, 사용자 요청 케이스 `3:30`·`3-4` 차단과 `3분 30초`·`300ml` 통과 포함, 유출 문자열은 합성 예시만 사용), 어댑터 가드 8(차단 전환, raw final 우회, 단발 finished 차단, 열린 턴 유무별 turn_complete reset, interrupted reset, 가드 비활성화 통과, user 전사 미적용), Langfuse 5(소급 삭제, committed 구간 포함 삭제, 후속 조각 무시, export off에서도 metadata 기록, `discard()` 직접 검증), 수명주기 1(공개 직렬화에 sanitized 필드 부재), 설정 기본값 1.
- Done: Codex MCP 읽기 전용 리뷰 수렴(2라운드). 1라운드 지적 0건 — 차단 finished 우회·reset 배치·barge-in 억제와의 상호작용·공개 계약·경계 격리 모두 이상 없음 확인. 검증 라운드에서 low 2건(F-001 Langfuse 테스트가 discard 실동작을 구분 못 함, F-002 reset 회귀 시 테스트 무한 대기) 접수·수용·수정 후 Codex 확인 완료. 기각·보류 없음.
- Decided: `_transcript_delta_seen`의 "실제 방출 기준"은 가드 검사를 delta_seen 갱신보다 앞에 배치해 자연 충족된다 — 차단된 chunk는 갱신 지점에 도달하지 않는다.
- Next: 사용자 코드 리뷰 → 승인 시 issue #21 참조 commit(작성자 wjm 단독, push는 별도 확인). development 검증 후 Production 승격은 사용자 명시 승인 필요.
- Next: 후속 태스크(범위 밖) — tool 결과 payload 최소화(`client_commands.py` 전체 `client_state` 반환 축소), leakage 모니터링(allowlist 문자만으로 구성된 평문형 유출 감시), Claude Code 세션 재시작 후 langfuse-prod MCP로 동일 observation 재확인.

## 2026-08-08T17:05:00+0900 사용자 코드 리뷰 반영 — Langfuse 소급 삭제 제거

- Decided: (corrects 2026-08-08T16:32:00+0900, 16:02:51+0900 합의 7·8항) 사용자 코드 리뷰 결정으로 Langfuse의 소급 삭제(`_TranscriptBuffer.discard()`)·차단 후 조각 무시(이중 방어)·`output=None` 강제를 모두 제거한다. 근거: sanitized 시점의 버퍼에는 가드를 통과해 이미 클라이언트로 나간 조각만 있어 삭제해도 노출이 줄지 않고, Langfuse는 도구 인자·결과를 그대로 기록하는 승인된 개발자 전용 관측이라 새로운 노출 부류가 아니며, 차단 직전 텍스트는 오탐/유출 판별의 진단 근거다. 가드 경계는 어댑터 한 곳이라는 단일 경계 원칙과도 정합.
- Decided: metadata `output_transcript_sanitized=True`는 유지한다 — dev/prod에서 가드 발동 감시와 오탐 판단(`transcript_guard_enabled` 끄기 결정)의 유일한 신호이며, `transcript_export_enabled=False`에서도 기록된다. 차단된 턴의 output에는 차단 직전까지 실제 전달된 부분 텍스트가 남는다(중단 턴의 output=None 선례와 다른 이유: 부분 텍스트가 사용자가 실제 들은 내용 그대로라 오해 소지 없음).
- Done: `langfuse_observability.py`에서 discard()·이중 방어·output 조건 제거(record_transcript의 sanitized 처리는 표식 세우기만 남기고 빈 완료 신호는 기존 commit("") 경로로 통과), 관련 테스트 2개 삭제·2개 재작성. 어댑터·클라이언트 동작은 변경 없음. ruff·mypy·pytest 399개 전부 통과.

## 2026-08-09 전사 가드 커밋·push 완료 — PR 대기

- Done: 사용자 라인 단위 코드 리뷰 완료(소스 6개 파일 전부, 리뷰 중 사용자 주석 다수 추가). Codex 지적으로 낡은 주석 2개 정정(adk_agent_session.py 소급 삭제 언급, ports.py sanitized=False 의미), 사용자 주석의 100자 초과 2건은 내용 그대로 줄바꿈만 수행.
- Done: 커밋 `e0114fe`(fix: block internal tool response leakage in assistant transcripts)를 `hotfix/response-exposure`에 작성하고 origin에 push했다. 작성자 wjm 단독, 트레일러 없음. 13개 파일 +596/-7 — 소스 6, 테스트 5, 계약 문서 1, 이 진행 로그 1.
- Done: push 직전 최종 검증 — pytest 399개, ruff format/check, mypy, pre-commit 전체 훅 통과.
- Next: `main` 대상 PR 생성(issue #21 참조), 병합 후 development 환경 실왕복 검증(가드 발동은 Langfuse metadata `output_transcript_sanitized`로 확인) → 사용자 명시 승인 후 Production 승격.

## 2026-08-27 저장소 상태 대조 후 완료 처리

- Done: 구현 커밋 `e0114fe`가 PR #24의 merge commit `15f5a04`로 `main`에
  포함됐고, GitHub issue #21은 `COMPLETED`로 종료됐다.
- Done: 2026-08-24 수동 production 승격 workflow run `32737339349`가
  성공했고, 현재 `main`의 `6d8d8d9`를 가리키는 release `v0.1.1`이 생성됐다.
  이 릴리스에는 전사 가드가 포함된다.
- Decided: 구현·병합·issue 종료·production 승격까지 확인돼 T-032를 Done으로
  이동한다. allowlist만으로 잡히지 않는 새로운 유출 형태의 모니터링은 이
  작업을 다시 여는 조건이지 완료를 막는 잔여 구현으로 보지 않는다.
