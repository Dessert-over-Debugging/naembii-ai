# T-008 음성 인터랙션 루프(오디오 왕복·활동 신호·턴 이벤트·interaction_id 발급)

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-25T02:48:54+0900 계획 코덱스 사전 리뷰·판정과 스코프 조정

- Done: 구현 계획 코덱스 사전 리뷰(read-only) 완료 — F-001~F-010(High 2·Medium 7·Low 1)
  전건 실코드·SDK 소스로 검증 후 수용. 주요 판정: barge-in "제외" 불가(계약 Phase 1
  Barge-in이 확정 상태 + Gemini 기본 동작이 중단 발생) → 최소 계약 준수 중단 처리를
  T-008에 포함, ADK LiveRequestQueue 무제한·입력 오디오 세션 캐시 무한 성장 확인
  (base_llm_flow.py:808) → bounded 서브클래스로 입력 큐 해결, SDK 캐시는 T-016 등록.
- Decided: 사용자 결정(2026-07-25)으로 T-012 선행 조건 해제(사용자가 별도 평가
  파이프라인 구축 예정). T-008 스코프 = 음성 루프 + 최소 중단 처리, T-015 = barge-in
  클라이언트 협조 완성 + ready/setupComplete 정렬, T-014 = 웹 테스트 하네스.
- Next: 구현(포트 확장→어댑터→수명주기→조립→테스트→문서) 후 코덱스 diff 리뷰 라운드.

## 2026-07-25T02:49:30+0900 음성 루프 구현 완료(코덱스 diff 리뷰 전)

- Done: ports에 AgentOutput 단일 출력 스트림(전사·오디오·턴 시작/완료/중단)과
  send_audio_chunk·start/end_user_activity 추가. 어댑터 — bounded 입력 큐
  (_BoundedLiveRequestQueue, live_input_queue_capacity=256, 초과 시 StreamError,
  close는 드레인 후 종료 신호), 오디오 추출·계약 형식 검증(audio/pcm rate=24000 외
  거부), 턴 추적(오디오가 턴을 열고 빈 턴 완료 무시·중단 시 동반 오디오 폐기),
  전사 중복 제거(델타 후 누적 최종본 → 빈 finished, Gemini 3.x 단발 최종본은 유지).
  수명주기 — 발화 상태 기계(IDLE/SPEAKING, 위반 1008, max_utterance_bytes 초과
  1009 INPUT_LIMIT_EXCEEDED), started의 client_context 검증·갱신, 출력 펌프가
  interaction_id 발급과 response.started→audio.started→binary(프레임 분할)→
  audio.ended→completed 순서 보장, 중단 턴 종단 이벤트 미전송, closed의 암묵적
  턴 종료. main — 민감 의존성 로거(google_adk·google_genai·websockets) 레벨 상한
  (dependency_log_level=WARNING), 오디오 계약 값 조립 주입(F-010).
  검증: `uv run pytest -q` 124 passed, ruff format/check·mypy(33 files) 클린.
  변경: config.yaml(max_utterance_bytes), config.py, ports.py, adk_agent_session.py,
  connection_lifecycle.py, main.py, 테스트 5파일, 계약 문서(응답 프레이밍·발화 입력
  규칙 섹션), tasks.md(T-015 재정의·T-016 등록).
- Next: 코덱스 diff 리뷰 라운드 → 판정·수정 → T-014 웹 하네스.

## 2026-07-25T03:04:02+0900 코덱스 diff 리뷰(2라운드) 판정·수정 완료

- Done: 2라운드 신규 5건 전건 수용·수정 — F-101(중단 후 잔여 어시스턴트 출력 미억제,
  medium) → 발화 종료까지 억제하는 _suppress_assistant_outputs 상태 도입(사용자 전사는
  통과, 델타 추적 초기화 포함); F-102(큐 만석 시 종료 신호 유실, medium) →
  _end_output_stream을 blocking put 폴백으로 변경 + 용량 1 종결 테스트; F-103/F-104
  (테스트 실효성, low) → _ConnectionFlow 직접 상태 검증·종료 시 마지막 오디오 선행
  테스트 추가; F-105(문서 정합, low) → 레지스트리 재조회 후 Last verified 2026-07-25,
  open question 담당 T-015로 정정. 1라운드 10건 중 9건 코덱스 확정(F-001은 F-101
  수정으로 완결). 부수 확인: 등록된 1.0.0에 전사 메시지 병합 완료(T-013 기록 갱신).
  검증: `uv run pytest -q` 126 passed, ruff format/check·mypy 클린.
- Decided: 중단 후 도착하는 취소된 턴의 전사 flush는 계약 규칙대로 폐기 유지(계약 변경
  없음). 억제 해제 시점은 발화 종료 신호 — 모델이 발화 종료 후에만 새 턴을 생성한다는
  Provider 동작에 근거.
- Next: 코덱스 검증 라운드(3) 확인 후 T-008 Done 처리.

## 2026-07-25T03:37:38+0900 코덱스 3라운드 반박 수용·재수정, 4라운드 전건 확정 — 완료

- Done: 3라운드에서 2건 반박(F-201·F-202 high) 검증 후 수용 재수정 —
  F-201(억제 해제가 클라이언트 발화 종료 신호에 의존 → 늦게 도착한 중단이 다음 정상
  턴을 폐기하는 레이스): 클라이언트 타이밍 의존을 제거하고 스트림 순서 근거로 전환.
  중단 시 어시스턴트 "전사만" 억제, 이후 이벤트의 새 오디오 도착(새 생성의 증거)이
  해제. 반복 중단 신호·발화 신호 부재 시나리오 테스트 추가.
  F-202(취소된 finally의 blocking put이 close 시간제한 우회 → 무한 대기): blocking
  삽입 제거, 큐를 실사용량+1로 만들어 종료 신호 전용 예약석 확보(_enqueue_output이
  qsize로 실사용량 강제, 초과 임계 동일). 만석+소비자 사망+close 무시 최악 경로에서
  close()가 제한 시간 내 종료하는 테스트 추가. F-203(low): utterance_bytes 초기화
  검증 실효화. 4라운드에서 3건 전건 확정, off-by-one·신규 회귀 없음 보고.
  검증: `uv run pytest -q` 127 passed, ruff format/check·mypy(33 files) 클린.
- Decided: barge-in 억제의 진실 원천은 클라이언트 신호가 아니라 Provider 스트림
  순서(중단 후 옛 턴 오디오는 오지 않음 + 계약상 클라이언트가 다음 audio.started 전
  binary 폐기) — T-015에서 클라이언트 협조 동작을 얹을 때도 이 불변식을 유지할 것.
- Next: T-008 Done. 커밋은 사용자 확인 후. 후속: T-015(barge-in 완성·ready 정렬),
  T-016(ADK 입력 캐시), T-011/T-012, 클라이언트 팀 계약 공유.

## 2026-07-25T12:02:49+0900 커밋 완료·PR 준비 — 세션 핸드오프

- Done: 작업 전체를 컨벤션(영어+한국어 한 줄, T-ID 없음, 사용자 단독 작성자)에 따라
  5개 커밋으로 정리 — 502b9f5(fix: readyz 복구), 0f53bf9(feat: 음성 루프),
  4b15217(test: 웹 하네스), 7e10dd3(docs: 계약 전사 병합 확인), 29e86a6(docs: 커밋
  규칙 명문화). 미푸시 범위의 기존 T-ID 커밋 메시지 4건 재작성(공유된 origin/dev
  히스토리는 제외). 커밋 규칙을 AGENTS.md·CLAUDE.md에 명문화. pre-commit 훅 전체
  통과·pytest 127 passed 확인 후 커밋.
- Decided: T-015 범위를 구체화(송신 큐 옛 턴 binary 선별 폐기, 하네스 barge-in
  레퍼런스 구현, ready/setupComplete 정렬, 실모델 시나리오 — tasks.md 반영).
  T-009는 "ADK 함수 등록"이 아니라 클라이언트 실행 대기 비동기 브리지임을 명시.
- Next: `git push -u origin feat/adk-runtime` 후 dev 대상 PR 생성(제목·본문 초안은
  사용자에게 전달됨, 총 14개 커밋). 클라이언트 팀 공유 3건: 전사 이벤트 추가,
  close code·발화 상한 정책, 브라우저 토큰 전달 방식 확인.
