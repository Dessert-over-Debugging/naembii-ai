# Cooking Assistant Module Guide

## 모듈 목적

이 모듈은 사용자의 음성을 실시간으로 계속 수신하면서 요리 과정을 돕는
요리비서를 구현합니다. 요리비서는 대화만 제공하는 것이 아니라, 사용자의
요청과 신뢰할 수 있는 세션 문맥에 따라 필요한 도구를 호출하고 그 결과를
다시 실시간 음성 또는 버전이 지정된 이벤트로 전달합니다.

이 지침은 `cooking_assistant` 아래의 모든 코드와 문서에 적용됩니다. 다른 AI
기능은 이 모듈에 추가하지 말고 `modules` 아래의 별도 모듈로 분리합니다.

## ADK와 모델 경계

- 에이전트 실행 프레임워크는 ADK를 계속 사용합니다. Provider WebSocket을
  직접 연결해 ADK를 우회하지 않습니다.
- 초기 실시간 모델은 Gemini Live를 사용하지만 이후 다른 모델이나 Provider로
  변경될 수 있습니다. Gemini 전용 타입과 연결 코드는 adapter 내부에 격리하고,
  application 코드는 명시적인 인터페이스에만 의존합니다.
- 모델 ID, 음성 옵션, Provider 동작과 같은 변경 가능한 값은 typed settings와
  배포 설정으로 관리합니다.
- Client WebSocket, ADK session, Live Provider connection의 생명주기를 서로
  구분합니다. Provider 연결이 갱신되어도 요리 세션을 임의로 종료하지 않습니다.

## WebSocket 계약

- 공개 WebSocket 경로, 인증 방식, 이벤트 필드와 오디오 형식은 코드에서 생성한
  `docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml`, 연결 절차와 종료 의미는
  `docs/contracts/cooking-assistant-websocket-v1.md`를 기준으로 개발합니다.
- payload 필드는 Pydantic 모델, 공개 이벤트 목록은 `ClientTextEvent`와
  `ServerTextEvent` union이 소유합니다. 생성된 YAML이나 외부 게시본을 직접
  수정하지 않습니다.
- 공개 계약 조회·수정에 SwaggerHub와 SwaggerHub MCP를 사용하지 않습니다.
  팀 공유 링크는 GitHub `main`의 생성 AsyncAPI 파일입니다.
- 저장소 계약이나 사용자 결정에서 확인되지 않은 필드나 동작을 추측해 추가하지
  않습니다. 계약이 누락되거나 모호하면 구현 전에 차이를 문서화하고 확인합니다.
- 공개 메시지는 Pydantic 모델로 검증하고 첫 버전부터 이벤트 버전을 명시합니다.
- WebSocket v1의 client audio는 raw PCM_S16LE mono 16kHz이고 assistant audio는
  raw PCM_S16LE mono 24kHz입니다. 배포 설정으로 이 공개 규격을 바꾸지 않습니다.
- `api/router.py`는 지원 중인 공개 API 버전의 라우터만 조합합니다. 각 버전의
  전송 코드와 공개 계약은 `api/v1`, `api/v2`처럼 같은 버전 경계에 둡니다.
- `api/v1/websocket.py`는 연결 수락, 메시지 검증, application 호출, 송수신과
  종료 정리만 담당합니다. 프롬프트, 도구 정책, ADK 실행 로직을 넣지 않습니다.
- 클라이언트와 모델이 보내는 모든 입력은 신뢰하지 않으며 프레임 크기, 메시지
  유형, 순서와 필수 필드를 검증합니다.

## 실시간 Runtime

- 승인된 WebSocket 연결마다 독립적인 입력 큐, 출력 큐, Task, 취소 상태와
  신뢰된 세션 문맥을 생성합니다. 사용자들이 하나의 mutable Runtime이나 큐를
  공유하면 안 됩니다.
- 모든 큐는 크기를 제한하고 연결별 backpressure를 적용합니다. 느린 연결 하나가
  다른 사용자의 실행이나 서버 메모리에 영향을 주지 않도록 합니다.
- 연결 종료, 취소, ADK 오류, Provider 오류와 서버 종료 시 자식 Task와 Runtime을
  반드시 정리합니다.
- Runtime registry는 현재 프로세스의 활성 연결을 관리하는 용도로만 사용하며
  영속 상태나 분산 메시지 큐처럼 취급하지 않습니다.

## 도구 호출과 상태 소유권

- 도구는 사용자의 요청과 검증된 세션 문맥에 따라 호출합니다. 모델이 생성한
  사용자 ID, 레시피 ID 또는 세션 ID를 권한 근거로 사용하지 않습니다.
- 도구 입력과 결과를 typed model로 검증하고 실패, timeout, 취소와 client
  command 실패를 사용자별 Runtime 안에서 처리합니다.
- 영상 위치, 현재 단계, 타이머와 command 실행 결과는 클라이언트가 소유합니다.
  서버가 이를 영속 상태로 간주하지 말고 client snapshot 또는 read-back을 통해
  확인합니다.
- 원본 음성, access token과 민감한 prompt는 로그나 파일에 저장하지 않습니다.
  로그(stdout → 배포 수집기)에는 transcript도 남기지 않으며, 비식별 식별자와
  안전한 운영 metadata만 둡니다.
- **예외: 외부 관측 도구에는 대화 내용을 텍스트로 남깁니다.** 사용자 결정에
  따라 사용자·어시스턴트 전사와 토큰 사용량을 발화 단위로 Langfuse에
  기록합니다. 원본 음성은 어떤 경로로도 내보내지 않습니다.
  - 내보내는 것: 전사 텍스트, 토큰 사용량, 가명 식별자, 소요 시간,
    레시피 제목과 단계 번호(관측 화면에서 어느 요리의 몇 단계였는지 읽으려면
    필요합니다. 레시피는 제품이 공개하는 정보라 개인정보가 아닙니다)
  - **도구 호출도 함께 남깁니다**: 명령 이름, 모델이 만든 인자, 모델에
    돌려준 결과(`status`·`error_code`·실행 후 클라이언트 스냅샷), 소요 시간.
    이름과 결과 코드만으로는 진단이 되지 않고, 프롬프트·도구 정책의 오류가
    정확히 인자에서 드러나기 때문입니다.
    - 계약이 정한 인자는 정수뿐이지만(`protocol/tool_events.py`), **기록되는
      값이 전부 정수인 것은 아닙니다.** 인자는 모델이 만든 값이라 계약 검증을
      통과하기 전일 수도 있고(그 실패 자체가 기록할 가치가 있습니다), 결과의
      `playback_state`·타이머 `state`·`error_code`는 계약상 길이 제한이 없는
      문자열입니다(`protocol/shared.py`). 따라서 형태를 가정하지 않고 개수와
      길이를 제한해 기록합니다. 자유 텍스트가 들어올 수 없다고 전제하지
      마십시오.
  - 내보내지 않는 것: 오디오, access token, 원본 사용자·요리 세션 식별자
  - 이 전송은 설정으로 끌 수 있어야 합니다
    (`observability.langfuse.transcript_export_enabled`). 활성화 시 명시적
    선택을 강제해, 설정 누락으로 콘텐츠가 우연히 나가지 않게 합니다.
    이 스위치는 **대화에서 나온 값 전부**를 덮습니다(전사와 도구 인자·결과).
    끄더라도 명령 이름·성공 여부·실패 코드·소요 시간은 남겨, 콘텐츠 없이도
    도구 실패를 진단할 수 있게 합니다.
  - 중단된 응답은 전사 반출이 활성화되고 중단 시점까지 받은 안전한 assistant
    전사가 있을 때만 그 내용을 `output`으로 남기고
    `output_transcript_partial=true`를 함께 기록합니다. 이는 사용자가 끝까지 들은
    완성 답변이 아니라 서버가 수신한 부분 전사라는 뜻입니다. 전사가 없거나 반출
    스위치가 꺼져 있으면 output과 partial 표식을 모두 남기지 않습니다.
    `output_truncated`와 `output_transcript_sanitized`는 각각 길이 상한과 전사 가드
    발동을 뜻하므로 partial 표식과 독립적으로 함께 존재할 수 있습니다.
  - 결정 배경과 국외 이전·보존 정책은 해당 ADR을 따릅니다.

## 변경 원칙

- 프롬프트, 도구, 안전 정책의 변경은 정상 요청, 모호한 요청, 위험한 요청,
  도구 실패와 client command 실패 시나리오를 함께 검토합니다.
- 공통화는 실제 두 번째 모듈에서도 같은 요구가 확인된 뒤에 진행합니다. 요리비서
  전용 정책이나 계약을 `core`로 옮기지 않습니다.
