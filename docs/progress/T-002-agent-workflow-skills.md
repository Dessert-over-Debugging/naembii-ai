# T-002 에이전트 워크플로 스킬 4종 구축

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-07-23T15:20:00+09:00 스킬 4종 작성과 워크로그 구조 확정

- Done: `.claude/skills/`에 naembii-tasks / naembii-progress / naembii-docs /
  codex-review 작성 (changed: .claude/skills/*/SKILL.md, docs/tasks.md,
  docs/adr/0001-agent-workflow-skills-and-worklog.md, docs/README.md, CLAUDE.md)
- Decided: 스킬 보류 결정 해제(사용자 승인, 워크플로 전용 4종 한정) —
  adr: docs/adr/0001-agent-workflow-skills-and-worklog.md
- Decided: progress는 전역 파일 대신 태스크별 append-only 파일
  (docs/progress/T-NNN-*.md) — 전역 파일의 EOF 병합충돌 집중과 archive 규칙의
  append-only 모순을 회피. codex-review 기본 base는 main 하드코딩이 아니라
  통합 브랜치(현재 dev) merge-base 기준. Codex 심층 논의 결과 반영
- Next: Codex 라운드 2 검증 반영 후 pre-commit 확인, T-001에 codex-review 첫 적용

## 2026-07-23T15:49:51+0900 Codex 검증 라운드 완료 및 최종 확정

- Done: Codex 리뷰 3라운드(설계 논의 → F-001~F-009 보고 → 수정 검증) 완료.
  F-001~F-004, F-006~F-009 confirmed, 잔존 F-010(naembii-docs 트리 주석의
  append-only 표현) 정리로 전 파일 GO. 검증:
  `uv run pre-commit run --files CLAUDE.md docs/... .claude/skills/...` →
  merge-conflict / private-key / end-of-file / line-ending /
  trailing-whitespace 모두 Passed
  (changed: .claude/skills/{naembii-tasks,naembii-progress,naembii-docs,codex-review}/SKILL.md,
  docs/{tasks.md,README.md,adr/0001-agent-workflow-skills-and-worklog.md}, CLAUDE.md)
- Decided: 스킬 이름은 짧은 네임스페이스형(naembii-*, codex-review) 유지,
  장시간 호출 background 대기 지침 유지, 템플릿 SKILL.md 인라인 유지 —
  Codex가 라운드 2에서 세 건 모두 동의
- Next: T-001(WebSocket 계약) 작업에 codex-review 첫 적용
