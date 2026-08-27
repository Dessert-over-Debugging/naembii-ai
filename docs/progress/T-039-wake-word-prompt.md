# T-039 호출어 '뽀글아' 프롬프트·전사 안정화

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-27T22:55:22+0900 프롬프트에 호출어 정체성·오전사 허용 규칙 추가

- Done: `_ASSISTANT_ROLE_AND_RULES`에 [호출어] 섹션 추가 — 이름 '뽀글이'와
  대표 호출어 '뽀글아' 명시, 관측된 오전사 표기('뽀그라'·'보그라'·'오그라'·
  '뽀글라')를 문맥상 호출이면 되묻지 않고 호출로 이해, 자기 지칭은 항상
  '뽀글이'로 고정, 다른 낱말의 일부(예: '오그라들다')는 호출로 취급하지 않는
  오탐 방어 포함. 회귀 테스트 2건 추가
  (`uv run pytest tests/unit/modules/cooking_assistant/agent/` → 18 passed,
  전체 416 passed; 변경: agent/prompt.py, tests/.../test_prompt.py)
- Decided: 프롬프트가 유일한 지렛대 — Gemini Live 전사 설정(RunConfig·
  AudioTranscriptionConfig)에는 어휘 힌트 필드가 없어, issue #37의 "공식 미지원
  기능 추측 추가 금지"에 따라 Provider 설정 변경 없이 시스템 프롬프트로만
  고유어 문맥을 제공한다. 입력 전사 표기를 100% 강제하지 못한다는 한계는
  프롬프트 주석과 이 기록에 명시.
- Decided: 사용자 결정으로 T-037·T-038보다 우선 진행(로드맵 순서 변경,
  docs/tasks.md 반영).
- Next: 내부 테스트 하네스로 동일 발화 샘플의 변경 전·후 실전사 비교를 기록,
  정상·모호한 호출·위험 요청·도구 실패·클라이언트 명령 실패 시나리오 회귀
  확인, 결과를 이 파일과 issue #37에 남긴다.
