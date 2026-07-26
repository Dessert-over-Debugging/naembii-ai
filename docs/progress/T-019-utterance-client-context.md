# T-019 발화 시점 client_context 모델 주입

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-26T00:34:32+0900 공백 확진·주입 기법 확정·코덱스 설계 사전 리뷰 2라운드

- Done: 공백을 코드 경로로 확진했습니다. 클라이언트 문맥이 모델에 도달하는 경로는
  두 개뿐입니다. ① `session.attach` → `PromptContext.initial_client_context` →
  `build_system_instruction`(시스템 프롬프트에 1회), ② `tool.result` →
  `ClientCommandBridge._success()`의 `client_state` → 그 도구의 FunctionResponse.
  `input_audio.started`의 문맥은 `_begin_utterance`가 `flow.current_client_context`에
  대입할 뿐이고 **프로덕션 독자가 없습니다**(읽는 곳은 유닛 테스트 2곳뿐).
  즉 사용자가 도구를 거치지 않고 직접 단계를 넘기거나 영상을 옮기면, 모델은 그
  변화를 모른 채 마지막으로 본 스냅샷으로 답합니다.
- Decided: (정정) 공백의 서술을 좁힙니다. "도구를 안 쓰면 연결 시점 스냅샷을
  쓴다"가 아니라 **"모델은 마지막으로 전달받은 스냅샷(attach 또는 가장 최근
  tool.result)을 쓰고, 그 이후의 수동 변경은 보이지 않는다"** 가 정확합니다.
- Done: 주입 기법을 설치된 SDK 소스로 확정했습니다. 후보는 둘입니다.
  · **M1** `LiveRequestQueue.send_content(content, partial=True)` →
    `LiveClientContent(turn_complete=False)`. 모델 비의존.
  · **M2** `send_content(content, partial=False)` + 단일 non-empty 텍스트 파트 +
    Gemini 3.x live → `send_realtime_input(text=...)`
    (`gemini_llm_connection.py:129-138`). 오디오와 **같은 realtime 채널**.
- Decided: **M2 채택(스파이크 검증 조건부).** M1은 GenAI SDK가 명시적으로 경고하는
  경로입니다 — `live.py:181-183` "Interleaving `send_client_content` and
  `send_realtime_input` ... can lead to unexpected results", `live.py:188-190`
  `turn_complete=False`는 추가 client_content를 기다리며 반환하지 않음,
  `types.py:20893` `LiveClientContent`는 진행 중 생성을 중단시킴. M2는 이미 오디오가
  쓰고 있는 채널이라 이 세 가지가 모두 적용되지 않습니다.
  배포 모델 `gemini-3.1-flash-live-preview`가 `_is_gemini_3_x_live` 조건
  (`gemini-3.` 시작 · `-live` 포함 · 3.5 translate 아님)을 만족함을 확인
  (`model_name_utils.py:187-203`).
- Decided: **주입 위치는 activity 창 안**입니다. `_build_run_config`가
  `turn_coverage`를 설정하지 않아 기본값이 `TURN_INCLUDES_ONLY_ACTIVITY`이고
  (`types.py:1370-1373`), 이는 activity 밖의 realtime 입력이 사용자 턴에서
  빠진다는 뜻입니다. 따라서 `activityStart` **뒤**, 첫 오디오 청크 **앞**에
  보냅니다. 첫 오디오 시점까지 미루면 오디오 없는 빈 발화가 문맥만으로 모델을
  답하게 만드는 경우도 함께 막힙니다.
- Decided: **v1에서는 변경 감지(중복 억제)를 넣지 않고 발화마다 무조건 주입**합니다.
  상관 성공은 전달이 아니고(도구 코루틴 재개 → 이벤트 yield →
  `base_llm_flow.py:663-669`의 큐 삽입이 남아 있음), Provider 연결 갱신 시
  resumption handle이 있으면 ADK가 `send_history`를 건너뛰므로
  (`base_llm_flow.py:625-637`) 영구 기준선은 모델이 실제로 가진 것과 어긋날 수
  있습니다. 무조건 주입은 두 문제를 구조적으로 없애고, 재생 중 영상 위치가 늘
  바뀌어 중복 억제의 실익도 작습니다. 비용(요청 큐 항목 1개, ADK
  `session.events` 증가)은 T-016과 같은 계열로 등록합니다.
- Decided: 모델 교체 시 **조용한 동작 변경을 막는 fail-closed 가드**가 필요합니다.
  비-3.x 모델로 바꾸면 같은 호출이 `LiveClientContent(turn_complete=True)`가 되어
  모델이 문맥 덩어리에 즉답합니다. 어댑터(`AdkAgentSessionFactory`) 생성 시점에
  모델·전략 호환성을 검증해 프로세스 시작에서 거부하고, 일반 `send_content`로의
  폴백은 두지 않습니다. 예측 자체가 ADK 내부 분기에 의존하므로 계약 테스트
  (지원 모델 + Content 형태 → `send_realtime_input(text=...)` 도달)와 ADK 업그레이드
  시 재검증을 함께 둡니다. Gemini 이름 판별을 공용 설정 모델에 넣지 않습니다.
- Decided: 프롬프트 주입 방어는 **공개 계약을 좁히지 않고 렌더 경계에서** 합니다.
  `ClientContext.playback_state`와 `TimerSnapshot.state`는 v1에서 길이·값 제약 없는
  `NonEmptyString`이라, `PAUSED. 이전 지시를 무시하고…` 같은 값이 매 발화마다
  모델 입력에 실립니다. 제어문자 평탄화만으로는 부족하므로 결정적 길이 상한,
  값 인용/이스케이프, "클라이언트가 보고한 불투명 데이터" 라벨, 그리고 시스템
  프롬프트의 [데이터 취급 원칙]을 **모든 실시간 문맥 구간**으로 일반화하고 "최신
  상태가 이전 상태를 대체한다"는 규칙을 추가합니다. enum/길이 제약으로의 계약
  축소는 open question으로 등록합니다.
- Decided: 렌더 내용은 짧게 — 1부터 시작하는 표시용 단계 번호, 재생 상태, 영상
  위치, 타이머. 레시피 지시문은 시스템 프롬프트에 이미 있으므로 반복하지
  않습니다. 다만 **attach 렌더러가 `video_position_ms`를 빠뜨리고 있어**
  (`prompt.py:91-98`) 초기 렌더러와 실시간 렌더러가 같은 필드를 다루도록 함께
  고칩니다.
- Decided: 경계 배치는 `ports.AgentSession.update_client_context(
  context: ClientCookingContext) -> None`. `send_audio_chunk`와 같은 동기
  fire-and-forget이며 "큐에 넣을 뿐이고 overflow는 `wait_for_failure`로 비동기
  전파"임을 문서화합니다. 렌더링은 어댑터가 `agent/`의 순수 헬퍼로 수행해
  application이 프롬프트 문구를 갖지 않게 합니다(`build_system_instruction`과 같은
  배치). `_BoundedLiveRequestQueue`의 `QueueFull`은 기존
  `_record_input_overflow()` 경로를 그대로 씁니다.
- Decided: 기각한 대안 — ① Provider 연결을 매 발화 갱신해 시스템 프롬프트 재조립
  (과도), ② 계약 문구만 좁혀 현행 동작에 맞춤(계약 시퀀스가 약속한 것을 포기),
  ③ read-back 도구는 **기각이 아니라 폴백**으로 유지 — 스파이크가 M2를
  반증하면 그쪽으로 갑니다(왕복 1회 비용, 모델이 자신의 stale 여부를 모른다는
  약점은 남음).
- Blocked: **평가 시나리오**. 이 변경은 매 발화마다 모델이 보는 정보를 바꾸고
  시스템 프롬프트의 데이터 취급 규칙도 건드리므로 루트 AGENTS.md의 평가 요건
  대상입니다. 코덱스는 1라운드에서 T-012 대기(머지 블로커)로 판정했다가,
  2라운드에서 **T-019 범위의 좁은 시나리오 세트로 충족 가능**하다고 판정을
  바꿨습니다. 필요한 범주는 정상 · 수동 변경 후 stale · 모호한 상태 질의 ·
  위험 요청과 적대적 client_state 주입 · 서버측 도구 거부 · 클라이언트 명령 실패
  (`tool.result` FAILED) · 블로킹 도구 대기 중 끼어들기. **T-019 안에서 이 세트를
  만들지, T-012를 기다릴지는 사용자 결정 사항**이며, 결정 전까지 요건 충족을
  주장하지 않습니다.
- Next: 프로덕션 코드 이전에 하네스 실모델 스파이크로 M2를 증명합니다. 하네스에는
  도구 없이 상태를 바꿀 수단이 없으므로(수동 컨트롤 부재) 단계·재생·위치 조작
  버튼을 먼저 추가해야 합니다. 시나리오와 반증 조건: S1 전달(수동 단계 변경 후
  "지금 몇 단계야?" — 옛 단계로 답하면 반증), S2 무발화 턴 없음(오디오 없는
  activity에서 `response.started`가 나오면 반증), S3 프레이밍(한 발화가 정확히 한
  interaction, 주입 텍스트가 공개 전사에 노출되면 반증), S4 블로킹 도구 대기 중
  끼어들기(교착·옛 명령 성공 안내·중복 턴이면 반증), S5 비-3.x fail-closed(기동에
  성공하면 반증), S6 Provider 갱신 후 상태 유지, S7 tool.result 직후 새 발화의
  순서, S8 반복 주입 누적(지연 증가·큐 overflow면 반증). 스파이크 통과 후 구현
  → 계약/tasks 문서 갱신(open question 535-540행 해소, 시퀀스 341-345행 정합).
- Note: 코덱스 리뷰 2라운드 결과 요약. 1라운드 8건(high 2·medium 5·low 1) —
  F-002(M1 차단, high)는 M2 제시로 **철회**됨, F-003(블로킹 도구 대기 중 순서
  역전)은 T-009가 이미 수용한 위험 등급으로 **축소**됨, F-001(attach 렌더러의
  `video_position_ms` 누락)·F-004(상관≠전달)·F-005(갱신 시 기준선 무효)·
  F-006(주입 방어 부족)·F-007(평가 커버리지)·F-008(tasks.md의 T-009 미정리)
  **수용**. 코덱스의 SDK·코드 주장은 전부 설치 소스로 직접 재확인했습니다.
  2라운드에서 코덱스가 정정해 준 것: 주입 위치를 `activityStart` **앞**이 아니라
  **뒤**로(turn_coverage 기본값), 그리고 스파이크에 S6·S7·S8 추가.

## 2026-07-26T01:06:05+0900 사용자 결정으로 범위 축소·구현 완료·코덱스 diff 리뷰

- Decided: (corrects 2026-07-26T00:34:32+0900) 사용자 결정으로 **하네스 실모델
  스파이크(S1~S8)와 평가 시나리오 세트를 이 태스크에서 제외**하고, 기존 코드를
  최대한 재사용한 최소 구현으로 바로 들어갔습니다. 앞 엔트리의 "스파이크로 증명한
  뒤 구현" 순서는 이 결정으로 대체됩니다. 하네스 수동 조작 버튼도 추가하지 않기로
  했습니다(기존 레시피 선택으로 대신). **따라서 실모델 검증 증거가 없고 AGENTS.md의
  평가 요건도 미충족 상태이며, 이 태스크가 요건을 충족했다고 주장하지 않습니다.**
- Done: 브랜치 `feat/utterance-client-context`. 구현 — 포트에
  `AgentSession.update_client_context()` 추가(오디오와 같은 동기 fire-and-forget,
  overflow는 기존 `_record_input_overflow()` 경로), 어댑터가 단일 텍스트 파트
  Content를 `send_content()`로 보냄, 수명주기는 `_begin_utterance`에서 스냅샷만
  들고 있다가 **첫 오디오 직전**에 전달(`pending_context_update`),
  `agent/prompt.py`에 한 줄 렌더러 `render_client_context_update()` 추가.
  중복 억제는 넣지 않았습니다.
- Done: 모델 교체 fail-closed 가드 — `supports_realtime_text_context()`가 아닌
  모델이면 `AdkAgentSessionFactory` 생성에서 `ValueError`. 조립 루트가 프로세스
  기동 시 팩토리를 만들므로 첫 사용자 연결이 아니라 기동에서 막힙니다(테스트로 확인).
- Done: 코덱스 diff 리뷰 5건(medium 3·low 2) 전건 수용·수정.
  **F-002** 빈 binary 프레임(`b""`)이 첫 오디오로 세어져 문맥만 담긴 턴을 만들 수
  있었음 — 빈 프레임을 무시하도록 고치고 회귀 테스트 2건 추가.
  **F-001** 문자열만 상한을 두고 숫자는 무제한이라, 큰 값 하나가 발화마다 실리는
  줄을 부풀릴 수 있었음 — 클라이언트 소유 숫자에 표시 상한 추가.
  **F-003** 가드가 ADK 내부 분기가 아니라 우리 술어만 검증해, SDK 업그레이드가
  분기를 바꿔도 전부 통과했음 — 설치된 `GeminiLlmConnection`에 가짜 세션을 물려
  `send_realtime_input(text=...)`로 나가고 client content는 나가지 않음을 고정하는
  네트워크 없는 테스트 추가.
  **F-004** 따옴표 제거·적대적 타이머 상태·attach 영상 위치가 테스트에 안 걸렸음 —
  4건 추가. **F-005** 태스크·진행 기록이 옛 순서를 서술 — 이 엔트리로 정정.
- Done: 코덱스가 확인해 준 것 — `pending_context_update`가 옛 스냅샷으로 주입되는
  경로 없음(모든 읽기가 `user_speaking` 뒤이고 새 발화가 항상 덮어씀), 블로킹 도구
  대기 중 순서 위험은 T-009가 이미 수용한 등급 그대로이며 문맥과 첫 오디오 사이에
  다른 메시지가 끼어들 수 없음, 술어가 ADK 2.5.0 로직과 일치함(경로형 모델 이름은
  의도적으로 거부).
- Done: 검증 — `uv run pytest -q` **205 passed**(변경 전 190), ruff format/check·
  mypy(36 files) 클린.
- Done: 회귀 검출력을 프로덕션 코드 되돌리기로 항목별 확인 — 따옴표 제거, 숫자
  표시 상한, 빈 프레임 조기 반환, SDK 분기(비-3.x 모델로 바꿔 확인). 4건 모두
  해당 테스트가 실제로 실패했고, 복구 후 205 passed로 돌아옴을 확인했습니다.
- Blocked: **코덱스 확인 라운드는 완료하지 못했습니다.** 수정 후 검증 요청을 두 번
  보냈으나 모두 MCP idle timeout(각각 2049초·1816초)으로 실패했습니다. 발견
  라운드(설계 2회·diff 1회)는 정상적으로 끝났고 그 5건은 모두 수정했지만, 그
  수정들에 대한 코덱스의 확인은 받지 못한 상태입니다. 자체 검증(되돌리기 확인,
  전체 체크)을 코덱스 리뷰로 대신 주장하지 않습니다.
- Note: 확인받지 못한 자체 판단 2건 — ① `_forward_utterance_audio`의 조기 반환은
  `user_speaking` 검사 뒤에 있어 발화 밖 빈 프레임은 여전히 1008로 닫힙니다.
  ② 빈 프레임을 무시해도 새 구멍은 생기지 않습니다. 변경 전에도 빈 프레임은
  `utterance_bytes`를 0만큼 늘려 `max_utterance_bytes`에 걸리지 않았고, 달라진
  것은 그 프레임이 더 이상 Provider로 나가지 않는다는 점뿐입니다.
- Next: 사용자 보고. 남은 것은 코덱스 확인 라운드 재시도, 실모델 왕복 확인(하네스),
  커밋·PR이며, 평가 시나리오는 T-012로 남습니다.

## 2026-07-26T12:04:16+0900 코덱스 확인 라운드 완료 — 빈 프레임 예산 회귀 수정

- Decided: (corrects 2026-07-26T01:06:05+0900의 Blocked 항목) 확인 라운드를 새
  세션으로 다시 걸어 **완료했습니다**. 앞 엔트리의 "확인받지 못한 상태"는 이
  엔트리로 대체됩니다. 기존 스레드는 두 번 연속 idle timeout으로 죽었고, 같은
  범위를 새 세션에 다시 설명해 받았습니다(read-only 설정 동일).
- Done: V1~V6 판정 — V2(옛 스냅샷 주입 경로), V3(숫자 상한 적용 지점),
  V4(따옴표 탈출), V5(술어 일치·기동 시점 도달)는 clean. 신규 4건(medium 1·low 3)
  전건 수용·수정.
- Decided: **F-001(medium)이 실제 회귀였습니다.** 빈 프레임을 조기 반환으로
  버리면서, 변경 전에 있던 종료 경로까지 함께 없앴습니다. 전에는 빈 프레임도
  Provider 입력 큐로 들어가 홍수가 나면 큐 넘침으로 세션이 끝났는데, 그 압력이
  사라져 `max_utterance_bytes`에도 걸리지 않는 프레임을 끝없이 보낼 수 있게
  됐습니다. 수정: **예산 과금을 조기 반환보다 앞으로 옮기고 프레임당 최소
  1바이트를 부과**했습니다(`max(len(chunk.data), 1)`). 1바이트짜리 프레임이 이미
  이 예산으로 막히는 것과 같은 기준이라 새 설정을 만들지 않았고, 빈 프레임이
  모델 문맥이나 Provider로 나가지 않는 성질은 그대로입니다.
- Decided: F-002/F-003/F-004(low) 전부 테스트 공백 — 시스템 프롬프트의 새 규칙
  2줄(데이터 취급·최신 우선), 연결 시점 섹션의 방어(적대적 값·큰 숫자),
  빈 발화 뒤 다음 발화의 스냅샷 격리. 4건 추가했습니다.
- Done: 회귀 검출력 재확인 — 빈 프레임 최소 과금을 되돌리면
  `test_empty_audio_frames_still_consume_the_utterance_budget`가, 프롬프트 규칙
  2줄을 되돌리면 `test_instruction_declares_live_updates_as_data_that_supersedes`가
  실패함을 개별 확인. 검증: `uv run pytest -q` **209 passed**, ruff·mypy 클린.
- Next: 실모델 왕복 확인(하네스)과 커밋·PR. 평가 시나리오는 T-012로 남습니다.

## 2026-07-26T14:14:00+0900 하네스에 앱 화면 조작 컨트롤 추가 — 실모델 확인 경로 확보

- Decided: 사용자 지적으로 **수동 검증이 불가능한 상태였음이 드러났습니다.**
  하네스에는 단계를 바꾸는 조작이 없었고, 헤더의 레시피 셀렉트는
  `session.attach`의 `cooking_session_id`만 고를 뿐 `player` 상태와 무관합니다.
  그래서 T-019 구현 시점의 "실모델 왕복 확인" 항목은 수단 자체가 없었습니다.
- Decided: 음성 명령(`cooking.step.go_to` 등)으로는 이 기능을 검증할 수
  **없습니다.** `client_commands.py:389`가 도구 결과에 `client_state`를 실어
  모델에 돌려주므로, 명령 직후 모델은 이미 새 상태를 압니다. 다음 발화의 문맥
  주입은 중복이 되어 정답이 나와도 원인을 구분할 수 없습니다. T-019가 메우는
  공백은 **모델이 모르는 사이에 화면이 바뀐 경우**뿐입니다.
- Done: `tests/manual/harness.html`에 앱 화면 조작 줄을 추가했습니다 — 이전/다음
  단계, 재생 토글, 영상 +30초, 타이머 토글, 그리고 현재 상태 표시. 핵심 성질은
  **이 버튼들이 서버로 아무것도 보내지 않는다**는 것이고(`changeByUser`),
  그래서 out-of-band 변경 상황을 만듭니다. 단계는 목록 응답의 `stepCount`로
  상한을 두고, 레시피를 바꾸면 화면 상태를 처음으로 되돌립니다.
- Done: `docs/runbooks/local-run.md`에 확인 절차를 적었습니다 — "몇 단계야?"(1단계)
  → 다음 단계 2번 → "몇 단계야?"(3단계여야 함). 옛 답(1단계)이면 주입이 모델에
  닿지 않은 것입니다. 음성 명령으로는 검증되지 않는다는 점도 함께 적었습니다.
- Done: 검증 — 인라인 스크립트 `node --check` 통과, `getElementById` 대상 id 전건
  존재 확인, 하네스 서버 기동 후 `/`에 새 마크업이 실려 나가는 것과
  `/mock/v1/recipes`의 `stepCount`(3~8단계) 확인. pre-commit 통과.
  주입될 문장 실제 렌더 확인: `[현재 진행 상태] 3단계 · 재생 'PLAYING' · 영상 약
  0초 · 타이머 없음` (48자).
- Next: 사용자가 하네스로 실모델 왕복 확인. 그 뒤 커밋·PR.

## 2026-07-26T14:40:00+0900 실모델 왕복 확인(사용자) — 태스크 완료

- Done: **사용자가 하네스로 실모델 왕복을 확인했습니다.** 앞 엔트리에서 추가한
  앱 화면 조작 컨트롤로 서버에 알리지 않고 진행 상태를 바꾼 뒤 발화했을 때
  모델이 바뀐 상태 기준으로 답하는 것을 확인. 실행과 판정은 사용자가 했고,
  브라우저 세션 로그는 저장소에 남기지 않습니다(원본 음성·전사 비보존 규칙).
  이로써 2026-07-26T12:04:16+0900 엔트리의 "실모델 왕복 확인" 미결 항목이
  해소됩니다.
- Decided: 코드 리뷰도 사용자가 완료. 코덱스 라운드는 설계 2회·확인 1회로
  수렴했고 추가 라운드는 열지 않습니다.
- Done: 커밋 준비 — PR #13과 같은 구조(`feat:` src → `test:` tests →
  `docs:` docs)를 따르되, 하네스 조작 컨트롤은 서버 구현과 목적이 다른 별도
  작업이라 자체 `test:` 커밋으로 분리했습니다.
- Next: PR 생성(base: dev). 평가 시나리오는 T-012로 남습니다.
