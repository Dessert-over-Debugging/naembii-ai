# T-011 구조화 로깅 인프라

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-27T20:24:50+0900 core/logging.py 도입과 호출부 이전, 코덱스 3라운드

- Done: CloudWatch에 `ERROR ... cooking_assistant_connection_lifecycle` 한 줄만
  찍히던 원인을 확정했습니다. `main.py`가 `logging.basicConfig(level=...)`만
  호출해 기본 포맷(`%(levelname)s:%(name)s:%(message)s`)이 쓰였고, 수명주기
  로그는 실제 내용을 전부 `extra=`로 넘기고 있어 렌더링 대상이 아니었습니다.
  `error_code`·`correlation_id`·예외가 모두 버려지고 있었습니다.
- Done: `src/naembii_ai/core/logging.py` 신설 — structlog `ProcessorFormatter`
  기반 한 줄 JSON, 키 기반 redaction(중첩 재귀, 깊이 3), 메시지 없는 예외 요약
  (타입·모듈·프레임·원인 사슬만), contextvars 문맥(`scoped_log_context`는
  reset token으로 복원), `log_event` 헬퍼. 네 파일의 로그 호출부를 모두 이전.
- Done: `_CloseConnection`에 `diagnostic_message` 추가. 16개 raise 지점 전부
  고정 리터럴을 싣고 변수 보간은 없습니다. `exc_info`는 예상 못 한 실패
  경계에만 켰습니다(`except Exception`, 정리 실패, provider 스트림 예외).
- Decided: `correlation_id`·`user_id_hash`는 contextvars, `state`는 명시 인자로
  나눴습니다. `asyncio.create_task()`가 생성 시점 문맥을 복사하므로, state를
  contextvar에 두면 UPSTREAM_CONNECTING에서 만든 태스크가 계속 낡은 상태를
  찍습니다. 사용자 간 누출은 없지만 같은 연결 안에서 틀린 값이 남습니다.
- Decided: `AgentSessionFactory.start()` 포트에 식별자를 인자로 추가하지 않고
  어댑터가 로그 문맥에서 읽게 했습니다 — 포트 변경과 테스트 fake 수정을 피하고,
  `correlation_id`가 agent 태스크 생성보다 먼저 바인딩되므로 순서도 성립합니다.
- Decided: 서드파티 로그는 본문과 extra를 통째로 버리고 로거·레벨·연결
  문맥·예외 요약만 남깁니다. 처음에는 `%s` 서식만 남기려 했지만, `httpcore`가
  `f"{name} {args}"`로 예외 repr까지 완성해 넘기는 것을 확인해(코덱스 F-007)
  본문의 안전 여부를 판정하는 접근 자체를 버렸습니다.
- Done: codex-review 3라운드. 1라운드 6건(high 1·medium 1·low 4), 2라운드
  4건(high 1·medium 1·low 2), 3라운드 4건(high 1·medium 1·low 2) 전건 accepted,
  reject 없음. 마지막 라운드에서 전건 확인·신규 findings 0. 주요 수정:
  · 포맷터가 덧붙인 `record.message`가 extra로 새어 보간 본문이 재유입되던 경로
    차단(제가 직접 발견, 코덱스 미보고)
  · `ExtraAdder` 제거 — 외부 `extra={"_record": ...}`로 신뢰 판정을 위조할 수
    있었습니다. 진짜 레코드로 먼저 판정하는 `_add_trusted_extras`로 대체
  · 루트 핸들러 전부 비움 — 남은 핸들러가 원본 레코드를 따로 내보냈습니다
  · uvicorn 로거 NOTSET + access는 WARNING 고정(`--factory` 경로 포함)
  · `_record_failure` 6개 호출부에 조건별 문구와 exc_info 분리
- Done: `uv run ruff check .`·`uv run mypy src` 통과, `./test` 236 passed
  (브랜치 이전 213 + 신규 23).
- Next: T-026(Langfuse 연동). 커밋 1·2가 이 태스크의 범위입니다.
