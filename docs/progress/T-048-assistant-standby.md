# T-048 호출어 대기 전환 도구와 서버 무음

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-10-26T14:40:00+0900 실현 가능성 검토와 설계 결정

- Decided: 사용자는 "알았어 종료"의 종료를 연결 종료가 아니라 호출어 대기(DORMANT) 복귀로 정의했고, 응답 음성은 필요 없다고 했다. 이어서 정해진 낱말이 아니라 모델이 대화를 마치려는 뜻을 판단하게 하라고 했다.
- Done: 지금 체감되는 대기는 앱의 follow-up 창(응답 완료 뒤 3초)과 작별 발화 때문임을 iOS·Android 코드로 확인했다. 서버에는 READY 유휴 종료가 없다.
- Done: 운영 어댑터로 실제 Gemini Live 실현 가능성 프로브를 돌렸다(배포 모델 `gemini-3.1-flash-live-preview`와 `gemini-3.8-live`, 표현당 3회). 종료 표현 21/21 호출, 비종료 표현 84/84 정상(잘못된 대기 전환 0), 호출 전 발화 0. 구버전 앱 실패 회신 뒤 3.1은 9/9 발화해 무발화를 모델에 맡길 수 없었다.
- Decided: 인자 없는 `assistant.standby`를 v1 tool.call에 더하고(계약 1.2.0), 서버는 tool.call을 큐에 넣는 순간 결과와 무관하게 그 응답과 다음 발화 전까지 음성·자막을 막는다. 사용자 발화 중 관측된 대기 전환은 옛 턴의 것으로 보고 발행하지 않는다. 노출 플래그와 능력 협상은 두지 않는다.
- Note: 이 엔트리의 시각은 수동 기재한 대략값이다. 프로브 원자료는 세션 스크래치에만 있고, 저장소에는 전사 없는 집계만 남긴다.

## 2026-10-26T16:35:37+0900 서버 구현과 실모델 평가

- Done: `AssistantStandbyToolCall`과 도구 설명(뜻으로 판단), 프롬프트 `[대기 전환]` 절과 실패 안내 예외 세 곳, 브리지의 발행 시점 무음·발화 중 관측 거절·미전송 오디오 폐기, 출력 펌프의 음성·자막 생략, 계약 문서·AsyncAPI 1.2.0 재생성, ADR-0008, 클라이언트 안내(tests/README)와 브라우저 하네스 처리를 추가했다.
- Validated: `uv run pytest -q -p no:cacheprovider` 473 passed, `uv run mypy src` 42 source files 이상 없음, `uv run ruff check .`·`uv run ruff format --check .` 통과, `uv run pre-commit run --all-files` 통과, `uv run python scripts/generate_cooking_assistant_asyncapi.py --check` 최신. 공식 AsyncAPI CLI는 로컬 Node 22라 실행하지 않았고 CI에서 확인한다.
- Validated: 최종 저장소 문구로 배포 모델에 10개 시나리오를 한 번씩 실행해 10/10 통과했다. 예시 밖 표현 두 개도 대기 전환을 호출했고(0.68~0.93초), 위험 시나리오는 대기 전환 대신 불을 끄라는 주의를 했다. 증거: `tests/manual/evaluation-results/assistant-standby-2026-10-26.json`, 시나리오: `tests/manual/assistant-standby-scenarios.md`.
- Decided: 사용자가 Google 호출을 최소화하라고 해서 최종 문구는 배포 모델에서 행당 1회만 실행했다. 시간 초과 시나리오는 실모델 대신 단위 테스트로 확인한다.
- Next: 독립 리뷰 반영, dev 브랜치 커밋·push. main 병합은 배포 경로 변경(T-041) 뒤 사용자가 정한다. iOS·Android 구현과 `gemini-3.8-live` 이행 시 재평가가 남는다.

## 2026-10-26T16:55:47+0900 독립 리뷰 반영

- Note: Codex MCP가 연결되지 않아(CONNECTION_CLOSED) 저장소 codex-review 대신 읽기 전용 하위 에이전트 리뷰를 돌렸다. 운영 코드의 심각한 결함은 없었고, 변이 시험으로 확인한 테스트 공백 두 개와 동작 공백 하나를 보고했다.
- Done: 발화 종료를 브리지에 알리는 배선이 테스트되지 않았다(지우면 실제 대기 전환이 전부 발화 중 관측으로 거절되는데 473개가 통과). 발화를 닫은 뒤 대기 전환이 나가는 수명주기 테스트를 추가했다.
- Done: 한 조각 안 프레임마다의 무음 재확인이 테스트되지 않았다. response.audio.started 직후 양보 사이에 대기 전환이 나가는 순서를 고정하는 테스트를 추가했다.
- Done: Provider가 말 턴을 나눠 보내는 중에 사용자가 호출어로 다시 말하면 숨긴 작별 인사의 남은 자막이 나갈 수 있었다. 브리지 begin_utterance가 수명주기의 진행 중 응답을 받아, 대기 전환 무음 중이면 그 응답을 끝날 때까지 계속 막게 했다(인자 response_in_progress를 open_interaction_id로 바꿈). 계약 문서·AsyncAPI 문구·ADR-0008에 반영했다.
- Validated: 세 가지 보호를 하나씩 지운 변이에서 새 테스트가 각각 실패하고 원본 복원을 확인했다. `uv run pytest -q -p no:cacheprovider` 477 passed, `uv run mypy src` 42 source files 이상 없음, `uv run pre-commit run --all-files` 통과, AsyncAPI 재생성 후 drift 없음.
- Next: dev 브랜치 커밋·push와 CI 확인.

## 2026-10-26T16:59:51+0900 dev 브랜치 반영과 CI

- Done: dev 브랜치에 커밋해 push했다(origin/dev fast-forward). main 병합과 배포는 하지 않았다.
- Validated: dev push CI 실행 40288910457 성공. pre-commit, AsyncAPI 생성 drift 검사, 공식 AsyncAPI CLI 6.0.2 검증, mypy, pytest가 모두 통과했다.
- Next: main 병합 시점은 사용자가 정한다(T-041 배포 경로 변경 뒤에는 main 병합이 곧 운영 배포). iOS·Android 구현은 별도로 남는다.

## 2026-10-27T00:39:24+0900 운영 배포 완료

- Done: 서버 구현(PR #48)이 main 빌드 `d14984d`에 담겨 `naembii-ai-prod:10`으로 운영에 배포됐다. 첫 자동 배포는 태스크 정의 태그 누락으로 실패했고(T-041), 워크플로를 고친 뒤 다시 배포했다. 배포 검증은 T-041 progress와 deploy/README §13에 있다.
- Note: 사용자가 Google 호출을 최소화하라고 해서 운영에서 실제 음성으로 대기 전환을 시험하지는 않았다. 서버 동작의 근거는 같은 소스의 main CI(40349502503) 테스트와 2026-10-26 실모델 평가다.
- Decided: 서버 범위는 완료로 닫는다. iOS·Android 처리는 사용자 결정으로 나중에 하며 T-049로 나눴다. 그때까지 구버전 앱은 `UNSUPPORTED_COMMAND`를 회신하고, 서버는 그 응답을 내보내지 않으며, 앱은 기존 follow-up 창이 끝나면 대기로 돌아간다(ADR-0008).
- Next: 배포 모델 `gemini-3.1-flash-live-preview`가 2026-11-17에 종료되므로 `gemini-3.8-live`로 옮길 때 대기 전환 평가를 다시 한다(T-050).
