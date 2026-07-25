# T-013 실시간 전사 이벤트(사용자 발화·AI 응답 transcript 라이브 전송)

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-24T23:30:06+0900 계약 1.1.0 등록·전사 파이프라인 구현 완료

- Done: SwaggerHub `asm-308/naembii-cooking-assistant-realtime` 1.1.0 additive 등록
  (`input_audio.transcript`·`response.transcript`, payload {text, finished}, 1.0.0 보존 확인).
  서버 구현 — 프로토콜 모델 2종+union 등록, ports에 AgentTranscript·AgentSession.transcripts() 추가,
  ADK 어댑터가 run_live 이벤트의 input/output_transcription을 방어적으로 추출해 bounded 큐
  (AgentSettings.live_output_queue_capacity, 초과 시 AgentSessionStreamError)로 노출, lifecycle이
  runtime.spawn 전사 펌프로 공개 이벤트 변환. 계약 문서 1.1.0 섹션 갱신·open question 해소.
  검증: ruff/mypy(33 files)/`uv run pytest -q` 104 passed.
- Decided: 전사 이벤트는 binary audio와 동일하게 interaction_id 없이 순서 연관(additive 호환,
  T-008 이전 구현 가능 목적). assistant.closed는 서버 텍스트 이벤트의 종단 — 정리 경로가 에이전트
  close 후 펌프 완료를 shutdown_grace 내에서 대기해 마지막 전사의 선행을 보장. 전사는 민감정보로
  로그·영속 저장 금지(전달만).
- Codex 리뷰(read-only, 미커밋 diff): medium 1(펌프-종료 순서 race) → 수용 수정, 검증 라운드 확정.
  실사용 전사는 T-008이 클라이언트 오디오를 Provider로 전달하는 시점부터 흐름. 클라이언트 팀에
  1.1.0 additive 변경 공지 필요(계약 문서에 공유 대기로 기록).
- Next: T-012(프롬프트 평가) → T-008(음성 루프, 전사 실사용 개시).

## 2026-07-24T23:43:24+0900 계약 버전 운영 변경 — 단일 1.0.0 유지

- Decided: 사용자가 SwaggerHub에서 1.1.0을 수동 삭제하고 draft 단계에서는 단일 버전 1.0.0만
  유지하기로 함. 조회로 확인한 현재 1.0.0에는 전사 메시지가 없어, 전사 이벤트를 1.0.0 정의에
  병합 재등록해야 서버 구현과 레지스트리가 다시 일치함. (상태: 재등록 대기)
- Done: 계약 문서 기준 버전을 1.0.0으로 정정하고 재등록 필요 상태를 기록. 시퀀스 다이어그램에
  전사 흐름(입력·출력 전사, RunConfig 전사 활성화, closed 이전 마지막 전사 전달 보장) 반영.
- Next: 1.0.0에 전사 메시지 병합 재등록(사용자 확인 후), 클라이언트 팀 공유.

## 2026-07-25T03:04:02+0900 1.0.0 병합 재등록 완료 확인

- Done: 레지스트리 조회로 등록된 1.0.0에 전사 메시지(InputAudioTranscript·
  ResponseTranscript·TranscriptPayload, sendServerMessages 포함)가 병합되어 있음을 확인.
  서버 구현과 레지스트리 정합 회복. 계약 문서 상태를 "공유 대기"로 갱신(Last verified
  2026-07-25).
- Next: 클라이언트 팀 공유.
