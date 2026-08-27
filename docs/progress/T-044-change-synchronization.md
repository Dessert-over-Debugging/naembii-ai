# T-044 커밋·PR task/progress 동기화 규칙 구축

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-27T20:15:13+0900 저장소 워크플로 동기화 완료

- Done: `naembii-change-sync` 스킬과 root `AGENTS.md` 강제 규칙 추가, 결정 근거를 ADR-0005에 기록 (`.claude/skills/naembii-change-sync/SKILL.md`, `AGENTS.md`, `docs/adr/0005-commit-pr-document-synchronization.md`).
- Done: T-036~T-040 실행 순서와 T-041~T-043 Later 매핑을 `docs/tasks.md`에 반영. GitHub #37·#38 생성, #31·#32·#33 본문 보강, #5·#12·#19·#20·#36에 Later 매핑 기록.
- Done: `uv run python /Users/wjm/.codex/skills/.system/skill-creator/scripts/quick_validate.py .claude/skills/naembii-change-sync` → `Skill is valid!`.
- Done: `uv run pre-commit run --all-files` → 10 hooks passed; `uv run mypy src` → 40 source files, no issues; `uv run pytest` → 409 passed, 5 dependency deprecation warnings.
- Decided: 커밋·PR 직전 task 상태, append-only 증거, durable docs, 연결된 GitHub 이슈를 한 번에 맞춘다 — adr: `docs/adr/0005-commit-pr-document-synchronization.md`.
- Next: 로드맵 1순위 T-036 Swagger API 명세 연결·현행화를 시작한다.

## 2026-08-27T20:15:40+0900 검증 집계 정정

- Decided: (corrects 2026-08-27T20:15:13+0900) pre-commit은 10개가 아니라 12개 hook이 전부 통과했다. mypy와 pytest 결과는 기존 기록과 같다.
