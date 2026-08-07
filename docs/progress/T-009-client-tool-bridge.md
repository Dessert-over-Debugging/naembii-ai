# T-009 UI 툴 호출 브리지

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-25T19:06:19+0900 설계 방향 확정(blocking)·코덱스 사전 리뷰 요청

- Done: 계약(`docs/contracts/cooking-assistant-websocket-v1.md` 318~334행)과 현재
  코드를 다시 읽고, 설치된 ADK 2.5.0 소스로 도구 호출 경로를 확인. 블로킹 도구는
  `handle_function_calls_live`가 `_postprocess_live` 안에서 await되고 그것이
  `_receive_from_model` 안에서 소비되므로(`base_llm_flow.py:894`) 대기 동안 모델
  수신 루프가 멈춤. 논블로킹 경로는 `BaseTool.response_scheduling`을 설정하면
  선언에 `NON_BLOCKING`이 붙고(`base_llm_flow.py:519`) 도구가 백그라운드 태스크로
  실행되며 완료 시 `live_request_queue.send_content()`로 응답이 주입됨
  (`functions.py:916-961`). 브랜치 `feat/client-tool-bridge` 생성, 베이스라인
  확인 — `uv run pytest -q` **147 passed**, ruff·mypy 클린.
- Decided: **블로킹(ADK 기본, `response_scheduling` 미설정) 채택.** 사용자 결정.
  논블로킹은 모델이 호출 시점에 말하고 결과 도착 시 한 번 더 반응하는 구조라
  "재생할게요 → 재생됐어요" 이중 확인이 생기고, 끼어들기 뒤에 옛 명령의 성공
  안내가 튀어나옴. `SILENT`로 막으면 실패를 사용자에게 알릴 수 없음. UI 명령은
  왕복이 짧아 블로킹의 대기 비용이 작다는 판단.
- Decided: 블로킹의 유일한 실질 비용(수신 루프 정지)은 두 장치로 상한을 둠 —
  ① 대기를 `클라이언트 결과 / 취소(끼어들기·종료) / 타임아웃` 3자 race로 구성,
  ② 짧은 타임아웃(기본 3초, typed settings). 정지가 허용 가능한 근거는
  `_send_to_model`이 별도 태스크라 대기 중에도 사용자 activity/오디오가 Provider에
  계속 전달된다는 점이며(중단 신호의 **관측**만 지연됨), 이 전제는 코덱스 검증
  항목에 포함.
- Decided: 끼어들기 시 대기 중 명령을 `CANCELLED`로 마감하고 아직 안 나간
  `tool.call`도 폐기. (T-015에서 "대기 출력 무효화"로 세운 규칙과 같은 방향.)
  `tool.call`에는 interaction 태그를 달지 않음 — 함수 호출이 턴 첫 오디오보다
  먼저 올 수 있어 그 시점 `open_interaction_id`가 None이거나 이전 턴 것일 수 있고,
  잘못 태그하면 멀쩡한 명령이 폐기됨. 대신 `SessionRuntime`의 내부 태그를 불투명
  키로 일반화해 `discard_pending_output`이 태그 집합을 받게 함(런타임은 계속
  프로토콜을 모름 — T-015 F-019 원칙 유지).
- Next: 코덱스 사전 리뷰(read-only, 계획 검증) 판정 → 포트·카탈로그·브리지 순으로
  구현 → 하네스 목업 핸들러 → 실모델로 "블로킹에서 실제로 생성이 멈추는가" 확인.

## 2026-07-25T19:24:00+0900 코덱스 계획 사전 리뷰 1라운드 판정 — 설계 3곳 수정

- Done: 코드 변경 전 계획 리뷰(read-only) 10건 접수(high 3·medium 6·low 1).
  8건 수용, 1건 부분 기각, 1건 사용자 판단으로 이관. 코덱스의 SDK·코드 주장 4개를
  설치 소스로 직접 재확인해 전부 사실임을 확인 — `Schema.from_json_schema`는
  `JSONSchema` 인스턴스만 받음(`types.py:2957`), `response_scheduling`이 없으면
  선언의 behavior는 BLOCKING이 아니라 **미설정**(`base_llm_flow.py:503-520`),
  `yield model_response_event`가 도구 await보다 먼저(`base_llm_flow.py:1238-1245`),
  `step_index`는 wire·domain 모두 연속성 보장 없음(`backend_bootstrap.py:51`).
- Decided: **F-002(high)** 계약이 `tool.call` 앞에 `response.started`를 요구하는데
  현재 어댑터는 첫 오디오에서만 턴을 열어, 도구 전용 턴이 프레이밍 없이 나갈 수
  있었음. 함수 호출 이벤트가 도구 실행보다 먼저 우리 스트림에 도착한다는 점을
  이용해 ① 어댑터가 함수 호출에서도 턴을 열고 ② 브리지는 펌프가 실제로
  `response.started`를 큐에 넣은 뒤에야 `tool.call`을 발행하도록 게이트.
- Decided: **F-003(high)** 끼어들기 1회 스윕으로는 부족 — 취소로 ADK 수신 루프가
  풀린 뒤 버퍼에 있던 옛 턴 함수 호출이 새 `tool.call`을 만들 수 있음. 서버 소유
  발화 세대(generation) 카운터를 두고 발행 직전 재확인, `AgentTurnInterrupted`
  시점에도 재스윕(T-015의 2시점 무효화와 동일 형태).
- Decided: **F-001(high)** `tool.result`는 상관에 성공한 유일한 결과만
  `current_client_context`를 갱신. 미상·중복·지각·취소·타임아웃 결과는 상태를
  바꾸지 않음.
- Decided: **F-005 부분 기각** — 내부 명령 모델 + v1 번역 계층 도입은 거부.
  `connection_lifecycle.py`가 이미 v1 프로토콜 타입 위에 서 있고, 두 번째 전송이
  없는 상태의 선제 추상화는 루트 AGENTS.md 금지 사항. 대신 경계에서 실익이 있는
  부분만 수용 — 어댑터는 `api/v1`을 import하지 않고 카탈로그를 주입받고,
  `agent/`는 모델용 설명 문자열만 보유(전송 독립), 새 `api/v1/tool_catalog.py`가
  v1 인자 모델 스키마와 설명을 합쳐 `ClientCommandSpec`을 만듦. 단일 출처가 되어
  계획에 있던 드리프트 테스트는 불필요해짐.
- Decided: **F-004** "이미 나간 tool.call은 다음 client_context로 교정된다"는 내
  근거가 사실이 아니었음(최신 문맥이 모델에 도달하는 경로 자체가 없음).
  근거를 철회하고 한계를 계약 open question으로 남기며, 문맥 주입은 T-019로 등록.
- Decided: **F-006/F-007/F-008/F-010** 수용 — 종료 시 대기 `tool.call`도 폐기,
  `types.JSONSchema` 래핑과 `behavior=BLOCKING` 명시(서버측 strict 검증은
  `additionalProperties:false`가 변환에서 사라지므로 계속 권위 있음), 단계 검증은
  개수가 아니라 실제 `step_index` 집합 멤버십, 실패 경계 테스트 목록 확장.
  계약 note 수용 — `ToolExecutionSucceeded.error_code`는 required-null 유지.
- Blocked: **F-009** 도구·프롬프트 변경은 AGENTS.md상 평가 시나리오를 요구하는데,
  tasks.md에 T-012를 사용자 소유로 분리한 2026-07-25 결정이 있음. 이 변경에도 같은
  분리가 적용되는지 사용자 확인 필요. 확인 전까지 요건 충족을 주장하지 않음.
- Next: 코덱스 2라운드(수정된 설계 검증) 판정 → 구현 착수.

## 2026-07-25T19:25:03+0900 코덱스 2라운드 판정 — 게이트/에포크 재설계, 잔여 한계 명시

- Done: 수정된 설계에 대한 2라운드 5건(high 1·medium 3·low 1) 판정, 전건 수용.
  지적 근거를 코드로 재확인 — `discard_pending_output`은 무효화 대상과 무관하게
  대기 오디오를 **전부** 버림(`session_runtime.py:177`), `send_event`는 큐 삽입
  직후 `_handoff_to_writer()`에서 양보(`:132`), writer는 큐에서 꺼낸 뒤 전송을
  await(`:276-283`), ADK는 함수 호출 이벤트를 yield한 **뒤에** 도구 태스크를
  생성(`functions.py:684-700`).
- Done: 블로킹 전제의 직접 근거 확보 — 설치된 ADK가
  "Gemini 3.x Live does not emit turn_complete until it receives the tool
  response"라고 명시하고 3.x에서는 tool call을 non-partial로 즉시 yield함
  (`gemini_llm_connection.py:578-595`). 대상 모델에서 부분/중복 재전송이 없다는
  뜻이기도 하나, 다른 모델 대비 함수 호출 id 기준 중복 제거는 넣기로 함.
- Decided: **F-011(high)** 도구 코루틴 진입 시점에 발화 세대를 읽는 것은 늦음.
  어댑터가 함수 호출을 관측한 뒤 ADK가 도구 태스크를 만들기까지의 틈에
  `input_audio.started`가 들어오면, 도구는 **새** 세대를 읽어 재확인을 통과함.
  Provider 중단 신호를 기다리는 것도 불가 — 그 순간 수신 루프가 이 도구를
  기다리며 막혀 있음. 대응: 에포크를 펌프가 출력 스트림 순서로 처리하는 시점에
  확정하고, 미해소 끼어들기 창(barge-in window) 중 등록된 명령은 **발행 없이
  fail-closed**. 창은 `AgentTurnInterrupted` 또는 사용자 발화 종료 이후 도착한
  첫 Provider 턴 출력으로 해제.
- Decided: 위 대응도 **완전한 해결이 아님을 명시**한다. 사용자가 말하기 전에
  생성됐지만 늦게 도착한 함수 호출은 공개·Provider 어느 스트림에도 인과 표식이
  없어 구분 불가 — T-018이 응답 이벤트에 대해 등록한 것과 같은 계열의 한계다.
  계약 문서에 한계로 적고 T-018과 연결하며, "카운터가 이 구멍을 닫았다"고
  주장하지 않는다.
- Decided: **F-012** 게이트는 재사용 가능한 Event가 아니라 **턴별 latch**
  (interaction id + 에포크 보유). 무효화·완료·정리·펌프 실패에서 영구히 닫고,
  `response.started` 삽입과 "여전히 현재 턴" 확인 뒤에만 해제. 대기자는 await
  전에 등록해 `cancel_all()`이 깨울 수 있게 함. 대기는 게이트와 결과를 합쳐
  **하나의 절대 마감**(기본 3초)으로 둔다 — 모델 입장에서 호출 1회의 상한이
  명확하고, 게이트 대기는 정상 경로에서 거의 0이기 때문.
- Decided: **F-013** `discard_pending_output`을 그대로 재사용하면 정상 종료
  경로에서 대기 오디오까지 지워져 flush 의미가 바뀜. 끼어들기 무효화(오디오+태그)와
  태그 전용 제거를 **별도 연산으로 분리**한다.
- Decided: **F-014** 타임아웃 시 pending에서 지우기 전에 그 명령의 태그를 먼저
  폐기한다. 문서의 회수 불가 경계 표현도 "이미 소켓에 쓴 것"이 아니라
  "writer가 큐에서 꺼내 전송 중인 것"으로 정정한다.
- Decided: **F-015** `api/v1/tool_catalog.py`가 `agent/`를 import하지 않도록
  조립 루트에서 v1 스키마와 설명 매핑을 결합하고, 이름 집합 일치만 테스트로 고정.
- Blocked: F-009 재확인 — tasks.md의 2026-07-25 결정은 문언상 **T-008**의 선행
  조건 해제일 뿐이라 T-009까지 면제하는지 불분명. 사용자 확인 대기.
- Next: 사용자 결정(F-009) 후 구현 착수. 순서는 런타임 폐기 연산 분리 →
  포트·카탈로그 → 브리지(latch·에포크) → 어댑터 도구 → 수명주기 배선 → 하네스.

## 2026-07-25T19:33:00+0900 F-009 사용자 결정 — 프롬프트 변경 분리

- Decided: 사용자 결정으로 `prompt.py`의 도구 사용 지침 추가를 T-009에서 제외하고
  T-020으로 분리(`blocked-by: T-012`). T-009는 도구 등록·브리지·계약 배선까지만
  다룬다.
- Note: 이 분리가 AGENTS.md의 평가 요건을 충족시키지는 않는다. 규칙은 "prompt,
  tool, safety-policy 변경"을 함께 묶고 있고, 도구 선언의 설명 문구 자체가
  모델을 유도하는 행동 변경이기 때문이다. 따라서 T-009 완료 시 평가 커버리지가
  **없는 상태**임을 명시하고, 요건 충족을 주장하지 않는다. 모델 유도는 프롬프트
  문장이 아니라 카탈로그의 도구 설명으로만 이루어진다.
- Next: 구현 착수.

## 2026-07-25T20:24:00+0900 구현 완료·코덱스 diff 리뷰 1라운드 판정

- Decided: (corrects 2026-07-25T19:33:00+0900) 사용자가 "도구 호출에 필요한
  프롬프트는 수정해도 됨"으로 결정을 바꿔, 프롬프트의 도구 사용 지침을 T-009에
  포함했습니다. 분리 태스크 T-020은 생성하지 않았고 tasks.md에서도 제거했습니다.
  **평가 시나리오 5종은 여전히 없으므로 AGENTS.md 요건은 미충족 상태**이며, 이
  태스크가 요건을 충족했다고 주장하지 않습니다(T-012에서 해소).
- Done: 구현 완료. 런타임 폐기 연산 분리(`discard_interrupted_output` /
  `discard_tagged_events`), 포트 2종(`ClientCommandSpec`·`ClientCommandExecutor`),
  연결별 브리지(`application/client_commands.py`), 계약 파생 카탈로그
  (`api/v1/tool_catalog.py` + `agent/client_commands.py` 설명, 조립 루트에서 결합),
  어댑터 도구(`ClientCommandTool`, `behavior=BLOCKING` 명시, 함수 호출 관측),
  수명주기 배선, 설정 2종, 프롬프트 [화면 조작 원칙], 하네스 8종 핸들러,
  계약/README/tests README 갱신.
- Done: 회귀 검출력을 프로덕션 코드 되돌리기로 항목별 확인 — 관측 시점 세대 고정,
  response.started 게이트, 끼어들기 창 fail-closed, 태그 전용 폐기의 오디오 보존,
  상관 성공 시에만 문맥 갱신, 함수 호출의 턴 개시, 선언 카탈로그. 7건 전부 해당
  테스트가 실제로 실패함을 확인. 초기 2건은 테스트가 약해 검출하지 못해
  (마커 이벤트 기반 순서 확인, 대기 오디오 보존 단언) 보강한 뒤 재확인.
- Done: 코덱스 diff 리뷰 1라운드 7건(high 0·medium 7) 전건 수용·수정.
  **F-016** 관측 기록이 없거나 축출된 호출을 현재 세대로 가정하던 fail-open을
  제거하고 `UNVERIFIED_CALL_ORIGIN`으로 거부. **F-017** 한도 검사가 게이트 대기
  중인 명령을 세지 않아 초과 가능하던 것을 자리 선점(`_reserved`)으로 수정.
  **F-018** 게이트 통과 뒤 그 응답이 끝나는 순서를 막기 위해 발행 직전 현재
  interaction 재확인. **F-019** 마감 처리의 승자를 대기 목록 제거로 확정하고,
  큐 삽입 "시도" 시점부터 회수 대상으로 표시. **F-020** 취소 경로의 `finally`
  정리 추가. **F-021** 어댑터의 중복 판별 식별자 집합에 상한 부여.
  **F-022/F-023** 문서 정정 — 3초는 서버측 전체 마감이라 클라이언트 몫은 더 짧을
  수 있음, 회수 경계는 "writer가 큐에서 꺼낸 시점", 태스크·진행 기록의 프롬프트
  결정 정정.
  수정 중 자체 결함 2건도 테스트가 잡음 — 끼어들기 때 관측 기록을 지워 인과 근거를
  없앤 것, 마감으로 취소된 future의 `done()`을 "결과 도착"으로 오인한 것.
- Done: 리뷰가 지적한 미커버 경로 6건 테스트 추가(관측 없는 호출, 게이트 대기 중
  한도, 게이트 개방 뒤 응답 종료, 취소 후 자리 반환·회수, 클라이언트 실패 결과
  전달, 어댑터 식별자 상한). 검증: `uv run pytest -q` **189 passed**,
  ruff format/check·mypy(36 files)·pre-commit 전체 클린.
- Next: 코덱스 2라운드 확인 → 실모델 검증(하네스로 "영상 재생해줘"·"타이머") →
  사용자 보고.

## 2026-07-25T20:40:03+0900 코덱스 diff 리뷰 2라운드 — 축출 fail-open 수정, 수렴

- Done: 2라운드는 불변식 5개(발행 순서, 관측 시점 인과, 끼어들기 fail-closed,
  상태 해제, 승자 단일성)를 코드 경로로 확인했고 신규 1건(medium)만 나왔습니다.
  **F-001** 어댑터의 중복 판별 식별자에 개수 축출을 두면, 축출된 식별자가 나중에
  다시 "새 호출"로 통과해 정지됐던 명령이 새 세대로 되살아날 수 있음(축출이
  자격을 복원하는 fail-open). 수정: 축출을 없애고 **턴이 닫힐 때 비우는** 방식으로
  바꿔 상한을 자연스럽게 낮추고, 한 턴에서 상한을 넘기면 비정상 스트림으로 보아
  세션을 실패시킵니다(fail-closed).
- Done: 회귀 검출력 확인 — 축출 방식으로 되돌리면 신규 테스트가 실패하고, 턴 경계
  비우기를 제거해도 실패함을 개별 확인. 검증: `uv run pytest -q` **190 passed**,
  ruff·mypy·pre-commit 클린.
- Decided: 코덱스가 확인해 준 것 — `_reserved` 누수 없음, 전달된 결과를 회수하는
  경로 없음, 마감/결과/취소의 승자가 단일함, `_closing` 단축이 순서 보장을 바꾸지
  않음. 남은 미해결은 계약 문서에 적은 인과 표식 부재(T-018 계열)뿐입니다.
- Next: 실모델 검증(하네스로 UI 명령 왕복) → 사용자 보고 → 커밋.

## 2026-07-25T20:46:13+0900 실모델 검증 — UI 명령 왕복 확인

- Done: 하네스 프록시 + 실제 Gemini(`gemini-3.1-flash-live-preview`)로 세 명령을
  왕복 검증. macOS `say`로 만든 16kHz PCM 발화를 보내고, 목업 플레이어가
  `tool.call`을 실행한 뒤 `tool.result`를 회신하는 일회성 프로브를 사용했습니다
  (스크래치패드에만 두고 저장소에는 남기지 않음).
  · "영상 다시 재생해 줘" → `player.play` → "네, 영상을 다시 재생합니다."
  · "5분 타이머 맞춰 줘" → `timer.start {duration_ms: 300000}` → "5분 타이머
    설정했어요." (분을 밀리초로 정확히 환산)
  · "다음 단계로 넘어가 줘" → `cooking.step.go_to {step_index: 1}` → "2단계인
    고추참치 볶기로 이동했습니다." (0부터 시작하는 내부 번호와 말하기용 번호를
    올바르게 구분)
- Done: 공개 이벤트 순서가 계약대로임을 3턴 연속 확인 —
  `response.started → tool.call → response.audio.started → response.audio.ended
  → response.completed`. 도구 전용 턴이 프레이밍 없이 나가는 경우는 없었습니다.
- Decided: 블로킹 선택의 전제가 실측으로 확인됨. 모델이 **결과를 받은 뒤에만**
  말했고("설정했어요", "이동했습니다" — 과거형 단일 확인), 논블로킹에서 우려한
  "실행할게요 → 실행됐어요" 이중 안내는 나타나지 않았습니다. attach→ready는
  0.36~0.94초, 발화 종료→`tool.call` 도착은 1.40~1.76초였습니다.
- Note: 초기 실행에서 종료 경로에 `SESSION_RUNTIME_FAILED`·`CONNECTION_CLOSE_FAILED`가
  2건 찍혔는데, 원인은 프로브가 `assistant.close` 직후 1.5초 만에 소켓을 닫아
  서버 flush 중 전송이 실패한 것이었습니다. 대기 시간을 늘리자 재현되지 않았고
  (신규 ERROR 0건), 서버 결함이 아니라 검증 클라이언트의 조기 단절입니다.
- Next: 사용자 보고 → 승인 후 커밋. 남은 미해결은 계약 문서 open questions
  4건(실패 error_code 어휘, 성공의 required-null, 3초 상한 실측, 문맥 주입=T-019)과
  평가 시나리오 부재(T-012)입니다.

## 2026-07-26T00:01:37+0900 커밋·PR #13·코덱스 최종 확인 라운드

- Done: 컨벤션(영어+한국어 한 줄, 태스크 ID 없음, 사용자 단독 작성자)에 따라 3개
  커밋으로 정리 — 461aed3(feat: UI 명령을 클라이언트에서 실행하고 결과를 모델에
  반영), f662a54(test: 브리지 테스트와 브라우저 레퍼런스 핸들러), 14180a1(docs:
  툴 호출 계약과 시간 제약·미합의 항목). push 시 pre-push 훅(mypy·pytest) 통과.
  `dev` 대상 PR #13 생성.
- Decided: (corrects 이 파일의 앞선 엔트리들) 리뷰 중 이름을 두 개 바꿨습니다.
  `SessionRuntime.discard_tagged_events` → **`recall_queued_events`**,
  `agent/client_commands.py` → **`agent/command_descriptions.py`**. 앞 엔트리에
  적힌 옛 이름은 이 정정으로 대체합니다. 브리지의 `_generation`도
  `_utterance_generation`으로 바꿔 interaction_id(출력 식별자)와 구분되게 했습니다.
- Done: 커밋 상태로 코덱스 최종 확인 라운드. 정리 변경 5건(이름 2개, 주석 위치
  이동, 줄바꿈, 잘못된 주석 정정)이 런타임 회귀를 만들지 않았음을 확인했고,
  두 호출부에서 `recall_queued_events`의 의미가 맞다는 것도 확인받았습니다.
  신규 3건 — F-001(low) 진행기록의 옛 이름 잔존 → 이 엔트리로 정정,
  F-002(low) 계약 문서와 tasks.md가 문맥 주입 공백을 과장 → 정정(아래),
  F-003(medium) 평가 커버리지 부재 → 기존에 등록된 것과 동일.
- Decided: **F-002 정정** — "`tool.result`에서 받은 진행 상태가 모델에 주입되지
  않는다"는 서술은 사실이 아니었습니다. `ClientCommandBridge._success()`가
  `client_state`로 그 도구의 FunctionResponse에 실어 보냅니다. 실제 공백은
  **`input_audio.started`가 보내는 발화 시점 문맥**이 이후 대화에 주입되지 않는
  것입니다. 계약 문서 open question과 tasks.md T-019 문구를 그렇게 좁혔습니다.
- Blocked: F-003 — 코덱스는 평가 시나리오 부재를 **머지 블로커**로 판정했습니다
  (AGENTS.md가 프롬프트·도구 변경에 5종 시나리오를 요구). 사용자 결정으로 T-012를
  분리해 둔 상태라, 머지 여부는 사용자 판단 사항입니다. 이 태스크가 요건을
  충족했다고 주장하지 않습니다.
- Next: PR #13에 리뷰 내용 공유 → 사용자 머지 판단.
