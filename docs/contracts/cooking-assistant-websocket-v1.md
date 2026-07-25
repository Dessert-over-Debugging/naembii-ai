# Cooking Assistant WebSocket v1 정상 흐름

이 문서는 Phase 1의 정상 동작을 기준으로 제품 요리 세션 생성부터 요리비서
WebSocket 종료까지의 흐름을 설명합니다. 공개 이벤트의 필드와 오디오 형식은
[SwaggerHub Realtime API 1.0.0](https://app.swaggerhub.com/apis/asm-308/naembii-cooking-assistant-realtime/1.0.0)이
기준이며, 이 문서는 이벤트 순서와 생명주기 의미를 보완합니다. 실패 경로,
클라이언트 WebSocket 재연결과 백그라운드 동작은 현재 범위에서 제외합니다.

- Upstream source: SwaggerHub `asm-308/naembii-cooking-assistant-realtime` 1.0.0 (AsyncAPI 3.0.0)
- Last verified: 2026-07-25
- 버전 운영: draft 단계에서는 단일 버전 1.0.0만 유지하기로 결정
  (2026-07-24, 팀 수동 정리 — 별도 1.1.0을 만들지 않고 1.0.0을 갱신)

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
- 계약 반영 상태: 서버 구현 완료. 등록된 1.0.0에 전사 메시지가 병합되어
  있음을 2026-07-25 레지스트리 조회로 확인했습니다(재등록 완료). 클라이언트
  팀 공유는 아직 필요합니다. (상태: 공유 대기)

## 응답 프레이밍과 발화 입력 규칙 (T-008 서버 구현)

음성 루프 구현이 보장하는 이벤트 순서와 입력 검증 규칙입니다. 이벤트
자체는 등록된 1.0.0 정의에 이미 존재하며, 여기서는 순서·상태 의미만
보완합니다.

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
  현재 진행 상태 스냅샷으로 갱신됩니다.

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

    A->>A: auth.verify<br/>Access Token 서명·알고리즘·발급자·대상·만료 검증<br/>Token sub에서 verified_user_id 추출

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

        A->>A: current_interaction_context.build<br/>이번 음성 Interaction에 사용할<br/>최신 조리 Context 구성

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
- `assistant.close`는 어느 상태에서든 수신 가능하고 항상 동일한 정리 경로
  (runtime 정리 → `assistant.closed` → close 1000)를 사용합니다. 업스트림 연결을
  기다리는 `UPSTREAM_CONNECTING` 구간에서도 소켓 수신을 함께 대기하므로 종료
  요청이 즉시 처리됩니다.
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

- WebSocket close code 정책: Realtime 1.0.0 명세는 오류 이벤트를 의도적으로
  제외하고 있어, 인증 실패·프로토콜 위반(1008), 프레임 크기 초과(1009),
  용량 초과(1013), 내부 오류(1011)의 close code 매핑은 현재 AI 서버 내부
  정책입니다. 클라이언트가 이 코드에 의존하려면 백엔드·클라이언트와 합의 후
  명세에 승격해야 합니다. (담당: AI 서버 → 클라이언트 팀 공유 필요, 상태: 미합의)
- 프레임 크기 제한: 텍스트·바이너리 프레임 최대 크기는 서버 설정
  (`max_text_frame_bytes`·`max_binary_frame_bytes`)으로 강제하며 초과 시
  close 1009로 종료합니다. 공개 명세에는 아직 제한값이 없으므로 클라이언트와
  공유가 필요합니다. (상태: 미합의)
- attach 전 `assistant.close`: 현재 서버는 `session.attach` 없이 도착한
  `assistant.close`도 정상 종료 경로(assistant.closed → 1000)로 처리합니다.
  클라이언트가 실제로 이 시퀀스를 보내는 경우가 있는지 확인이 필요하며,
  불필요하다면 프로토콜 위반(1008)으로 좁힐 수 있습니다.
  (담당: 클라이언트 팀 확인, 상태: 미합의)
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
  계약 변경이라 클라이언트·백엔드 합의가 필요합니다.
  (담당: AI 서버 → 클라이언트 팀 제안, 상태: 미합의 — 실무상 영향은 지연이 발화
  길이를 넘는 드문 경우로 한정)
- 완료된 턴에 대한 끼어들기 처리(등록된 문구와의 차이): 등록된 1.0.0은
  `input_audio.started`가 "직전 interaction의 대기 출력을 무효화한다"고만 적고
  있어, 그 응답이 이미 완료된 경우까지 포함하는지가 정해지지 않았습니다. 서버는
  "진행 중인 응답만 무효화"로 구현했습니다. 아래 항목의 결정과 같은 사안이며,
  클라이언트 확인 후 필요하면 등록 명세 문구를 좁혀야 합니다.
  (담당: AI 서버 → 클라이언트 팀 확인, 상태: 서버 동작 확정·명세 문구 미정리)
- 완료된 턴에 대한 끼어들기 처리: 사용자가 `input_audio.started`를 보낸 시점에
  Provider가 이미 그 응답을 완료했다면, 서버는 그 턴을 중단으로 보지 않고
  `response.audio.ended`·`response.completed`를 그대로 보냅니다(대기 오디오는
  폐기될 수 있음). 클라이언트가 "끼어들면 종단 이벤트가 오지 않는다"에
  의존하는 상태 기계를 만들었다면 이 경계에서 어긋날 수 있으므로 확인이
  필요합니다. 대안은 완료 턴의 종단 이벤트도 억제하는 것이지만, 그러면
  클라이언트가 종료되지 않는 interaction을 스스로 정리해야 합니다.
  (담당: 클라이언트 팀 확인, 상태: 서버 동작 확정·클라이언트 미합의)
