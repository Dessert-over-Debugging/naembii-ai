# T-015 barge-in 마무리와 ready 시점 보강

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-25T13:31:37+0900 구현 계획 확정·코덱스 사전 리뷰 요청

- Done: 현재 코드와 계약을 다시 읽고 T-015 네 항목의 구현 계획을 확정.
  ① 송신 큐 선별 폐기 — `SessionRuntime.discard_pending_audio()`(대기 중인
  `_AudioItem`만 버리고 이벤트·종료 신호의 상대 순서는 유지, 버린 개수 반환)를
  추가하고, 출력 펌프가 `AgentTurnInterrupted`을 볼 때와(펌프가 유일한 오디오
  생산자이고 FIFO라, 그 시점의 옛 턴 오디오는 이미 전송됐거나 큐에만 있음)
  클라이언트 `input_audio.started` 시점(계약 시퀀스의 "Audio Queue 초기화")에
  호출. 후자는 응답 턴이 열려 있을 때만 수행하도록 펌프의 `interaction_id`를
  flow 필드로 올려 판단. 클라이언트 신호로 오디오를 "억제"하는 방식은 T-008
  F-201에서 기각된 방식이라 채택하지 않음(새 턴 오디오를 버릴 위험).
  ② 브라우저 하네스에 재생 중단·버퍼 폐기 레퍼런스(예약된 소스 정지·playhead
  초기화·다음 `response.audio.started`까지 binary 무시·폐기 프레임 수 로그).
  ③ ready 정렬 — 설치된 SDK 확인 결과 ADK는 `setup_complete`를 어디서도 참조하지
  않고(google/adk 전체 grep), google-genai `connect()`가 setupComplete를 받은 뒤에야
  세션을 내주며(genai/live.py 1090-1133), ADK는 `llm.connect()` 안에서
  `_send_to_model` 태스크를 만들고 그 첫 동작이 `live_request_queue.get()`
  (base_llm_flow.py 620·639·782). 따라서 setupComplete는 ADK 경계에서 관측
  불가이나 "런타임이 우리 입력 큐를 읽기 시작함"은 우리 서브클래스에서 관측
  가능하고 connect 성공 이후임이 보장됨 → `_BoundedLiveRequestQueue.get()`이
  Event를 세우고, 팩토리가 `sleep(0)` 3회 대신 이 신호·실패·타임아웃을 race.
  ④ 실모델 검증 — macOS `say` 음성을 16kHz PCM으로 변환해 하네스 프록시로
  발화 1 → 응답 중 발화 2 시작 → 중단된 interaction에 종단 이벤트 없음·오디오
  중단·새 interaction_id 확인.
- Decided: `assistant.ready`의 의미를 "업스트림이 입력을 읽기 시작함"으로
  고정하고 `AgentSettings.upstream_ready_timeout_seconds`(기본 10초)로 상한.
  현재 구조에서는 연결이 매달려도 ready를 먼저 보내므로, 이 변경이 계약 문서의
  open question(ready와 setupComplete 시점)을 실제로 해소하는 방향.
- Next: 코덱스 사전 리뷰(read-only) 판정 → 구현 → 테스트 → 코덱스 diff 리뷰.

## 2026-07-25T14:16:47+0900 계획 리뷰 판정·구현·검증(코덱스 diff 리뷰 전)

- Done: 코덱스 사전 리뷰 9건(high 2·medium 6·low 1) 판정 — 7건 수용, 2건(F-001의
  두 방향) 근거를 남기고 기각.
  수용·반영: **F-002** 폐기 조건 제거(펌프 상태는 "아직 나가지 않은 오디오"의
  근거가 못 됨 — writer가 밀리면 턴이 닫힌 뒤에도 대기 오디오가 남아 정작 폐기가
  필요한 상황을 놓침. 발화 시작 시점엔 아직 활동 신호를 보내지 않았으므로 새 응답
  오디오가 큐에 있을 수 없어 무조건 폐기가 안전). **F-005** 업스트림 대기 중
  `assistant.close`·연결 해제 관측(계약 "종료 요청은 어느 상태에서든"). **F-003**
  하네스 재생 재개를 이벤트 종류가 아니라 새 `interaction_id` 기준으로 판단.
  **F-004** 결정적 테스트 추가. **F-006** 문서·주석에서 setupComplete 확인이라
  주장하지 않음. **F-007** 실모델 검증 주장 범위 축소. **F-008/F-009** 문서·하네스
  수명 관리.
  기각: 중단 시 큐의 `response.started`·`audio.started`까지 폐기하는 방향은 계약에
  없는 동작이고(시작만 있고 사라진 interaction), Provider가 이미 완료한 턴을
  클라이언트 신호로 중단으로 재분류해 종단 이벤트를 억제하는 방향은 T-008이 확정한
  "중단의 진실 원천은 Provider 스트림 순서" 불변식과 충돌. 대신 이 경계를 계약
  문서 open question으로 등록하고 동작을 테스트로 고정.
  구현: `SessionRuntime.discard_pending_audio()`(대기 `_AudioItem`만 제거, 이벤트·
  writer 종료 신호 순서 유지, await 없음, 버린 개수 반환) + 펌프의 중단 처리와
  `_begin_utterance` 두 곳에서 호출. `_start_agent_session`이 시작·소켓 수신·runtime
  실패 3자 race(준비 전 종료 요청은 정상 종료, 그 외 입력은 1008, 세션 소유권을
  raise 전에 넘겨 정리 보장). 어댑터 — `_BoundedLiveRequestQueue.get()`이 첫 읽기를
  알리고 `wait_until_upstream_ready()`가 준비·실패·시간초과를 race,
  `AgentSettings.upstream_ready_timeout_seconds`(기본 10초) 신설, `sleep(0)` 3회
  probe 제거. 하네스 — 예약 노드 Set·`onended` 정리·`stopPlayback()`·id 기반 재개·
  폐기 프레임 수 로그.
  검증: `uv run pytest -q` **140 passed**(127→+13), ruff format/check·mypy(33 files)
  클린. 실모델(Gemini Live, `say` 생성 16kHz 음성, 하네스 프록시) — 응답 중 발화 2로
  중단 시 중단된 interaction에 `audio.ended`·`completed` 없음, 새 interaction 정상
  완료, 중단 신호 이후 옛 턴 오디오는 1프레임(+0.013s)만 도착. attach→ready 실측
  348/362/462/501ms(변경 전 ~19ms: 연결 성립 전에 ready를 보냈다는 뜻).
  회귀 검출력 확인 — 프로덕션 코드를 되돌리면 해당 테스트가 실제로 실패함을
  개별 확인(펌프 폐기 1건, 발화 시작 폐기 2건, 준비 대기 2건, 준비 전 수신 2건,
  하네스 id 규칙은 node 스텁 검사로 1건).
- Decided: `assistant.ready`의 의미를 "에이전트 런타임이 입력을 읽기 시작함"으로
  확정. setupComplete는 ADK가 노출하지 않아 관측 불가(ADK 전체에 참조 없음,
  google-genai가 connect() 안에서 소비)이므로 문서에도 그렇게 쓰지 않음.
  10초 상한은 관측 최대(0.5초)의 약 20배인 fail-closed 안전값이며 운영 설정값.
- Decided: 구현 중 발견한 데드락 — 준비 대기용 수신 작업을 취소하면 그 하위
  작업이 이미 꺼낸 프레임이 사라져 다음 수신이 영구 대기(기존 테스트가 hang).
  취소하지 않고 `pending_receive`로 넘겨 READY 루프의 첫 수신이 이어받고,
  정리 경로가 미소비 작업을 회수하는 방식으로 해결.
- Next: 코덱스 diff 리뷰 판정·수정 → 사용자 보고. 남은 것: 브라우저에서 사람이
  마이크로 끼어드는 최종 확인(마이크 권한 필요), tasks.md Done 처리.

## 2026-07-25T14:52:00+0900 코덱스 diff 리뷰(2라운드) 판정·수정 — 폐기 범위 확대

- Done: 2라운드 신규 5건 전건 수용. **F-010(high)** 하네스의 id 스냅샷만으로는
  "끼어들기 시점에 아직 못 본 옛 interaction"을 구분할 수 없음(그 응답의
  `response.started`가 늦게 도착하면 스냅샷에 없어 새 턴으로 오인) — 서버·클라이언트
  양쪽을 함께 보강. **F-011(medium)** 등록된 1.0.0 문구는 "직전 interaction의 대기
  출력(queued output)을 무효화"인데 내 1라운드 판정은 오디오만으로 좁혔음. 이
  지적으로 1라운드 F-001의 첫 방향(대기 응답 이벤트도 무효화) 기각을 철회.
  근거 재확인: 로컬 계약 문서도 "대기 중인 audio와 후속 provider event를 폐기"라고
  적고 있었고, 중단된 턴은 애초에 종단 이벤트 없이 사라지는 형태라 대기
  `audio.started`를 지우는 것이 오히려 계약과 일관됨. **F-012/F-013/F-014(medium·low)**
  테스트 실효성 — 프레임을 꺼낸 뒤 멈춘 수신 상태 재현, runtime 실패 arm 커버,
  종료 신호 삽입 시점 동기화, 고정 yield 횟수 제거.
  구현: `discard_pending_audio` → `discard_pending_output(should_discard_event=...)`
  (오디오는 항상, 이벤트 판정은 계약 의미를 아는 수명주기가 주입). 진행 중
  interaction 추적(`open_interaction_id`)을 되살려 ① 중단 시 그 id의 응답
  이벤트와 대기 전사를 함께 폐기 ② 발화 시작 시 진행 중인 응답에만 적용(완료된
  턴의 종단 이벤트는 보존, 표시는 종단 이벤트를 큐에 넣기 전에 내림).
  클라이언트 재개 조건을 두 개로: 새 `interaction_id` AND `input_audio.ended`
  이후 도착(새 응답은 활동 종료 후에만 시작되므로 그 전 도착은 지연된 옛 이벤트).
  검증: pytest **145 passed**, ruff·mypy·pre-commit 전체 클린. 회귀 검출력을
  프로덕션 코드 되돌리기로 항목별 확인(신규 이벤트 무효화 2건 포함). 하네스는
  node vm에 브라우저 API 스텁을 깔고 실제 파일을 실행해 3가지 순서(본 id의 지연
  audio.started / 발화 중 도착한 미본 id / 발화 종료 후 새 id)를 검사, 두 가드를
  각각 제거하면 검사가 실패함을 확인. 실모델 재검증 — 중단 턴 종단 이벤트 없음,
  새 턴 정상 완료, 이미 전송된 잔여 오디오 3프레임(+0.052s), attach→ready
  331~360ms.
- Decided: (corrects 앞 엔트리의 "결정적 테스트, sleep 없음" 표현) 준비 대기·시작
  경계 테스트는 실제로 고정 횟수 `sleep(0)`에 의존하고 있었고, fake의
  `stream_entered`·`receive_failed` 신호로 대체함. 앞 엔트리의 해당 표현은
  과장이었음.
- Decided: 등록 명세 문구(대기 출력 무효화)와 서버 동작(진행 중 응답만 무효화)의
  차이는 계약 문서 open question으로 등록하고 클라이언트 확인 후 정리. 완료된 턴을
  클라이언트 신호로 중단으로 재분류하지 않는다는 결정은 유지(코덱스도 재확인).
- Next: 코덱스 3라운드 확인 → 사용자 보고 → 커밋.

## 2026-07-25T14:49:42+0900 코덱스 3라운드 판정·수정 — 순서 구멍 2건과 계약 한계

- Done: 3라운드 신규 4건 전건 수용(2건은 다른 해법으로).
  **F-015(high)** 무효화 이후에 Provider 완료 신호가 소비되는 순서에서
  `response.started`를 버린 응답의 종단 이벤트만 나가 계약 순서(started 선행)가
  깨질 수 있었음 → `invalidated_interaction_id`를 도입해, 시작 이벤트를 버린
  interaction의 완료 신호는 중단으로 마감(종단 이벤트 미전송). 반대로 완료를
  이미 소비한 뒤 발화가 시작된 경우는 그대로 종단 이벤트 유지(두 순서 각각 테스트).
  **F-016(medium)** `response.transcript`는 식별자가 없어 소유 응답을 타입으로
  추정할 수 없었음(완료된 턴의 대기 전사를 버리거나, 오디오 전 전사를 못 버리는
  비대칭) → 내부 태그를 추가하는 대신 **대기 전사를 아예 버리지 않도록** 규칙을
  제거. 근거: 대기 전사는 이미 전송돼 사용자가 들은 음성에 대응할 수 있어 화면에서
  지우는 것이 더 어긋나며, 중단 이후 취소된 턴의 전사 flush 폐기는 어댑터가
  스트림 순서로 계속 담당.
  **F-017(high)** 클라이언트의 재개 조건(`interaction_id` 집합 + `input_audio.ended`
  전송 시점)은 둘 다 클라이언트 로컬 근거라, 이미 전송된 옛 응답 이벤트가 발화
  시간보다 더 지연되면 구분 불가 → 공개 계약에 인과 표식이 없으므로 이 태스크에서
  발명하지 않고, 계약 문서에 "완화책이며 보장이 아님"과 남은 케이스를 명시,
  Open questions에 후보 2안(응답에 발화 세대 부여 / 발화 경계 처리 확인 이벤트)과
  담당을 등록, T-018로 등록. tests/README에도 클라이언트 팀용 경고 추가.
  **F-018(low)** 종료 신호 삽입 대기를 큐 크기 폴링에서 실제 삽입 지점 계측으로 교체.
  검증: pytest **146 passed**, ruff·mypy·pre-commit 클린. 회귀 검출력 재확인
  (F-015 억제 제거 시 신규 테스트 실패·완료 턴 테스트는 통과 유지, 종료 신호 폐기
  시 실패). 하네스 node 검사 통과·두 가드 각각 제거 시 실패. 실모델 재검증 —
  중단 턴은 started·audio.started만 남고 종단 이벤트 없음, 새 턴 정상 완료,
  이미 전송된 잔여 오디오 1프레임(+0.021s), attach→ready 331~360ms.
- Decided: 계약 문서에 무효화 범위를 확정 — 대기 오디오 + 진행 중 응답의
  `interaction_id`를 실은 응답 이벤트. `response.transcript`·`input_audio.transcript`·
  수명주기 이벤트는 유지. 시작 이벤트를 버린 응답은 종단 이벤트도 보내지 않음.
- Next: 코덱스 4라운드(확인) → 사용자 보고 → 커밋. 남은 수동 확인: 브라우저에서
  사람이 마이크로 끼어들어 `binary audio 폐기`·`재생 재개` 로그를 눈으로 확인
  (마이크 권한이 필요해 자동화 대상 아님).

## 2026-07-25T14:56:37+0900 코덱스 4라운드 판정·수정 — 전사 무효화 정확화, 수렴

- Done: 4라운드 high 없음. 신규 2건 수용.
  **F-019(medium)** "응답 전사를 아예 버리지 않는다"는 3라운드의 내 해법이 등록된
  계약("직전 interaction의 대기 출력 무효화" + 전사는 활성 interaction에 순서로
  연관)과 충돌한다는 지적 수용 — 사용자가 듣지 못한 텍스트가 새 응답 위치에 붙을
  수 있음. 해법을 코덱스의 원래 방향(내부 태그)으로 전환: 출력 큐의 `_EventItem`에
  `interaction_id` 내부 태그를 달고(공개 필드 아님), `send_event(..., interaction_id=)`로
  응답 이벤트와 어시스턴트 전사만 태그, `discard_pending_output(invalidated_interaction_id=)`가
  태그 일치 항목만 폐기. 판정 콜백(`_response_output_discarder`)은 제거해 런타임이
  프로토콜 타입을 알 필요가 없어짐. 사용자 발화 전사·수명주기 이벤트는 태그가 없어
  항상 유지.
  **F-020(low)** "Provider가 완료했다"의 기준이 모호했음 → 계약 문서에 **수명주기가
  Provider 출력을 소비한 순서**가 서버의 유일한 전체 순서 기준임을 명시.
  검증: pytest **147 passed**(신규 전사 태그 테스트 포함, 태그를 None으로 되돌리면
  실패 확인), ruff·mypy 클린. 최종 코드로 실모델 재검증(티라미수) — 중단 턴에 종단
  이벤트 없음, 새 턴 정상 완료, 서버 로그 ERROR 0건.
- Decided: 코덱스 4라운드가 (a) F-015 양방향 순서 정합, (c) F-017 문서화·후속
  등록이 올바른 처리, (d) F-018 종결을 확인. 남은 미합의는 계약 문서 open questions
  3건(등록 문구 정리, 완료 턴 경계, 인과 표식=T-018)으로 모두 등록 완료.
- Next: 사용자 보고 → 승인 후 커밋. 남은 수동 확인은 브라우저 마이크 끼어들기.

## 2026-07-25T18:40:45+0900 커밋·푸시·PR, main 오머지 복구 — 세션 인계

- Done: 컨벤션(영어+한국어 한 줄, 태스크 ID 없음, 사용자 단독 작성자)에 따라 3개
  커밋으로 정리 — 56e9888(feat: 중단된 응답의 대기 출력 폐기와 업스트림 준비 완료 후
  ready 전송), bdeca7d(test: 하네스 끼어들기 레퍼런스), d566be4(docs: 무효화 범위와
  ready 시점 의미). 커밋 중 pre-commit이 막은 원인은 사용자가 리뷰하며 소스에 직접
  단 주석의 줄 길이(100자 초과 3곳) — 문구는 그대로 두고 줄만 나눔. push 시 pre-push
  훅(mypy·pytest) 통과.
- Done: 브랜치 정합 사고 복구. PR #9가 실수로 `main`에 머지되어, `main`이 못 받고
  있던 dev 작업 전체(41커밋)와 이번 3커밋이 함께 올라갔음. 조치 — ① 사고 상태를
  `backup/main-accidental-merge`(30b82b7)로 원격 보존, ② `--force-with-lease`로
  `main`을 사고 전 커밋 429397d로 복구(원격이 정확히 30b82b7일 때만 갱신되도록 조건
  부여, 머지 이후 main에 추가 커밋 없음을 사전 확인), ③ 같은 브랜치를 base `dev`로
  다시 올려 PR #10 생성. 결과: `main..dev` 41, `dev..main` 0 — main이 dev의 조상으로
  복귀해 이후 dev→main 정식 머지가 정상 동작.
- Decided: revert 커밋 방식(방법 2)을 택하지 않음. revert된 머지는 나중 dev→main
  정식 머지에서 다시 적용되지 않아, 41커밋 규모의 미래 부채가 생김. force 복구는
  사고 직후이고 main에 후속 커밋이 없어 안전하다고 판단.
- Note: GitHub의 PR #9는 여전히 MERGED로 표시되나 머지 커밋은 `main`에 없음(머지된
  PR은 재오픈 불가). 사고 후 `main`을 pull한 로컬이 있으면
  `git fetch origin && git reset --hard origin/main` 필요.
- Note: 클라이언트 팀이 "클라이언트 VAD가 있어 끼어들기가 잘 된다"고 보고. 사실이며
  변경 전 baseline 실측과 일치함(중단 턴에 종단 이벤트 없음·새 턴 정상 완료). 이번
  변경은 기능 활성화가 아니라 ① 느린 네트워크에서 큐에 쌓인 옛 출력 무효화 ② 옛
  `response.audio.started`가 새 응답으로 오인되어 재생이 재개되는 것 차단 ③ ready
  시점 정정이므로, 로컬·양호한 회선에서는 차이가 관측되지 않음을 팀에 공유해야 함.
  클라이언트에 확인 필요: 재생 재개를 무엇으로 판단하는지(이벤트 종류만 보면 노출됨).
- Next: PR #10 리뷰·머지 → 브라우저 마이크 끼어들기 수동 확인 → tasks.md에서 T-015
  Done 처리 → `backup/main-accidental-merge` 삭제. 클라이언트 공유 2건: ready가
  0.35~0.5초 뒤 도착하도록 바뀐 점, 재생 재개 판정 규칙 2조건.

## 2026-07-25T19:06:19+0900 PR #11 머지·Done 처리 — 남은 수동 확인 명시

- Done: PR #11이 `dev`에 머지되어(`c5d2eb8`) T-015의 코드·테스트·계약 문서가 모두
  통합됨. 머지 후 `dev`에서 베이스라인 재확인 — `uv run pytest -q` **147 passed**,
  `uv run ruff format --check .`/`ruff check .`/`mypy src`(33 files) 클린.
  `docs/tasks.md`에서 Now → Done으로 이동.
- Decided: 브라우저에서 사람이 마이크로 끼어드는 최종 확인은 이 태스크의 완료
  조건에서 제외. 마이크 권한이 필요한 사람 개입 절차라 자동화 대상이 아니고,
  서버 동작은 실모델 4라운드 검증과 하네스 node 검사로 이미 고정되어 있음.
  남은 것은 사용자가 임의 시점에 수행하는 UX 눈확인이며, 결과가 서버 계약을
  바꾸면 새 태스크로 등록한다.
- Next: 클라이언트 공유 2건은 여전히 미완 — ready가 0.35~0.5초 뒤 도착하도록
  바뀐 점, 재생 재개 판정 2조건(새 interaction_id AND input_audio.ended 이후).
  `backup/main-accidental-merge` 원격 브랜치 삭제도 남아 있음.

## 2026-08-27 T-018 후속 작업 제거 결정

- Decided: 서버 내부 발화 세대와 클라이언트의 `interaction_id`·발화 종료 시점
  필터를 현재 완화책으로 유지합니다. 이미 전송된 옛 응답이 발화 시간보다 더
  늦게 도착하는 드문 경우는 수용하며, 공개 이벤트에 새 인과 표식을 추가하지
  않습니다. 이에 따라 T-018을 활성 task 목록에서 제거했습니다.
