# T-006 SessionRuntime 연결별 bounded 큐·backpressure·태스크 소유권

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-23T23:15:45+0900 SessionRuntime·프레임 제한 구현 완료

- Done: SessionRuntime(연결별 bounded in/out 큐, 단일 FIFO writer 태스크가 accept 이후 모든 송신 소유,
  자식 태스크 spawn/취소 회수, graceful flush(shutdown_grace 내 drain)/abort 폐기, typed 실패 전파),
  수명주기 통합(_receive가 socket 수신과 writer 실패를 동시 감시, assistant.closed는 flush로 전달 보장),
  transport 프레임 크기 제한(max_text/binary_frame_bytes 초과 시 디코딩 전 FrameTooLargeError → close 1009).
  changed: application/session_runtime.py(신규)·connection_lifecycle.py·ports.py, api/v1/websocket.py,
  api/app.py, 계약 문서(1009·프레임 제한 미합의 항목). 검증: ruff/mypy(29 files)/`uv run pytest -q` 63 passed.
- Decided: backpressure 정책 고정 — outbound 초과는 버퍼링 대신 연결 실패(1011)로 종료(실시간 오디오는
  지연 누적이 무의미), inbound는 put 대기(소켓 read에 자연 역압). Codex(xhigh) 초안 수정 없이 수용.
  FrameTooLargeError는 transport 정의를 application이 catch — WebSocketDisconnect와 같은 방향, 순환 의존
  회피 목적(ports로 옮기면 ports→api.v1.protocol과 순환 구조).
- Next: pre-ADK 범위(T-003~T-006) 완료. T-007 ADK 어댑터는 사용자 리뷰·승인 후 착수.
