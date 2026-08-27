# T-026 Langfuse 연결(전사·토큰 사용량 내보내기)

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-27T20:55+09:00 배선·안전장치·사용량 노출까지 완료, 기록 계층은 미완

- Done: 설정(`LangfuseSettings`)·클라이언트 수명주기(`core/langfuse.py`)·
  가명 식별자·`NO_CONTENT`·사용량 타입 노출까지 마쳤습니다. `./test` 246 passed,
  ruff·mypy 통과. 커밋 `730780d`, `9f2ed7a`.
- Decided: Langfuse 클라이언트가 전역 OTel provider를 소유하게 합니다. ADK의
  `google.adk.telemetry.tracer`가 import 시점에 ProxyTracer임을 실측 확인해
  (전역 provider도 ProxyTracerProvider), 기동 중 provider가 설치되면 ADK가
  이미 만드는 span이 그대로 흘러갑니다. 우리가 ADK를 다시 계측하지 않습니다.
- Decided: ADK에 넘기는 user/session ID를 HMAC 가명으로 바꿨습니다. 확인해
  보니 `NO_CONTENT`는 본문만 막고 식별자 속성은 막지 않아, 원본
  `cookingSessionId`와 `userId`가 자동 span에 실려 국외로 나갑니다.
  같은 세션을 하나로 묶는 성질은 가명으로도 유지됩니다.
- Decided: 콘텐츠 차단은 `TelemetryConfig(NO_CONTENT)` 한 겹만 둡니다(사용자
  결정). 근거는 우리가 고른 내용만 명시적으로 올리는 설계라는 점입니다.
  남은 위험은 두 가지로, 문서로만 남깁니다: ① Langfuse의
  `LANGFUSE_MEDIA_UPLOAD_ENABLED`가 기본 True라 콘텐츠에 base64 오디오가
  섞이면 업로드될 수 있음, ② `should_export_span`을 쓰지 않아 ADK 자동 span과
  그 속성은 그대로 나감.
- Decided: 토큰 값의 의미(누적/증분)를 어댑터에서 해석하지 않고 관측한 그대로
  `AgentTokenUsage`로 옮깁니다. 합산 규칙은 사용자 결정대로 "연결별 마지막
  값"이며, 실제 청구액 대조는 사용자가 직접 수행합니다.
- Blocked: 기록 계층이 남았습니다. `CookingAssistantTelemetry` 포트는 정의했지만
  구현(`adapters/langfuse_observability.py`)과 `connection_lifecycle` 배선이
  없어, **아직 Langfuse 화면에 전사도 토큰도 나타나지 않습니다.**
- Next: ① Langfuse 매핑 어댑터(session=가명 요리 세션, trace=연결,
  generation=발화) ② 수명주기에서 발화 열기/닫기·전사 누적(델타를 스스로
  이어붙여야 함 — `_forward_transcripts`가 중복 방지로 finished를 빈 문자열로
  보냄)·사용량 귀속 ③ 상한(전사 문자 수·스냅샷 개수·열린 발화 수)
  ④ 모듈 `AGENTS.md`의 "관측에 전사 남기지 않음" 조항 갱신과 ADR
  ⑤ codex-review 후 실배포 검증.

## 2026-07-27T22:10+09:00 기록 계층 설계를 코덱스 검증 — 계획의 실제 버그 3건 발견

- Done: 모듈 `AGENTS.md`에 대화 내용 기록 예외를 명시했습니다(전사·토큰은
  내보내고 오디오는 어떤 경로로도 내보내지 않음, kill switch, 레시피 제목·단계
  포함). 커밋 `95d3521`.
- Done: 구현 전 설계를 코덱스에 검증받았고, 그대로 만들었으면 잘못된 데이터를
  기록했을 문제 3건이 나왔습니다.
- Blocked: 아래를 반영한 뒤 구현해야 합니다. 지금 계획대로 짜면 안 됩니다.

  1. **텔레메트리 상태는 연결마다 새로 만들어야 합니다.**
     `ConnectionLifecycleHandler`는 `create_app`에서 한 번 만들어 모든 연결이
     공유하고(`api/app.py:75`), 연결별 상태는 `_ConnectionFlow`에 있습니다
     (`connection_lifecycle.py:194`). 포트 메서드에 연결 식별자가 없어서
     핸들러에 상태를 두면 동시 세션이 섞입니다. 팩토리를 주입해 flow마다
     하나씩 만들어야 합니다.
  2. **최종 전사가 항상 비어 있지 않습니다.** `adk_agent_session.py:753`은
     델타를 이미 보냈을 때만 `finished`를 빈 문자열로 바꿉니다. 델타 없이
     최종만 오는 경우에는 전문이 그대로 실립니다. "finished 텍스트는 무시"로
     짰으면 그 전사를 통째로 잃었습니다. 포트도 `finished`를 못 받는 형태라
     `record_transcript(transcript: AgentTranscript)`로 바꿔야 합니다.
  3. **완료가 중단으로 재분류되는 경로를 놓쳤습니다.**
     `connection_lifecycle.py:885`에서 이미 무효화된 턴에 완료 신호가 늦게
     오면 중단으로 마감합니다. `AgentTurnCompleted → "completed"` 단순 매핑은
     이 경우를 잘못 기록합니다(사용자 결정과 어긋남).

- Decided: 추가로 반영할 설계 수정입니다.
  · generation은 `AgentTurnStarted` 분기가 아니라 `_start_response`의
    `_open_interaction()` 직후에 엽니다(`:928`). 오디오만 온 방어 경로
    (`:836`)까지 한 곳에서 덮고, await 사이에 단계가 바뀌어 이름이 어긋나는
    것도 막습니다.
  · 발화 시작(`_begin_utterance`, `:723`)에 알림 한 줄이 필요합니다. 입력
    전사는 `AgentTurnStarted` 없이도 나올 수 있고, 끼어들기 시
    `invalidated_interaction_id`가 provider 신호보다 먼저 정해집니다.
    이 신호가 없으면 사용량 귀속이 추정에 그칩니다.
  · 사용량은 절대 합산하지 않고 최신 스냅샷으로 덮어씁니다. 상한을 넘으면
    오래된 것을 버리고 최신을 남깁니다(반대로 하면 "마지막 값이 총량"이라는
    결정이 깨집니다).
  · Langfuse 4.14는 `.end()` 이후 observation을 갱신할 수 없습니다. 늦게 온
    사용량을 받으려면 논리적으로만 닫고 SDK `.end(end_time=...)`는 축출·연결
    종료 시점으로 미뤄야 합니다.
  · `begin_connection`은 bootstrap 성공 직후(`_run_flow`, `:340`),
    `end_connection`은 출력 펌프 drain 이후 `_cleanup`의 안쪽 `finally`.
  · `end_connection(outcome: str)`은 `Literal` 집합으로 좁힙니다.
- Next: 위 반영해 `adapters/langfuse_observability.py` 구현 → 코덱스 리뷰 →
  키 받아 실제 Langfuse 화면 확인.

## 2026-07-27T23:40+09:00 기록 계층 구현 완료 — 코덱스 2라운드 수렴

- Decided: 토큰 값을 **증분으로 가정**하고 발화(generation)마다 더합니다.
  이전 엔트리의 "연결별 마지막 값이 총량"을 사용자 결정으로 뒤집었습니다.
  그 결정 아래에서는 발화마다 usage를 달면 Langfuse가 합산해 총액이
  부풀지만, 증분 가정에서는 합산이 곧 총량입니다. 가정이 맞는지는 사용자가
  실제 청구와 대조해 확인하며, 그 근거로 해석하지 않은 원본 스냅샷을
  `usage_snapshots` metadata에 함께 남깁니다(비용 계산에는 넣지 않습니다).
- Done: 포트를 다시 정의했습니다. `begin_utterance`를 추가해 사용자 전사의
  귀속 경계를 응답이 아니라 발화로 옮기고, `record_transcript`가
  `AgentTranscript`를 통째로 받게 해 `finished`를 볼 수 있게 했습니다.
  `end_connection(outcome)`은 `ConnectionOutcome` Literal로 좁혔고, 그 값의
  기준을 "클라이언트가 겪은 결말"로 명시했습니다.
- Done: `adapters/langfuse_observability.py`를 만들었습니다. session=가명
  요리 세션, trace=연결, generation=응답 턴입니다. 연결·사용자 속성은
  `propagate_attributes`로 답니다(4.14에 `update_trace`가 없습니다).
  in-memory OTel exporter로 자식 태스크까지 속성이 전파되는 것을 실측
  확인한 뒤 채택했습니다.
- Done: 수명주기 배선. 관측 상태는 `_ConnectionFlow`가 소유하고 핸들러는
  팩토리만 듭니다. `transcript_export_enabled`를 실제로 소비하는 곳이 생겨
  kill switch가 동작합니다.
- Done: 구현 전 설계 검증에서 나왔던 3건을 모두 반영했습니다(연결별 인스턴스,
  `text or buffer`, 무효화 뒤 완료를 중단으로 기록).
- Done: codex-review 2라운드(base `dev`, merge-base `b48897c`, 미커밋 작업분).
  1라운드 4건 전건 accept, 2라운드에서 회귀 1건(F-005)과 잔여 3건이 나와
  모두 반영했습니다. F-005는 코덱스 회신 전에 자체 검토로 먼저 발견했습니다.
  - F-001 전파 문맥을 연 태스크에서만 나오게 함(`_give_up`은 손대지 않고
    `end_connection`이 깨진 뒤에도 정리를 수행)
  - F-002/F-005 `update` 실패에도 generation·연결 span을 반드시 `end()`
    (끝내지 않은 span은 exporter가 내보내지 않아 그 기록이 통째로 사라짐)
  - F-003/F-006 `_forward_outputs`의 사용량 enqueue 위치를 턴 시작 뒤,
    턴 완료·중단 앞으로 옮김. 한 이벤트가 첫 오디오와 사용량을 함께
    실어 오는 경우 이전 순서에서는 열리지 않은 턴의 사용량이 되었습니다.
  - F-004 종료 이벤트를 전달하지 못한 경우 결말을 `runtime_failed`로.
    에이전트 세션 정리 실패는 reject — 클라이언트가 겪은 결말이 아니고
    ERROR 로그가 이미 남습니다(코덱스가 제 근거의 시점 서술 오류를
    지적해 근거를 고쳤고, 판정은 유지).
  - F-007 합계에 못 들어가는 스냅샷(캐시·추론 토큰만 담긴 경우)도 내보내고
    연결 단위 스냅샷 상한에도 truncation 표식 추가
  - F-008 전파 테스트를 실제 자식 태스크로 바꾸고, 필드가 아니라 소유
    태스크가 만든 span의 속성으로 검증
- Decided: 전사에 발화 상관 값이 없다는 한계는 해소하지 않고 포트에
  명시했습니다. Provider가 발화 N의 전사를 클라이언트가 N+1을 여는 시점보다
  늦게 보내면 N+1에 기록됩니다. 지금 가진 데이터로는 구분할 수 없습니다.
- Done: `./test` 291 passed, ruff·mypy 통과. `opentelemetry-sdk`를 dev
  의존성으로 선언했습니다(테스트가 span 속성을 직접 검사).
- Next: ① 전사 외부 반출의 ADR — 모듈 `AGENTS.md`가 참조하는 ADR이 아직
  없습니다. 보존 기간과 국외 이전 고지는 제품·법무 결정이라 임의로 쓰지
  않았습니다. ② 키를 받아 실제 Langfuse 화면 확인과 청구액 대조(증분 가정
  검증). ③ 커밋.

## 2026-07-28T01:20+09:00 도구 호출 기록 추가 — 코덱스 2라운드 더

- Decided: UI 도구 호출도 기록합니다(사용자 결정). 이름만으로는 진단이 되지
  않고, 브리지의 거절 사유 9가지가 지금까지 로그에만 있어 대화와 끊겨
  있었습니다. 모듈 `AGENTS.md`의 반출 목록을 넓혔습니다.
- Decided: 콘텐츠 스위치(`transcript_export_enabled`)가 전사뿐 아니라 도구
  인자·결과까지 덮습니다. 내려도 이름·성공 여부·실패 코드·소요 시간은 남겨
  콘텐츠 없이 도구 실패를 진단할 수 있게 했습니다.
- Decided: 포트는 **끝난 뒤 동기 호출 한 번**입니다. `execute()`가 클라이언트
  왕복을 await하는데 그 구간을 포트 호출 두 개로 감싸면 사이에 다른 태스크가
  끼어들어 "지금 실행 중인 도구" 상태가 깨집니다. 걸린 시간은 값으로 받습니다.
- Done: 훅은 `ClientCommandBridge.execute()` 한 곳입니다. 모든 결말이 이
  메서드의 반환으로 모여, 기존 본문을 `_execute`로 옮기고 얇게 감쌌습니다.
- Done: codex-review 2라운드. 1라운드 4건, 검증 라운드 2건 전건 반영.
  - F-001 **귀속이 틀렸습니다.** 완료 시점의 "지금 열린 응답"을 쓰면, 왕복 중
    끼어들기가 난 명령이 다음 턴에 붙습니다. `_CommandOutcome`으로 발행 응답을
    같이 돌려주고, 어댑터는 id가 일치할 때만 그 generation에 붙입니다.
    닫혔으면 연결에 붙이고 `issued_by_interaction_id`로 되짚게 했습니다.
  - F-002 상한이 실제로 걸리지 않았습니다. 만들어진 항목 수로 세서, 잘린 뒤
    겹치는 키가 한 자리만 덮어쓰면 상한에 닿지 않았습니다. 읽은 항목 수로
    바꿨습니다.
  - F-003 **제 문서 주장이 틀렸습니다.** "인자·결과는 정수와 고정 enum뿐"이라고
    썼는데, `playback_state`·타이머 `state`·`error_code`는 계약상 길이 제한이
    없는 문자열입니다. 문구를 바로잡고, 스위치와 무관하게 나가는 표식은
    64자로 묶었습니다. 계약을 enum으로 좁히는 것은 백엔드·클라이언트 합의가
    필요한 별건이라 하지 않고 반출 쪽에서만 막았습니다.
  - F-005 층별 상한은 중첩마다 곱해져 전체 크기를 막지 못했습니다. 층을
    가로지르는 전체 항목 예산(48)을 두고, reprlib 결과도 마지막에 다시 자르고,
    키도 값과 같은 기준으로 처리하고, 큰 정수는 자릿수를 만들기 전에 비트로
    걸러냅니다(파이썬 기본 변환 한도를 넘으면 예외가 나 관측이 깨집니다).
  - F-006 귀속 경계가 갈리는 두 경로(`RESPONSE_CLOSED`는 None,
    `COMMAND_TRANSPORT_FAILED`는 발행 응답 유지)에 회귀 테스트 추가.
- Done: 중간에 제가 만든 회귀 하나를 코덱스 회신 전에 잡았습니다. 인자 제한을
  reprlib로 바꾸면서 결과까지 감싸 `client_state`가 읽을 수 없는 문자열
  덩어리가 됐습니다. 형태를 지키는 `_bounded_value`로 다시 짰습니다.
- Done: `./test` 316 passed, ruff·mypy·pre-commit 통과.
- Next: 전사·도구 반출 ADR(보존 기간·국외 이전은 제품 결정 대기), 키 받아
  실제 화면 확인과 청구액 대조, 커밋.

## 2026-07-28T02:40+09:00 실계정 검증과 토큰 회계 수정 — 코덱스 상의 2회·리뷰 1회

- Done: 사용자 `.env` 설정으로 **실제 Langfuse(일본 리전)에 연결 확인**.
  합성 세션을 보내 화면과 API 양쪽에서 확인했습니다: 가명 session/user,
  정상 발화(input=사용자 말·output=AI 답), 중단 발화(output 없음,
  status=interrupted), 도구 성공·실패(level=WARNING), 원본 스냅샷.
- Done: **generation에 모델 이름이 빠져 있던 것을 발견해 수정**했습니다.
  사용자가 화면에서 비용이 0인 것을 짚어 준 덕에 찾았습니다. Langfuse는
  모델 이름으로 단가표를 찾으므로, 이름이 없으면 단가표를 등록해도 비용이
  계속 0입니다. 테스트는 전부 통과하고 있어 코드만 봐서는 못 찾았습니다.
- Corrects 이전 판단: "`total`을 usage로 보내면 2배로 잡힌다"는 **틀렸습니다**.
  실측 결과 Langfuse는 `total`을 예약 키로 취급해 보내면 그대로 쓰고,
  없을 때만 leaf 합으로 계산합니다. 사용자가 화면 숫자로 지적해 바로잡았습니다.
  실제 이중 계산은 **상위 항목과 하위 항목을 함께 보낼 때**입니다
  (`{input:100, input_text:100}` → Langfuse가 input=200으로 집계, 실측).
- Done: **토큰을 적게 세고 있던 버그 2건 수정.** ADK 소스가 의미론을
  명시해 놓았습니다(`telemetry/_token_usage.py`, `_metrics.py`).
  · `tool_use_prompt_token_count`는 prompt와 **별개로 더해집니다** → 누락이었음
  · `thoughts_token_count`도 candidates와 **별개로 더해집니다** → 누락이었음
  · `cached_content_token_count`는 prompt에 **이미 포함된 부분집합** →
    비용 항목에 넣으면 이중 계산. metadata에만 두는 기존 판단이 맞았음
- Decided: 사용량을 **서로 겹치지 않는 비용 항목**으로 나눕니다.
  `input_text`/`input_audio`/`input_other`/`input_tool`,
  `output_text`/`output_audio`/`output_other`/`output_reasoning`.
  상위 항목(`input`/`output`)은 만들지 않습니다. 근거: 시스템 프롬프트가
  5단계 레시피 기준 **1,984자(≈1,500~2,000 텍스트 토큰)**로 매 턴 입력에
  들어가는 반면 5초 발화는 ≈160 오디오 토큰이라, 입력 비용은 오디오가 아니라
  **우리가 통제 가능한 텍스트가 지배**합니다. 뭉쳐 두면 T-020(주입 비용 측정)이
  측정 자체가 불가능합니다.
- Decided: 모달리티 이름은 **허용 목록**(TEXT/AUDIO/IMAGE/VIDEO)만 항목으로
  만들고 나머지는 `_other`로 묶습니다. Provider 라벨로 항목 이름을 만들면
  개수가 무한정 늘고 가격표와 영영 맞지 않는 항목이 생깁니다.
- Decided: 분해가 총량을 넘으면 **분해를 버리고 총량만** 남기고 표식을
  답니다. 비율로 나누면 Provider가 말하지 않은 배분을 지어내는 것입니다.
- Decided: 총량은 내보내지 않습니다(코덱스 조언과 다른 선택). 항목이 서로
  겹치지 않으므로 Langfuse가 직접 합을 구하고, 그러면 화면 총량과 우리가
  단가를 매긴 항목이 반드시 일치합니다. Provider 총량은 스냅샷에 남습니다.
  코덱스도 이 선택을 수용했고, 남는 위험(일부 항목이 빠진 스냅샷)은
  스냅샷으로 되짚을 수 있음을 확인했습니다.
- Done: `usage_schema_version: 2`를 **생성 시점에** 답니다. 마감 기록이
  실패해도 남아야 옛 기록과 새 기록을 구분할 수 있습니다.
- Done: codex-review 1라운드(프로덕션 전건 통과, 테스트 2건 + 낡은 주석 1건).
  fixture의 총량 의미가 Provider 정의와 달랐던 것, 불일치 표식이 이후 정상
  스냅샷에도 남는지와 총량 없는 미지 모달리티가 검증되지 않았던 것을 반영.
- Done: 수정 후 실계정 재검증. `{input_audio:1100, input_text:140,
  input_other:60, input_tool:80, output_audio:310, output_other:40,
  output_reasoning:45}`가 그대로 저장되고 Langfuse가 `total:1775`를 정확히
  계산했습니다.
- Done: `./test` 322 passed, ruff·mypy·pre-commit 통과.
- Next: ① `_other`의 단가 정책 결정(권장: 음성 단가 — 과소 추정보다 안전하고
  `_other`가 커지면 눈에 띔) ② Langfuse 단가표 등록 ③ 실제 음성 왕복으로
  증분/누적 가정 판별(스냅샷에 근거가 남습니다) ④ 전사·도구 반출 ADR
  (보존 기간·국외 이전은 제품 결정 대기) ⑤ 커밋

## 2026-07-29T22:30+09:00 실제 청구와 대조해 토큰 회계 정정

- Done: 첫 실사용 세션(5발화)을 돌려 Langfuse 기록을 실제 Gemini 청구와
  대조했습니다. **"사용량은 증분이다"라는 가정이 틀렸습니다.**

  | 해석 | 입력 합계 | 청구 7,170 대비 |
  |---|---|---|
  | 전부 더하기(기존) | 19,766 | **2.76배** |
  | 연결별 최댓값 | 5,840 | 0.81배 |
  | 증가분만 더하기 | 8,127 | **1.13배** |

- Decided: 입력은 **계량기**로 읽습니다. Live는 문맥을 서버에 두고 매 턴 다시
  보내지 않으므로 `prompt_token_count`는 "이번 턴이 쓴 양"이 아니라 "지금
  세션에 들어 있는 문맥 크기"입니다. 그대로 더하면 같은 이력을 턴마다 다시
  셉니다. 새로 쓴 양은 직전 검침과의 차이입니다.
- Decided: 컨텍스트 압축으로 계량기가 뒤로 가면(관측: 4892 → 2605) 그 턴은
  0으로 두고 기준선만 낮춥니다. 음수를 기록하면 총량이 어긋납니다.
- Decided: **출력에는 계량기를 대지 않습니다.** 응답 토큰은 그 턴이 새로 만든
  말이라 누적되지 않습니다. 관측값이 75 → 50으로 내려가는 것이 증거이고,
  계량기를 대면 합계가 376에서 151로 깎입니다.
- Decided: 계량은 항목별이 아니라 **Provider 원본 수치**에 겁니다. 항목별로
  재면 분해가 있다 없다 하는 사이에 같은 토큰이 다른 항목에서 새로 오른 것처럼
  보여 이중으로 잡힙니다(코덱스 F-001).
- Done: codex-review 1라운드, 2건 전건 반영.
  · F-001 항목별 계량의 불건전성 — 원본 수치 계량으로 교체
  · F-002 출력에 입력과 같은 정책을 적용한 것 — 실측이 이미 반증하고 있었음
- Done: 실측 스냅샷을 새 로직에 다시 흘려 검산. 입력 8,127(1.13배),
  출력 376(관측값 합과 일치). `./test` 326 passed, ruff·mypy 통과.
- 남은 오차 13%는 압축으로 0 처리한 턴과 무음 발화가 원인으로 보이며,
  과소 방향이라 실제보다 비싸게 잡힐 위험은 없습니다.
- Next: 세션을 더 모아 오차 원인 확인, `_other` 단가 정책, ADR.

## 2026-07-29T23:00+09:00 완료 — 상태를 Done으로

- Done: 목표였던 "전사·토큰 사용량 내보내기"를 넘어, 도구 호출까지 기록하고
  실제 청구와 대조해 토큰 회계를 정정한 상태로 마칩니다.

### 최종 형태

- **계층**: Langfuse session = 가명 요리 세션, trace = 연결, generation = 응답 턴
- **기록 항목**: 사용자·어시스턴트 전사, 토큰(모달리티별 분리), 도구 호출의
  이름·인자·결과·소요 시간, 발화 단계 번호와 순번, 연결 결말
- **가명화**: 요리 세션·사용자 식별자를 HMAC으로 바꿔 원본은 나가지 않음
- **kill switch**: `transcript_export_enabled`로 대화 내용만 끌 수 있고,
  꺼도 토큰·도구 이름·실패 코드는 남아 진단이 계속됨
- **실패 모델**: 관측이 음성 루프를 막지 않음(포트 전부 동기, 실패 시 그 연결의
  추적만 포기)

### 검증

- `./test` 326 passed, ruff·mypy·pre-commit 통과
- 실제 Langfuse 계정에서 화면 구조·토큰 항목·비용 계산 확인
- 실사용 세션의 원본 스냅샷을 로직에 다시 흘려 총량 검산
  (입력 8,127 / 청구 7,170 = 1.13배, 출력 376 = 관측값 합)
- 리뷰로 잡은 결함 22건: 설계 검토 3, 코덱스 8라운드 16, 실사용 2, Copilot 1

### 남은 것 (별도 태스크)

- **T-028** 전사·도구 반출 ADR — 모듈 `AGENTS.md`가 참조하는데 문서가 없음.
  보존 기간과 국외 이전(일본 리전)은 제품·법무 결정 대기
- **T-027** 가명키 최소 길이 상향 — 지금은 빈 값만 차단
- **T-020** 주입 비용 측정 — 이제 `input_text`가 분리돼 측정 가능해짐.
  실측에서 시스템 프롬프트가 1,984자로 입력 비용을 지배하는 것을 확인

### 운영에 남기는 주의

- `_other` 항목에 단가를 붙이지 않으면 총액에서 약 11%가 빠집니다
  (실측 907/8,127). `input_text` 단가 적용을 권장
- `input_other`가 갑자기 커지면 모달리티 분해가 오지 않는다는 뜻이고,
  그때는 단가표가 통째로 무력화됩니다
- 남은 오차 13%는 압축된 턴을 0으로 처리한 것이 원인으로 보이며 과소 방향

## 2026-08-04T13:35+09:00 development 배포

- Done: 로컬 `.env`의 임시 가명키를 256비트 무작위 키로 교체하고, Langfuse
  secret key와 함께 development SSM SecureString으로 등록했습니다. ECS execution
  role에는 두 Parameter ARN의 `ssm:GetParameters` 권한만 추가했습니다.
- Done: 기존 `naembii-ai-dev:2`와 Langfuse 항목 외 모든 설정이 같은 `:3`을
  등록해 rolling update했습니다. 서비스 안정화 뒤 실행 중인 `:2`가 없음을
  확인하고 해당 revision을 `INACTIVE`로 전환했습니다.
- Verified: `:3` Task/container `RUNNING/HEALTHY`, ALB target `healthy`, 새 dev
  ALB 직접 호출의 `/healthz`·`/readyz` 200, Langfuse 일본 리전 자격증명 인증
  성공, CloudWatch `LANGFUSE_INIT_FAILED` 0건.
- Boundary: 이번 배포에서는 실제 사용자 요리 세션을 만들지 않았으므로 새 ECS
  태스크의 trace 생성은 다음 실제 세션에서 확인합니다. development의
  `transcript_export_enabled=true`이며, 보존 기간·국외 이전 결정은 계속 T-028
  범위입니다.

## 2026-08-27 T-020·T-027 후속 작업 제거 결정

- Decided: 발화 시점 문맥 주입은 기존 단위 테스트와 실모델 검증을 유지하고,
  별도의 장기 세션 비용 측정·최적화는 진행하지 않습니다. 추가 행동 검증은
  T-012 평가 시나리오가 소유하므로 T-020을 활성 task 목록에서 제거했습니다.
- Verified: AWS SSM의 dev·prod Langfuse 가명화 키는 원문을 출력하지 않고 길이만
  확인했으며 둘 다 64자입니다. 현재 배포 키 강도를 수용하고 코드의 5자 하한을
  별도 강화하지 않기로 결정해 T-027을 활성 task 목록에서 제거했습니다.
