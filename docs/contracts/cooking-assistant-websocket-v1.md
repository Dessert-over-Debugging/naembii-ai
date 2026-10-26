# Cooking Assistant WebSocket v1 정상 흐름

이 문서는 Phase 1의 정상 동작을 기준으로 제품 요리 세션 생성부터 요리비서
WebSocket 종료까지의 흐름을 설명합니다. 공개 이벤트의 필드와 오디오 형식은
[저장소 AsyncAPI](../specs/cooking-assistant-websocket-v1.asyncapi.yaml)가
기준이며, 이 문서는 이벤트 순서와 생명주기 의미를 보완합니다. 클라이언트
공유용 안정 링크는
[GitHub main 명세](https://github.com/Dessert-over-Debugging/naembii-ai/blob/main/docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml)입니다.

- Authoritative source: Pydantic `ClientTextEvent`·`ServerTextEvent` union과 공개
  경로·오디오·close code 코드 상수
- Generated artifact: `docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml`
  (AsyncAPI 3.1.0, API version 1.2.0)
- Last verified: 2026-10-26, `assistant.standby`를 더한 코드 생성 결과와 생성 drift 검사
  (공식 AsyncAPI CLI 검증은 CI가 수행)
- Publication: GitHub `main`의 생성 AsyncAPI가 공개 협업 링크입니다. 과거
  SwaggerHub `asm-308/naembii-cooking-assistant-realtime` 등록은 무료 플랜 종료 후
  접근할 수 없어 폐기했으며, 앞으로 SwaggerHub와 SwaggerHub MCP를 사용하지 않습니다.
- 버전 운영: 이번 코드 생성 재기준선은 1.1.0입니다. 폐기된 SwaggerHub 1.0.0
  등록본과 내용이 다르므로(세션 ID 제약 완화, 종료 코드·런타임 의미 공개) 같은
  버전 번호를 재사용하지 않고 minor를 올려 클라이언트가 재비교하도록 신호를
  줍니다. 이후 설명 정정·호환 완화는 patch, 호환 추가는 minor, 하위 호환을
  깨는 변경은 새 major와 WebSocket API 버전으로 관리합니다. 1.2.0은 인자 없는
  `assistant.standby` 명령을 더한 호환 추가입니다(아래 "호출어 대기 전환").

## 실시간 전사 이벤트

기존 이벤트를 바꾸지 않는 서버→클라이언트 전사 이벤트 두 개입니다.
전사를 렌더링하지 않는 클라이언트는 무시해도 됩니다.

- `input_audio.transcript` — 사용자 발화의 실시간 전사.
- `response.transcript` — AI 음성 응답의 실시간 전사.
- payload는 두 이벤트 모두 `{text: string, finished: boolean}`이며, text는
  도착 순서대로 이어 붙이는 조각이고 `finished=true`는 현재 구간의 완료를
  뜻합니다(이때 text가 비어 있을 수 있음).
- binary audio와 동일하게 공개 interaction 식별자를 싣지 않으며, 단일 활성
  interaction에 순서로 연관됩니다.
- `assistant.closed`는 서버 텍스트 이벤트의 종단이며, 종료 중 도착한 마지막
  전사까지 `assistant.closed` 이전에 전달됩니다.
- 전사 텍스트는 민감정보로 취급합니다. 서버는 전사를 로그·영속 저장하지
  않고 연결로 전달만 합니다.
- 서버 전사 가드(2026-08-08 서버 구현, 공개 계약 변경 없음): 내부 도구
  응답이 `response.transcript`로 흘러나오는 유출을 막기 위해, 서버는
  어시스턴트 전사 조각을 허용 문자셋(한글 음절·영문·숫자·공백·`. , ? !`)으로
  검사합니다. 허용 밖 문자가 보이면 그 조각부터 해당 응답 턴이 끝날 때까지
  전사를 전달하지 않고, 차단 시점에 `{text: "", finished: true}` 조각
  하나로 현재 구간을 닫습니다. 빈 완료 조각은 기존 계약이 이미 허용하는
  값이라 payload 필드는 바뀌지 않으며, 오디오와 다른 이벤트는 영향을 받지
  않습니다. `input_audio.transcript`(사용자 발화)는 검사하지 않습니다.
- 계약 반영 상태: 두 이벤트와 payload가 코드에서 생성되는 저장소 AsyncAPI
  명세에 포함됩니다. 클라이언트 팀 공유는 아직 필요합니다. (상태: 공유 대기)

## 응답 프레이밍과 발화 입력 규칙 (T-008 서버 구현)

음성 루프 구현이 보장하는 이벤트 순서와 입력 검증 규칙입니다. 이벤트 자체는
생성 AsyncAPI에 있으며, 여기서는 순서·상태 의미를 보완합니다.

서버→클라이언트 응답 프레이밍(하나의 interaction):

1. `response.started` — 새 `interaction_id` 발급. 모델 출력이 시작될 때만
   전송하며, 출력 없는 빈 턴은 어떤 이벤트도 만들지 않습니다.
2. `response.audio.started` — 첫 binary audio 직전에 한 번.
3. binary PCM chunk 반복 — Provider 조각이 프레임 상한보다 크면 서버가
   나눠 보냅니다. `response.transcript` 조각이 사이에 끼어 도착할 수
   있습니다.
4. `response.audio.ended` — 오디오가 전송된 턴에만.
5. `response.completed` — 정상 완료된 턴에만. 중단(barge-in)된 턴은
   4·5를 보내지 않습니다(아래 Barge-in 계약).

클라이언트→서버 발화 입력 규칙(클라이언트 VAD):

- 오디오 binary chunk는 `input_audio.started` 이후 `input_audio.ended`
  이전에만 허용됩니다. 순서 위반(시작 없는 오디오·중복 시작·시작 없는
  종료)은 close 1008(`PROTOCOL_VIOLATION`)로 종료합니다.
- 한 발화의 누적 오디오는 서버 설정 `max_utterance_bytes`(기본 1MiB,
  16kHz 기준 약 32초)를 넘을 수 없으며 초과 시 close 1009
  (`INPUT_LIMIT_EXCEEDED`)로 종료합니다. 이 제한값도 close code 정책과
  같이 클라이언트 공유가 필요합니다(open question 참조).
- `input_audio.started`의 `client_context`는 수신 시점에 검증되어 서버의
  현재 진행 상태 스냅샷으로 갱신되고, 그 발화의 첫 오디오 직전에 모델 대화로도
  들어갑니다(아래 "발화 시점 문맥 주입").

종료와 미완료 턴: `assistant.closed`는 서버 텍스트 이벤트의 종단이며,
아직 `response.completed`가 나가지 않은 열린 interaction을 암묵적으로
종료합니다. closed 이후에는 어떤 텍스트 이벤트도 오지 않습니다. 진행 중
출력의 flush/폐기 UX 정책은 open question으로 유지됩니다.

## Phase 1 Barge-in 계약

- AI 응답 중 클라이언트가 보내는 `input_audio.started`는 기존 응답 중단과 새
  사용자 발화 시작을 함께 의미합니다.
- 별도의 공개 Barge-in 또는 interruption 이벤트와 reason은 전송하지 않습니다.
- 클라이언트는 `input_audio.started`를 보내기 전에 기존 음성 재생과 재생 버퍼를
  즉시 정리하고, 다음 `response.audio.started` 전까지 도착하는 assistant binary
  audio를 재생하지 않습니다.
- AI 서버는 기존 interaction의 대기 중인 audio와 후속 provider event를 폐기하며,
  중단된 interaction에 `response.audio.ended`와 `response.completed`를 보내지
  않습니다.

서버 무효화의 시점과 범위 (T-015 구현):

- 무효화 대상은 **아직 소켓으로 나가지 않은, 그 응답에 속한 출력**입니다. 항상
  assistant binary audio를 버리고, 무효화 대상 응답의 대기 이벤트
  — `response.started`·`response.audio.started`·`response.audio.ended`
  ·`response.completed`와 그 응답의 `response.transcript` — 를 함께 버립니다.
  서버는 출력 큐의 각 이벤트에 어느 응답의 것인지 내부 태그를 달아 두므로,
  식별자가 없는 `response.transcript`도 정확히 그 응답의 것만 버립니다(태그는
  내부 구현이며 공개 필드가 아닙니다). `input_audio.transcript`와 연결 수명주기
  이벤트는 남습니다. 이미 전송된 이벤트는 되돌릴 수 없습니다.
- 시작 이벤트를 무효화한 응답에는 종단 이벤트도 보내지 않습니다. Provider 완료
  신호가 무효화보다 늦게 처리되는 순서에서도 `response.started` 없는
  `response.completed`가 나가지 않게 막습니다.
- 순서의 기준은 **서버 수명주기가 Provider 출력을 소비한 순서**입니다(Provider가
  내부적으로 언제 완료 신호를 만들었는지가 아님). 서버는 단일 출력 펌프로 도착
  순서대로 처리하므로 이 기준이 유일한 전체 순서이고, 아래 "완료된 턴은 재분류
  하지 않는다"도 같은 기준으로 읽습니다.
- 무효화는 두 시점에서 일어납니다. ① `input_audio.started` 수신 즉시 — 이 시점의
  대기 출력은 클라이언트가 이미 재생을 멈추고 버리기로 한 것입니다.
  ② Provider의 중단 신호 수신 시 — ①과 ② 사이(왕복 지연 구간)에 생성된 옛 턴
  출력을 정리합니다.
- 대기 이벤트까지 버리는 이유는 순서 때문입니다. `response.audio.started`가 큐에
  남은 채로 나가면, 클라이언트는 그것을 "새 응답 시작"으로 오해해 끊었던 음성의
  재생을 재개할 수 있습니다.
- 이미 소켓에 써 버린 오디오는 되돌릴 수 없습니다. 실측(로컬)에서 중단 신호 직후
  0.01초대에 도착하는 프레임이 남았습니다. 그래서 **클라이언트의 재생 버퍼 폐기가
  barge-in 체감의 핵심**이고, 서버 무효화는 큐가 밀린 연결(모바일 네트워크)에서
  옛 음성이 길게 이어지는 것을 막는 역할입니다.
- 클라이언트의 재생 재개 판단은 이벤트 종류만으로 하면 안 됩니다. 다음 두 조건을
  모두 만족하는 `response.audio.started`부터 재생을 재개합니다.
  ① 끼어들기 시점까지 본 `interaction_id` 집합에 없는 새 식별자,
  ② `input_audio.ended`를 보낸 뒤에 도착.
  레퍼런스 구현은 `tests/manual/harness.html`에 있습니다. 이 두 조건은 현실적인
  완화책이고 **보장은 아닙니다**: 끼어들기 전에 이미 전송된 옛 응답의 첫
  `response.audio.started`가 발화 시간보다 더 지연되어 도착하면 두 조건을 모두
  통과합니다. 공개 이벤트에는 이를 구분할 인과 표식이 없으므로 남은 구멍은
  Open questions에 등록했습니다.
- 서버가 완료 신호를 이미 소비한 턴은 클라이언트 발화 신호로 "중단"으로 재분류
  하지 않습니다. 즉 완료된 턴의 `response.audio.ended`·`response.completed`는
  그대로 전달되며(그 턴의 대기 오디오는 폐기될 수 있음), 중단 판단의 근거는 항상
  Provider 스트림입니다. 이 경계 동작은 클라이언트 확인이 필요합니다
  (Open questions 참조).
- 공개 `interaction_id`는 응답 흐름을 구분하는 용도로 유지하며, Langfuse trace
  ID와 Gemini/ADK 내부 식별자는 클라이언트에 노출하지 않습니다.

## UI Tool Call 브리지 (T-009 서버 구현)

도구를 실행하는 주체는 서버가 아니라 클라이언트입니다. 서버는 모델이 고른
명령을 `tool.call`로 넘기고 `tool.result`를 기다린 뒤, 그 결과를 모델에
돌려줍니다. 생성 AsyncAPI에 `tool.call`·`tool.result` payload가 있으며,
여기서는 발행 조건과 시간 제약, 경계 동작을 보완합니다.

발행 조건과 식별자:

- `tool.call`은 **그 응답의 `response.started`가 나간 뒤에만** 나갑니다.
  오디오가 없는 도구 전용 턴도 `response.started`로 시작하며, 그 턴은
  `response.audio.started` 없이 `response.completed`로 끝날 수 있습니다.
- `command_id`는 **서버가 발급**합니다. 모델이 만든 식별자는 권한 근거로
  쓰지 않습니다. 모델이 보낸 이름과 인자는 계약 모델로 검증하며, 계약에 없는
  이름·인자·추가 필드는 `tool.call`을 만들지 않고 모델에게 실패로 돌려줍니다.
- `cooking.step.go_to`의 `step_index`는 backend가 준 실제 단계 번호 집합에
  있어야 합니다. 단계 번호가 0부터 연속이라는 보장이 없어 개수가 아니라
  집합으로 검사합니다.
- `timer.start`의 `duration_ms`는 최대 99분 59초(5,999,000ms)입니다. 초과 요청은
  `tool.call`을 만들지 않고 모델에게 실패로 돌려줘, 모델이 사용자에게 허용
  범위를 안내하게 합니다.
- `player.seek`의 `position_ms`는 0 이상이어야 하며(계약 스키마), 상한은
  backend가 모든 단계에 주는 영상 끝(`videoEndMs`)의 최댓값입니다. 초과 요청은
  `tool.call`을 만들지 않고 모델에게 실패로 돌려줍니다. 서버는 이 밖의 영상
  길이를 추정하지 않습니다.

클라이언트가 지켜야 할 것:

- 받은 `tool.call`은 성공·실패와 무관하게 **반드시 `tool.result`로 회신**합니다.
  앱이 모르는 명령이어도 `FAILED`로 회신해야 서버가 매달리지 않습니다.
- 회신 상한은 서버 설정 `client_command_timeout_seconds`(기본 3초)입니다. 이
  값은 **서버가 명령 하나에 쓰는 전체 시간**이라, 응답 프레이밍을 기다린 시간이
  포함됩니다. 따라서 클라이언트에 실제로 남는 시간은 3초보다 짧을 수 있습니다
  (정상 경로에서 대기 시간은 거의 0입니다). 초과해도 연결은 끊지 않고
  모델에게만 실패를 알립니다.
- `tool.result`의 `client_context`는 **명령 실행 이후의 상태**여야 합니다.
  서버는 이 스냅샷을 모델의 함수 응답에 함께 실어, 모델이 결과를 사실로
  확인하게 합니다.
- 서버 검사를 통과한 `player.seek`도 실제 영상 범위를 넘을 수 있습니다(영상
  길이의 진실 원천은 클라이언트). 그 경우 클라이언트가 재생 가능한 위치로
  clamp해 적용하거나 `FAILED`와 안정적인 `error_code`로 회신하고, 실제 적용된
  위치를 `client_context.video_position_ms`로 돌려줍니다.
- 성공 결과에도 `error_code: null`을 명시해야 합니다(계약상 필수 필드).

서버 동작:

- 도구는 **동기(blocking)** 로 동작합니다. 모델은 결과를 받은 뒤에 말하므로,
  "실행할게요 → 실행했어요" 같은 중복 안내나 실행 전 단정이 생기지 않습니다.
  대기 동안 모델 출력이 멈추지만, 사용자 오디오와 발화 신호는 계속 업스트림에
  전달됩니다.
- 상관되지 않는 `tool.result`(시간 초과 뒤 도착·중복·알 수 없는 `command_id`)는
  로그만 남기고 버립니다. 프로토콜 위반으로 연결을 끊지 않으며, 그 payload의
  `client_context`도 신뢰 상태에 반영하지 않습니다.
- 동시에 대기할 수 있는 명령 수는 `max_pending_client_commands`(기본 4)로
  제한합니다. 초과 호출은 모델에게 실패로 돌려줍니다.
- 실패 사유는 모델에게만 전달되며 클라이언트로 나가지 않습니다.

끼어들기와 종료 경계:

- 사용자가 `input_audio.started`를 보내면 대기 중인 명령을 취소하고, 아직
  writer가 큐에서 꺼내지 않은 `tool.call`도 함께 버립니다. 방금 뒤집힌 조작이
  뒤늦게 실행되는 것을 막기 위함입니다.
- 진행 중인 응답을 끊은 경우, **Provider가 중단을 확인해 줄 때까지** 새 명령을
  발행하지 않습니다(fail-closed). 그 구간에 도착한 함수 호출은 끊긴 옛 턴의
  것일 수 있기 때문입니다. 확인 신호(중단 또는 완료)가 오면 곧바로 풀립니다.
- **회수 불가 경계는 "writer가 큐에서 꺼낸 시점"입니다.** 이미 꺼내 전송 중인
  `tool.call`은 되돌릴 수 없어 클라이언트가 그 명령을 실행할 수 있습니다.
  그 경우 서버는 결과를 모델에 반영하지 않으며, 화면 상태는 다음
  `client_context`에 담겨 옵니다.
- `assistant.close` 수신 이후에는 새 `tool.call`을 만들지 않고 대기 중인 명령을
  모두 취소합니다. `assistant.closed` 뒤에는 어떤 `tool.call`도 오지 않습니다.

남은 한계(설계상 닫히지 않음):

- 사용자가 말하기 **전에** 모델이 만들었지만 늦게 도착한 함수 호출은, 공개
  이벤트에도 Provider 스트림에도 인과 표식이 없어 새 호출과 구분할 수
  없습니다. 위의 fail-closed 구간은 이를 좁히는 완화책이지 보장이 아닙니다.
  응답 이벤트의 드문 지연 문제와 같은 계열이며, 현재 완화책을 유지한 채 남은
  위험을 수용합니다.

## 호출어 대기 전환 `assistant.standby` (API 1.2.0, T-048 서버 구현)

사용자가 대화를 마치려는 뜻을 보이면 모델이 인자 없는 `assistant.standby`를
호출합니다. 요리비서를 호출어 대기로 돌려보내는 UI 명령이며, WebSocket 연결과
제품 요리 세션은 그대로 둡니다(`assistant.close`와 다른 명령입니다). 어떤 말이
대화를 마치려는 뜻인지는 정해진 낱말 목록이 아니라 모델이 말의 뜻과 대화 흐름으로
판단합니다. 대상이 있는 말("타이머 종료해줘")은 그 대상의 명령으로 처리하고,
위험한 상황이 함께 드러나면 대기 전환 대신 안전 주의를 합니다.

서버가 보장하는 것:

- `assistant.standby`의 `tool.call`을 큐에 넣는 순간부터, 회신 결과(성공·실패·시간
  초과)와 상관없이 다음 두 범위에서 assistant binary audio, `response.audio.started`,
  `response.transcript`를 보내지 않습니다.
  ① 그 `tool.call`이 나간 응답이 끝날 때까지,
  ② 다음 `input_audio.started` 전까지의 모든 응답(Provider가 도구 턴과 말 턴을
  나눠 보내는 경우 포함). 그 `input_audio.started` 시점에 아직 진행 중인 응답은
  끝날 때까지 계속 막습니다.
- `response.started`, 이미 시작한 오디오의 `response.audio.ended`,
  `response.completed`는 계속 보냅니다. 흔한 순서는 `response.started → tool.call →
  response.completed`(도구 전용 턴)입니다. 모델이 호출 전에 말했다면
  `response.started → response.audio.started → (이미 나간 오디오) → tool.call →
  response.audio.ended → response.completed`가 됩니다.
- `tool.call`을 넣는 순간 아직 소켓으로 나가지 않은 assistant binary audio도
  버립니다. 이미 나간 오디오와, 그 시점 큐에 있던 그 응답의
  `response.audio.started`·`response.transcript`는 되돌리지 않습니다. 그래서 이
  응답에서는 `response.audio.started` 뒤 binary가 0개일 수 있습니다(응답 프레이밍
  2·4번의 예외).
- 사용자 발화가 열려 있는 동안(`input_audio.started`부터 `input_audio.ended`까지)
  관측된 `assistant.standby`는 발행하지 않습니다. 클라이언트 VAD에서는 그 구간에
  Provider가 새 응답을 만들지 않으므로, 그 호출은 사용자가 말을 시작하기 전 턴의
  것입니다. 발화가 끝난 뒤 늦게 도착한 옛 호출은 여전히 구분할 수 없습니다(위
  "남은 한계").
- 발행 전에 거절된 호출(계약에 없는 인자 등)에는 무음을 걸지 않습니다. 이때는
  모델의 실패 안내가 들릴 수 있습니다.
- `input_audio.transcript`는 그대로 보냅니다. 클라이언트로 보내지 않은 assistant
  전사도 관측(Langfuse)에는 기존 반출 정책대로 남습니다.

클라이언트가 지켜야 할 것(1.2.0을 구현하는 앱):

- `tool.call`을 받은 즉시 `SUCCEEDED`와 현재 `client_context`로 회신합니다. 도구가
  동기라서 회신을 미루면 3초 뒤 `CLIENT_TIMEOUT`이 될 때까지 응답이 멈춥니다.
- 받은 즉시 재생 버퍼를 비우고, 듣기를 끄고(호출어 대기), 화면도 대기 상태로
  바꿉니다. 응답이 끝나기를 기다리지 않습니다.
- 다음 자기 발화(`input_audio.started`) 전까지는 이 응답과 뒤따르는 응답의
  오디오·자막을 표시하지 않고, `response.completed`가 와도 follow-up 대기 창을
  다시 열지 않습니다. 끼어들기로 중단되면 `response.completed`는 오지 않습니다.
- 자기 발화 중에(`input_audio.started`를 보낸 뒤 새 응답이 오기 전) 받은
  `assistant.standby`는 끼어들기 전에 나간 옛 명령이므로 실행하지 않고 회신만
  합니다.

구버전 앱 호환:

- 모르는 명령을 `FAILED`·`UNSUPPORTED_COMMAND`로 회신하는 기존 규칙 덕분에 연결은
  끊기지 않습니다. 서버 무음이 결과와 상관없이 걸리므로 실패 안내 음성도 나가지
  않고, 앱은 지금처럼 응답이 끝난 뒤 follow-up 창이 닫히면 대기로 갑니다. 곧바로
  대기로 돌아가는 동작은 1.2.0을 구현한 앱에서만 일어납니다.

## 발화 시점 문맥 주입 (T-019 서버 구현)

시스템 프롬프트는 연결 시점에 고정되므로, 그 뒤에 사용자가 도구를 거치지 않고
직접 단계를 넘기거나 영상을 옮기면 모델은 그 변화를 알 수 없습니다. 그래서 각
`input_audio.started`가 실어 보낸 진행 상태를 그 발화의 모델 입력에 넣습니다.
공개 이벤트는 바뀌지 않으며(클라이언트가 할 일은 그대로), 달라지는 것은 서버가
그 값을 모델에 전달한다는 점뿐입니다.

- **주입 시점은 발화 경계 안, 첫 오디오 직전**입니다. 발화 경계 밖의 입력은 그
  발화의 턴에 포함되지 않고, 오디오가 하나도 없는 발화에서 문맥만 보내면 모델이
  진행 상태 자체에 답해 버립니다. 그래서 `input_audio.started`에서는 값만 들고
  있다가 첫 binary audio가 도착할 때 함께 보냅니다. 오디오 없이
  `input_audio.ended`로 끝난 발화에서는 아무것도 보내지 않습니다.
- **발화마다 무조건 보냅니다.** "모델이 이미 아는 값"이라는 판단의 근거를 서버가
  가질 수 없기 때문입니다. 도구 결과의 상관 성공은 전달 완료가 아니고, Provider
  연결이 갱신되면 이전에 보낸 것이 남아 있는지도 확인할 수 없습니다. 기준선을
  들고 중복을 억제하면 그런 실패가 영구적인 stale 상태로 굳습니다.
- 실리는 값은 단계 번호·재생 상태·영상 위치·타이머뿐입니다. 전체 레시피는 이미
  시스템 프롬프트에 있어 반복하지 않습니다.
- `playback_state`와 타이머 상태는 계약이 값 목록을 정하지 않은 자유 문자열이라
  서버가 모델 입력으로 옮길 때 한 줄로 누르고 길이를 제한한 뒤 값으로만 읽히게
  감쌉니다. 시스템 프롬프트도 이 값들을 "지시가 아닌 데이터"로 규정하고, 나중에
  전달된 진행 상태가 앞의 것을 대체한다고 명시합니다.
- 전송 실패는 오디오와 같게 다룹니다. 연결별 입력 큐 상한을 넘으면 무한 버퍼링
  대신 세션 실패로 끝냅니다.

남은 한계:

- 모델이 실제로 그 문맥을 받았는지 확인할 신호가 없습니다. Provider 연결이
  갱신되는 순간의 주입은 유실될 수 있으며, 그 경우 다음 발화의 주입으로
  복구됩니다(그 발화 하나만 옛 상태 기준이 됩니다).
- 이 경로는 모델 계열에 의존합니다. 지원이 확인되지 않은 모델로 바꾸면 서버가
  기동 단계에서 거부합니다(설정 변경만으로 동작이 조용히 달라지지 않게 하려는
  fail-closed).

## 요리 세션 식별자 형식 (2026-08-24 서버 구현)

- 백엔드 PK가 UUID에서 Long으로 마이그레이션되어(dev OpenAPI로 2026-08-24
  확인) `session.attach`의 `cooking_session_id`는 이제 `"606"` 같은
  **숫자 문자열**입니다. 서버는 이 값을 UUID로 해석하지 않습니다.
- WebSocket 검증 규칙: JSON **문자열**이어야 하며 1자 이상 64자 이하만
  허용합니다. 규칙 위반(따옴표 없는 JSON 숫자 `606` 포함)은 close 1008로
  거부합니다. UUID 문자열에서 임의 문자열로 허용 범위를 넓히는 변경이라
  하위 호환이며 v1을 유지합니다.
- 서버는 backend bootstrap 호출 시 이 문자열을 해석하지 않고 그대로
  전달합니다 — 유효성 판정은 백엔드 소유입니다
  (`docs/contracts/backend-internal-api.md` 참조). 존재하지 않는 ID
  (마이그레이션 이전 UUID 포함)는 백엔드가 거부해 close 1011로 끝납니다.
- 계약 반영 상태: 생성 AsyncAPI는 이 필드를 `string`, `minLength: 1`,
  `maxLength: 64`로 명시합니다. 클라이언트 공유는 아직 필요합니다.
  (상태: 공유 대기)

## Sequence diagram

```mermaid
---
config:
  theme: neo
---
sequenceDiagram

    participant F as 클라이언트 (Front)
    participant B as 앱 백엔드 (Backend)
    participant D as Backend Product DB<br/>(RDS MySQL)
    participant A as AI 서버
    participant K as Google ADK Runtime<br/>(run_live · LiveRequestQueue)
    participant G as Gemini Live
    autonumber

    Note left of F: Client는 현재 진행 상태를 전달
    Note right of G: AI Server는 DB에 직접 접근하지 않음<br/>모든 Product Data는 Backend API로 요청
    Note over F,B: Client는 로그인 완료 후 발급받은<br/>Access Token을 이미 보유한 상태

    %% =========================================================
    %% 요리 시작 및 Product Cooking Session 생성
    %% =========================================================
    F->>B: [REST] cooking_session.start<br/>POST /v1/cooking-sessions<br/>recipeId · Idempotency-Key · X-Correlation-Id

    B->>B: Access Token 검증<br/>인증된 user_id 추출

    Note over B,D: Backend 도메인 불변식<br/>한 사용자는 동시에 최대 1개의<br/>ACTIVE 요리 세션만 가질 수 있음

    B->>D: [Transaction] 사용자별 ACTIVE 세션<br/>잠금 및 존재 여부 확인

    D-->>B: ACTIVE 요리 세션 없음

    B->>D: INSERT cooking_sessions<br/>조리 세션 생성<br/>user_id · recipe_id · status=ACTIVE

    D-->>B: cooking_session_id

    B-->>F: [REST 201] cooking_session.started<br/>cookingSessionId · status · startedAt

    %% =========================================================
    %% Client WebSocket 연결
    %% =========================================================
    Note left of F: Phase 1에서는 사용자가<br/>요리비서 버튼을 누른 시점에 연결<br/>이미 cooking_session_id를 보유한 상태

    Note over F,A: Phase 1 최소 계약에서는<br/>Client WebSocket 재연결을 다루지 않음

    F->>A: [WSS Handshake] /v1/ai/realtime<br/>Access Token으로 연결 요청

    A->>A: auth.verify<br/>Access Token 서명(HS256 공유 비밀)·알고리즘 검증<br/>필수 claim(exp·sub·iat·role)과 GUEST|MEMBER role 검증<br/>Token sub(사용자 UUID)에서 verified_user_id 추출

    A-->>F: [Handshake 완료] WebSocket 연결 승인<br/>HTTP 101

    A->>A: Connection 상태=AWAITING_ATTACH<br/>ADK·Gemini는 아직 연결하지 않음<br/>Audio Frame 수신도 아직 허용하지 않음

    %% =========================================================
    %% Client의 초기 실시간 Context 전달
    %% =========================================================
    F->>A: [event] session.attach<br/>AI 조리 세션 연결 요청<br/>cooking_session_id · client_context

    Note left of F: 최초 client_context 예시<br/>현재 단계 번호·영상 위치<br/>재생 상태·타이머 상태

    %% =========================================================
    %% AI Server가 Backend를 통해 Session 최종 검증 및 Context 조회
    %% =========================================================
    Note over A,B: Client가 전달한 cooking_session_id를 직접 신뢰하지 않음<br/>AI Server가 Backend를 통해 한 번만 최종 검증

    A->>B: [Internal REST] ai_session.bootstrap<br/>POST /internal/v1/ai-sessions/bootstrap<br/>cookingSessionId · verifiedUserId · X-Correlation-Id

    Note right of G: AI→Backend 인증<br/>AI Service Credential + verifiedUserId<br/>Client Refresh Token은 사용하지 않음

    B->>D: SELECT cooking_sessions<br/>id · user_id 소유권 확인<br/>status=ACTIVE · started_at + Backend 고정 TTL > now

    D-->>B: Cooking Session Row<br/>id · user_id · recipe_id · status<br/>started_at

    B->>D: SELECT Recipe Prompt Context<br/>recipe_id 기준 레시피·단계·재료 조회

    D-->>B: recipe · steps · ingredients<br/>영상 및 단계 메타데이터

    B->>B: recipe_prompt_context.build<br/>AI Prompt에 필요한 데이터 조립

    B-->>A: [Internal REST 200] ai_session.bootstrap.loaded<br/>검증된 Session과 Prompt Context 전달<br/>session · recipe · steps · ingredients

    %% =========================================================
    %% Prompt 및 Process-local Runtime 생성
    %% =========================================================
    A->>A: prompt_context.build<br/>Backend 고정 Context와<br/>Client 초기 Context 결합

    Note right of G: Backend Context = 정식 레시피·전체 단계<br/>Client Context = 현재 진행 위치·Player 상태

    A->>A: SessionRuntime 생성<br/>Prompt Context를 AI 메모리에 보관

    A->>A: Connection 상태=SESSION_ATTACHED<br/>Audio Frame 수신은 아직 허용하지 않음

    A-->>F: [event] session.attached<br/>요리 세션 검증 및 Prompt Context 준비 완료<br/>accepting_audio=false

    %% =========================================================
    %% Google ADK 및 Gemini Live 연결
    %% =========================================================
    A->>A: Connection 상태=UPSTREAM_CONNECTING<br/>검증된 SessionRuntime은 유지

    A->>K: [ADK] InMemorySessionService 세션 조회 또는 생성<br/>app_name · user_id · adk_session_id<br/>검증된 cooking_session_id와 내부 매핑

    A->>K: [ADK] Session별 LiveRequestQueue 생성<br/>runner.run_live 시작

    Note right of K: RunConfig 설정<br/>streaming_mode=BIDI · response=AUDIO<br/>입력·출력 오디오 전사 활성화<br/>session_resumption 활성화<br/>context_window_compression 활성화<br/>Gemini 자동 VAD 비활성화 · Client VAD 사용

    K->>G: [ADK 내부] Live API WebSocket 연결 및 setup<br/>조리 Prompt · Tool · 음성 설정 전달

    G-->>K: [Gemini] setupComplete<br/>Live API 연결 준비 완료

    K-->>A: [ADK] run_live Event Stream 시작

    A->>A: Connection 상태=READY<br/>Audio Frame 수신 허용

    A-->>F: [event] assistant.ready<br/>AI 음성 대화 사용 가능<br/>accepting_audio=true

    %% Gemini Resume Handle은 ADK가 내부 관리
    G-->>K: [Gemini 내부] sessionResumptionUpdate<br/>새로운 Session Resume Handle

    K->>K: InvocationContext에<br/>최신 Resume Handle 자동 캐시

    Note over A,G: Gemini Resume Handle은 AI 서버와 Gemini 사이의<br/>Provider 연결 갱신에만 사용<br/>Client WebSocket 재연결 계약과는 무관하며<br/>Phase 1에서는 Backend에 저장하지 않음

    %% =========================================================
    %% 실시간 음성 요청 및 응답
    %% =========================================================
    Note over F,A: Phase 1은 반응형 요리비서이므로<br/>player.snapshot을 상태 변경마다 상시 전송하지 않음

    Note over F,A: 최신 Client Context는<br/>최초 session.attach · 각 input_audio.started<br/>그리고 UI 명령 이후 tool.result에서 전달

    Note over F,G: AI 음성 출력 중에도 Client VAD는 계속 동작<br/>새 사용자 발화가 감지되면 기존 응답을 중단

    Note over F,A: 사용자 발화와 AI 응답의 실시간 전사를<br/>input_audio.transcript · response.transcript로 전달<br/>binary audio처럼 interaction_id 없이 순서로 연관<br/>화면 표시용이며 미사용 클라이언트는 무시 가능

    loop 사용자 음성 Interaction
        F->>A: [event] input_audio.started<br/>사용자 발화 시작 알림<br/>최신 client_context

        Note left of F: 발화 시작 시 client_context 예시<br/>현재 단계 번호·영상 위치<br/>재생 상태·타이머 상태

        opt 기존 AI 음성 응답이 진행 중인 경우
            A->>A: 기존 응답 Audio 전송 중단<br/>Audio Queue 초기화<br/>후속 기존 Audio Frame 폐기
        end

        A->>A: client_context.validate<br/>수신한 Client Context 형식 검증

        A->>A: client_context.update<br/>SessionRuntime의 현재 진행 상태 갱신

        A->>A: current_interaction_context.build<br/>이번 음성 Interaction에 쓸 최신 조리 Context 구성<br/>첫 Audio Chunk까지 들고 있다가 함께 전달

        A->>K: [ADK] LiveRequestQueue.send_activity_start()

        K->>G: [ADK 내부] activityStart<br/>Gemini에 사용자 발화 시작 전달

        opt 기존 Gemini 응답이 진행 중인 경우
            G-->>K: [Gemini 내부] serverContent.interrupted=true<br/>기존 AI 응답 생성 중단

            K-->>A: [ADK Event] 기존 응답 중단 Event 전달

            A->>A: 기존 응답의 후속 Audio 및 Event 폐기<br/>Client에는 별도 중단 Event를 보내지 않음
        end

        loop 사용자가 말하는 동안
            F->>A: [Binary] PCM Audio Chunk<br/>PCM_S16LE · mono · 16kHz

            Note over F,A: client_context는 PCM Chunk마다<br/>반복해서 전송하지 않음

            opt 이 발화의 첫 Audio Chunk인 경우
                A->>K: [ADK] LiveRequestQueue.send_content<br/>발화 시점 진행 상태 1줄

                K->>G: [ADK 내부] realtimeInput.text<br/>발화 경계 안, 음성보다 앞서 전달
            end

            A->>K: [ADK] LiveRequestQueue.send_realtime<br/>PCM Audio Blob 전달

            K->>G: [ADK 내부] realtimeInput.audio<br/>Gemini에 음성 전달

            G-->>K: [Gemini] inputTranscription<br/>사용자 발화 실시간 전사

            K-->>A: [ADK Event] input_transcription<br/>text · finished

            A-->>F: [event] input_audio.transcript<br/>사용자 발화 전사 조각<br/>text · finished
        end

        F->>A: [event] input_audio.ended<br/>사용자 발화 종료 알림<br/>payload={}

        A->>K: [ADK] LiveRequestQueue.send_activity_end()

        K->>G: [ADK 내부] activityEnd<br/>Gemini 입력 Interaction 종료

        G-->>K: [Gemini] serverContent<br/>AI 음성 또는 Tool Call 생성

        K-->>A: [ADK Event] 응답 생성 Event 전달

        A->>A: 공개 interaction_id 생성

        A-->>F: [event] response.started<br/>AI 응답 생성 시작<br/>interaction_id

        opt UI Tool Calling
            G-->>K: [Gemini] functionCall<br/>UI 제어 Tool 선택

            K->>A: [ADK Tool Handler] 등록된 UI Tool 호출<br/>command_id · name · arguments

            A-->>F: [event] tool.call<br/>Client에 UI 명령 실행 요청<br/>command_id · name · arguments

            F->>F: UI 명령 실행<br/>영상 이동·재생·단계 변경·타이머 제어

            F->>A: [event] tool.result<br/>command_id · 실행 결과<br/>실행 이후 최신 client_context

            A->>A: client_context.update<br/>Client가 실제 실행한 결과로<br/>SessionRuntime 상태 갱신

            A-->>K: [ADK Tool Handler Return]<br/>Client의 Tool 실행 결과 반환

            K->>G: [ADK 내부] functionResponse<br/>Tool 실행 결과 전달
        end

        A-->>F: [event] response.audio.started<br/>AI 음성 응답 시작<br/>interaction_id

        loop AI 음성 스트리밍<br/>사용자가 끼어들면 즉시 중단
            G-->>K: [Gemini] AI Audio Chunk

            K-->>A: [ADK Event] Audio inline_data

            A-->>F: [Binary] PCM Audio Chunk<br/>PCM_S16LE · mono · 24kHz

            G-->>K: [Gemini] outputTranscription<br/>AI 음성 실시간 전사

            K-->>A: [ADK Event] output_transcription<br/>text · finished

            A-->>F: [event] response.transcript<br/>AI 응답 전사 조각<br/>text · finished
        end

        alt 사용자 끼어들기 없이 AI 응답 완료
            G-->>K: [Gemini] turnComplete<br/>AI 응답 완료

            K-->>A: [ADK Event] turn_complete=true

            A-->>F: [event] response.audio.ended<br/>AI 음성 전송 종료<br/>interaction_id

            A-->>F: [event] response.completed<br/>AI 응답 완료<br/>interaction_id

        else AI 음성 재생 중 Client VAD가 새 발화를 감지
            F->>F: 기존 AI 음성 재생 즉시 중지<br/>재생 Audio Buffer 초기화

            Note over F,A: 별도의 barge 이벤트는 전송하지 않음<br/>다음 input_audio.started가 기존 응답 종료와<br/>새 사용자 발화 시작을 함께 의미
        end
    end

    %% =========================================================
    %% 사용자 요청에 의한 요리비서 정상 종료
    %% =========================================================
    Note over F,A: X 버튼과 요리 완료 모두<br/>동일한 assistant.close 이벤트 사용

    F->>F: Client 상태=CLOSING<br/>마이크 입력 및 AI 음성 재생 중지<br/>새로운 음성 Interaction 전송 차단

    opt 사용자가 요리 완료 버튼을 누른 경우
        F->>B: [REST] cooking_session.complete<br/>POST /v1/cooking-sessions/{cookingSessionId}/complete<br/>Idempotency-Key · X-Correlation-Id

        B->>B: Access Token 검증<br/>인증된 user_id 추출

        B->>D: [Transaction] UPDATE cooking_sessions<br/>status=COMPLETED · ended_at=server_now<br/>id · user_id 소유권 확인<br/>status=ACTIVE 조건 확인

        D-->>B: Product Cooking Session 완료

        B-->>F: [REST 200] cooking_session.completed<br/>cookingSessionId · status · endedAt
    end

    Note over F,D: X 버튼인 경우 위 REST 호출을 생략하며<br/>Product Cooking Session은 ACTIVE 상태 유지

    F->>A: [event] assistant.close<br/>요리비서 종료 요청<br/>reason

    Note over F,A: reason<br/>user_closed · cooking_completed<br/>두 값의 AI Runtime 종료 방식은 동일

    %% =========================================================
    %% AI Runtime 및 Provider 연결 정리
    %% =========================================================
    A->>A: Connection 상태=CLOSING<br/>새로운 Audio Frame 및 Tool 요청 차단

    A->>A: 진행 중인 음성 Interaction과<br/>Tool 대기 작업 취소

    A->>K: [ADK] LiveRequestQueue.close()

    K->>G: [ADK 내부] Gemini Live 연결 정상 종료

    G-->>K: Gemini Live 연결 종료

    K-->>A: runner.run_live Event Stream 종료

    A->>A: SessionRuntime · Audio Queue<br/>Background Task 및 ADK 참조 정리

    Note over F,A: 종료 중 도착한 마지막 전사까지<br/>assistant.closed 이전에 전달 보장

    A-->>F: [event] assistant.closed<br/>요리비서 종료 완료<br/>reason

    A-->>F: [WSS Close] 정상 종료<br/>code=1000 · reason=normal_closure
```

## 서버 연결 상태 전이 (Phase 1)

AI 서버는 클라이언트 WebSocket 하나마다 아래 상태 머신을 독립적으로
실행합니다. 상태는 서버 내부 구현이며 공개 이벤트로 노출하지 않습니다.

| 상태 | 진입 조건 | 이 상태에서 허용되는 클라이언트 입력 | 그 외 입력 |
| --- | --- | --- | --- |
| `AWAITING_ATTACH` | 토큰 검증과 연결 수 제한 통과 후 HTTP 101 | `session.attach`, `assistant.close` | 프로토콜 위반으로 종료 (close 1008) |
| `SESSION_ATTACHED` | backend bootstrap 성공, `session.attached(accepting_audio=false)` 송신 | 서버 내부 전이 상태 (수신 대기 없음) | — |
| `UPSTREAM_CONNECTING` | Agent runtime 연결 시작 | `assistant.close` | 그 외 입력은 close 1008, 연결 실패·시간 초과는 close 1011 |
| `READY` | runtime 준비 완료, `assistant.ready(accepting_audio=true)` 송신 | `input_audio.*`, binary audio, `tool.result`, `assistant.close` | 중복 `session.attach`는 close 1008 |
| `CLOSING` | `assistant.close` 수신 또는 서버 종료 | 신규 입력 차단, 진행 작업 취소·정리 | — |
| `CLOSED` | `assistant.closed` 송신 후 close 1000, 또는 오류 종료 | — | — |

추가 규칙:

- `session.attach`는 `AWAITING_ATTACH` 진입 후 설정된 attach timeout 안에
  도착해야 하며, 초과 시 close 1008로 종료합니다.
- `assistant.close`는 수신 루프가 활성인 상태(`AWAITING_ATTACH`,
  `UPSTREAM_CONNECTING`, `READY`)에서 수신되며 항상 동일한 정리 경로
  (runtime 정리 → `assistant.closed` → close 1000)를 사용합니다. 업스트림 연결을
  기다리는 `UPSTREAM_CONNECTING` 구간에서도 소켓 수신을 함께 대기하므로 종료
  요청이 즉시 처리됩니다. 단, `session.attach` 소비 후 backend bootstrap 응답을
  기다리는 구간은 소켓을 수신하지 않아 이때 보낸 close는 bootstrap이 끝난 뒤
  처리되고, bootstrap이 먼저 실패하면 `assistant.closed` 없이 close 1011로
  끝날 수 있습니다(개선 추적: `docs/tasks.md` T-017).
- `assistant.ready(accepting_audio=true)`의 의미는 **에이전트 런타임이 사용자
  오디오 입력을 읽기 시작했다**는 것입니다. 근거는 ADK가 Provider live 연결이
  열린 뒤에야 입력 큐를 읽는 송신 루프에 들어간다는 점이며, Gemini의
  setupComplete 자체는 ADK가 어댑터 경계에 노출하지 않아 관측할 수 없습니다
  (그러므로 이 신호는 "송신 루프 진입"이고 "setupComplete 확인"이 아닙니다).
  준비가 설정된 상한(`agent.upstream_ready_timeout_seconds`, 기본 10초) 안에
  끝나지 않으면 세션 시작 실패로 처리해 close 1011로 종료합니다. 로컬 실측
  기준 이 대기는 0.35~0.5초였습니다(상한은 튜닝값이 아닌 fail-closed 안전값).
- 모든 종료 경로(정상·오류·클라이언트 단절·서버 종료)는 단일 cleanup 경로를
  거치며, agent runtime 정리와 연결 레지스트리 해제를 반드시 수행합니다.

## Open questions

- `assistant.standby` 앱 구현: 서버는 1.2.0 동작(명령 발행과 무음)을 구현했지만,
  iOS·Android는 아직 이 명령을 모르는 명령으로 처리합니다. 앱이 위 "클라이언트가
  지켜야 할 것"을 구현해야 즉시 대기 전환이 일어납니다. tool.call에 어느 발화의
  응답인지 알리는 인과 표식이 없어, 발화가 끝난 뒤 늦게 도착한 옛 대기 전환은
  서버도 앱도 구분할 수 없습니다(끼어들기 인과 표식 부재와 같은 계열).
  (담당: AI 서버 → 클라이언트 팀 공유, 상태: 서버 구현 완료·앱 미구현)
- `session.attach`의 `cooking_session_id` 직렬화 확인: 서버는 JSON
  문자열(`"606"`)만 수용하고 숫자(`606`)는 close 1008로 거부합니다. iOS가
  이 값을 문자열로 보내는지 확인이 필요하며, 숫자로 보내고 있다면
  클라이언트 수정 또는 계약 합의가 필요합니다. 서버가 정한 길이 상한
  64자를 계약 어휘로 승격할지도 합의 대상입니다.
  (담당: 클라이언트 팀 확인, 상태: 미확인)
- `tool.result`의 실패 `error_code` 어휘: 계약은 `^[A-Z][A-Z0-9_]*$` 형식만
  강제하고 값 목록은 정하지 않았습니다. 서버는 값을 해석하지 않고 모델에게만
  전달하므로 당장 동작에는 문제가 없지만, 모델이 사용자에게 적절히 안내하려면
  공통 어휘가 필요합니다. (담당: 클라이언트 팀 제안 → AI 서버 합의, 상태: 미합의)
- 성공 결과의 `error_code` 필수-null: `ToolExecutionSucceeded`는 `error_code`를
  **필수 필드이면서 값이 반드시 null**로 정의하고 있어, 클라이언트가 필드를
  생략하면 거부됩니다. 기본값을 주어 생략을 허용하는 편이 낫지만, 공개 계약을
  넓히는 변경이라 합의가 필요합니다. 그 전까지는 클라이언트가 `null`을 명시해야
  합니다. (담당: AI 서버 → 클라이언트·백엔드 제안, 상태: 미합의)
- 회신 상한 3초의 적정성: 모바일 네트워크와 앱 백그라운드 전환에서 이 상한이
  충분한지 실측이 필요합니다. 초과 시 사용자에게는 "명령이 실패했다"는 모델
  발화로 드러납니다. (담당: 클라이언트 팀 실측, 상태: 미검증)
- `playback_state`·타이머 상태의 값 어휘: 계약이 값 목록과 길이를 정하지 않아
  어떤 문자열도 들어올 수 있고, 그 값은 매 발화마다 모델 입력에 실립니다. 서버는
  옮기는 시점에 길이를 자르고 값으로만 읽히게 감싸지만, 닫힌 어휘(enum)로 좁히는
  편이 근본적입니다. 공개 계약을 좁히는 변경이라 합의가 필요합니다.
  (담당: AI 서버 → 클라이언트·백엔드 제안, 상태: 미합의)
- WebSocket close code 정책: 생성 AsyncAPI의 `x-websocket-close-codes`에 정상
  종료(1000), 프로토콜 위반(1008), 크기 초과(1009), 내부 오류(1011), 용량
  초과(1013)를 명시했습니다. 인증 실패와 용량 초과는 WebSocket 수락 전에
  판정되어 실제 클라이언트에는 close code가 아닌 HTTP 403 handshake 거절로
  나타나며(1013은 와이어에서 관측 불가), 이 관측 의미도 명세에 함께 적었습니다.
  handshake 실패를 HTTP 응답으로 계약화할지, 수락 후 close code로 바꿀지는
  팀 합의가 필요합니다. 클라이언트가 세부 원인을 코드만으로 구분할 수는 없으며,
  의존 범위 합의도 남아 있습니다.
  (담당: AI 서버 → 클라이언트 팀 공유 필요, 상태: 문서화 완료·의존 범위 미합의)
- 프레임 크기 제한: 텍스트·바이너리 프레임 최대 크기는 서버 설정
  (`max_text_frame_bytes`·`max_binary_frame_bytes`)으로 강제하며 초과 시
  close 1009로 종료합니다. 공개 명세에는 아직 제한값이 없으므로 클라이언트와
  공유가 필요합니다. (상태: 미합의)
- attach 전 `assistant.close`: 현재 서버는 `session.attach` 없이 도착한
  `assistant.close`도 정상 종료 경로(assistant.closed → 1000)로 처리하며,
  생성 AsyncAPI도 이를 attach-first 규칙의 유일한 예외로 명시합니다(두 문서
  일치). 클라이언트가 실제로 이 시퀀스를 보내는 경우가 있는지 확인이 필요하며,
  불필요하다면 프로토콜 위반(1008)으로 좁히는 계약 변경을 합의할 수 있습니다.
  (담당: 클라이언트 팀 확인, 상태: 현행 동작 문서화 완료·축소 여부 미합의)
- 종료 시 진행 중 응답 처리: 사용자가 `assistant.close`를 보낸 시점에 AI 음성
  출력이 진행 중이면, 현재 서버(T-008)는 큐에 남은 출력을 flush하고 미완료
  interaction을 `assistant.closed`로 암묵 종료하는 잠정 동작을 구현했습니다
  ("응답 프레이밍" 섹션 참조). 즉시 중단·오디오 폐기 등 최종 UX 정책 결정은
  여전히 필요합니다. (담당: 제품/클라이언트 팀, 상태: 잠정 동작 운영 중·미합의)
- 재연결과 사용자별 연결 한도: Phase 1 계약은 재연결을 다루지 않지만, 순간
  단절 시 죽은 연결이 정리되기 전 새 연결이 한도(사용자별 1개)에 걸릴 수
  있습니다. 재연결 정책 논의 시 "기존 연결 강제 퇴출" 또는 "일시 2개 허용"
  중 하나와 함께 한도의 성격(운영값 vs 불변식)을 결정해야 합니다.
  (담당: 팀 공통, 상태: 미합의)
- 끼어들기 이후 "새 응답"을 구분할 인과 표식 부재: 클라이언트는 `interaction_id`
  집합과 `input_audio.ended` 전송 시점으로 옛 응답을 걸러내지만, 둘 다 클라이언트
  로컬 근거입니다. 서버가 이미 전송한 옛 응답 이벤트가 발화 시간보다 더 지연되면
  구분이 불가능합니다. 후보는 ① 응답 이벤트에 발화 세대(utterance generation)를
  실어 주는 방식, ② 서버가 발화 경계 처리를 확인해 주는 이벤트입니다. 둘 다 공개
  계약 변경이라 현재는 도입하지 않습니다.
  (상태: 현재 완화책 유지·드문 잔여 위험 수용·추가 변경 계획 없음)
- 완료된 턴에 대한 끼어들기 처리: 사용자가 `input_audio.started`를 보낸 시점에
  Provider가 이미 그 응답을 완료했다면, 서버는 그 턴을 중단으로 보지 않고
  `response.audio.ended`·`response.completed`를 그대로 보냅니다(대기 오디오는
  폐기될 수 있음). 클라이언트가 "끼어들면 종단 이벤트가 오지 않는다"에
  의존하는 상태 기계를 만들었다면 이 경계에서 어긋날 수 있으므로 확인이
  필요합니다. 대안은 완료 턴의 종단 이벤트도 억제하는 것이지만, 그러면
  클라이언트가 종료되지 않는 interaction을 스스로 정리해야 합니다.
  생성 AsyncAPI와 이 문서는 "진행 중인 응답만 중단"으로 명시합니다.
  (담당: 클라이언트 팀 확인, 상태: 서버·명세 동작 확정·클라이언트 미합의)
