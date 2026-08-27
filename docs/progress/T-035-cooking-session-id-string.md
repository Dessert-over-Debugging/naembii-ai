# T-035 요리 세션 ID를 UUID에서 문자열로 전환 (Backend PK Long 마이그레이션 대응)

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-08-24T16:31:18+0900 진단 검증, 코덱스 교차검증, 구현 완료

- Done: 백엔드 보고(PK UUID→Long 전환 후 `session.attach`가 즉시 close 1008,
  무한 재연결) 원인 검증 — 요청받은 2곳이 아니라 3곳이 UUID 타입: ①
  `api/v1/protocol/client_events.py` `SessionAttachPayload`(1008 직접 원인), ②
  `adapters/backend_bootstrap.py` `_SessionWire`(수정 시 1011로 전이), ③
  `domain/session_context.py` `BootstrapSession`(②와 같은 try라 겉증상 동일 1011).
- Done: codex-review 진단 교차검증 1라운드 — C1~C4 전부 Confirmed, 신규 F-001
  (수동 하네스 UUID 전제) medium 수락, F-002(계약 변경 의무: Swagger 확인·실패
  경로·수직 회귀) medium 수락, F-003(NonEmptyString 과약) low 부분 수락(길이
  상한 64만, 형식 문법은 백엔드 소유라 미채택).
- Done: 3개 경계에 `CookingSessionId`(str, 1~64자) 도입, 테스트 픽스처 6파일
  갱신 + 회귀 8건("606" 통과·JSON 숫자/빈값/65자 거부·attach→bootstrap→attached
  수직 왕복), 하네스 숫자 ID(601~608, 레거시 UUID 병행) 전환, 계약 문서 2건 갱신.
  `uv run pytest` → 409 passed; ruff format·check, mypy, pre-commit 전부 통과.
- Blocked: SwaggerHub 등록 명세 재확인 불가(registry 정의 조회 404) — 업스트림
  스키마의 uuid 형식 잔존 여부와 백엔드 응답의 문자열/숫자 직렬화는 백엔드 팀
  확인 필요(계약 문서 open questions에 기록).
- Next: codex-review 검증 라운드 → 커밋·PR(base dev).

## 2026-08-24T16:35:02+0900 codex-review 검증 라운드 수렴

- Done: 코덱스 검증 라운드(같은 스레드, 읽기 전용) — C1·C2·C3 수정, F-001·F-002
  반영, F-003 부분 채택(길이 상한만) 전부 Confirmed. 변경 범위 내 회귀 0건,
  UUID 파싱 재유입·프롬프트/로그 노출·ADK/Langfuse 문자열 처리 이상 없음 확인.
- Next: 사용자 승인 시 커밋·PR(base dev). 신규 progress 파일은 untracked라
  스테이징에 포함할 것.

## 2026-08-24T17:04:36+0900 dev Swagger 실측으로 계약 정정 — wire는 int64 숫자

- Done: 팀 공유 dev Swagger(https://api-dev.naembii.com/v3/api-docs) 실측 —
  bootstrap 요청 cookingSessionId와 응답 session.cookingSessionId·recipeId·
  recipe.recipeId 모두 int64 JSON **숫자**(문자열 아님), verifiedUserId는 UUID
  문자열 유지. 최초 보고("숫자 문자열")가 REST 쪽에선 부정확했고 recipeId
  마이그레이션은 보고에 누락돼 있었음.
- Done: 어댑터 재정렬 — wire 모델 int64(세션·레시피 ID), 요청은 int 변환 전송
  (숫자 아니면 HTTP 호출 없이 실패), 도메인은 문자열 유지(경계 변환). WS attach는
  문자열 계약 유지. 하네스 bootstrap 응답을 숫자(세션 601~·레시피 101~)로 전환,
  레거시 UUID 픽스처 제거. 계약 문서 2건 재갱신(REST 표현 open question 해소,
  iOS 문자열 직렬화 확인은 잔존). `uv run pytest` → 410 passed; ruff·mypy·
  pre-commit 통과.
- Next: codex-review 재검증 라운드 → 사용자 승인 시 커밋·PR(base dev).

## 2026-08-24T17:10:35+0900 백엔드 팀 확인 반영 — wire ID를 숫자·문자열 겸용으로 정정

- Done: (corrects 직전 엔트리의 int64 단정) 백엔드 팀 확인(사용자 경유) —
  명세 표기는 int64지만 런타임은 ID를 문자열로 변환해 다루며 문자열 수신도
  된다고 함. int64 전용 wire와 요청 int 변환을 철회하고, wire ID를 "int64
  숫자 또는 그 문자열"을 문자열로 정규화하는 `_WireId`(1~64자, bool 차단)로
  정정. 요청은 받은 문자열 그대로 전송. 표기·실제 불일치는
  backend-internal-api.md open question으로 이관(백엔드 소유).
- Done: 테스트 정정 — 숫자 응답·문자열 응답 각각 성공, null/bool/소수/빈
  문자열/65자 거부, 요청 본문 문자열 전송 확인. `uv run pytest` → 411 passed;
  ruff·mypy·pre-commit 통과. int64 전제로 돌던 코덱스 라운드는 중단 후 새
  전제로 재요청.

## 2026-08-24T17:14:18+0900 (corrects 2026-08-24T17:04:36+0900) 코덱스 최종 라운드 low 3건 반영

- Done: 17:04:36 엔트리의 "wire는 int64 숫자·요청 int 변환" 판단은 백엔드
  런타임 확인으로 철회됐음을 정정 표식과 함께 명시(17:10:35 엔트리의 정정
  표식이 형식 규칙을 지키지 않아 본 엔트리로 보완 — 코덱스 F-003).
- Done: 코덱스 최종 검증 라운드 — 전제 정정 후 delta 전건 일관 확인, low 3건
  전부 수락·반영: F-001 숫자 수용을 int64 범위로 제한(+경계 테스트 2건),
  F-002 하네스 stub의 낡은 int64 주석 정정, F-003 본 엔트리. `uv run pytest`
  → 414 passed; ruff·mypy 통과.
- Next: 사용자 승인 시 커밋·PR(base dev). iOS의 attach 문자열 직렬화 확인은
  클라이언트 팀 몫(계약 문서 open question).

## 2026-08-24T17:30:20+0900 사용자 결정: wire 숫자 겸용 철회, 문자열 단일 계약으로 확정

- Decided: 사용자 검토에서 `_normalize_wire_id`(int64 숫자 겸용 보험) 제거 결정
  — 백엔드가 문자열 전송을 확인했으므로 죽은 분기이며, dev 실왕복에서 즉시
  검증 가능하다는 판단. wire는 문자열(1~64자) 단일 계약.
- Done: 겸용 로직·경계 테스트 제거, bootstrap 응답 fixture·하네스 응답을 숫자
  문자열로 통일(레시피 PK "101"~), 계약 문서에서 겸용 정책 서술을 문자열
  확정으로 정정(백엔드 OpenAPI int64 표기는 백엔드 정정 대상 open question).
  `uv run pytest` → 409 passed; ruff·mypy·pre-commit 통과.
- Next: 커밋 → dev 대상 PR 생성(사용자 승인 완료).

## 2026-08-24T17:31:13+0900 커밋·PR 생성

- Done: fix 커밋 `4fceee3`(src 4·테스트 9·하네스 2·계약 문서 2) + docs 커밋
  `2cf7b15`(tasks·progress) 푸시, [PR #34](https://github.com/Dessert-over-Debugging/naembii-ai/pull/34)
  생성(base `dev`). 푸시 훅(mypy·pytest) 통과.
- Next: PR 리뷰·머지 → dev 실왕복 검증(iOS의 attach 문자열 직렬화 확인 포함)
  → prod 승격 준비. 머지 후 tasks.md Done 이동.

## 2026-08-24T17:36:05+0900 코덱스 머지 게이트 통과, PR 리뷰 댓글 게시

- Done: 코덱스 최종 라운드(커밋된 전체 diff, base dev 7a4e830) — CRITICAL·
  high·medium 0건, low 1건(하네스 stub의 숫자 요청 관용)은 프로덕션 무관·코드
  주석으로 의도가 문서화되어 수정 없이 수용. "머지 안전" 판정.
- Done: 리뷰 요약과 머지 가능 판정을 [PR #34 댓글](https://github.com/Dessert-over-Debugging/naembii-ai/pull/34#issuecomment-5392696462)로
  게시.
- Next: 팀 머지 → dev 실왕복 검증(iOS attach 문자열 직렬화 확인) → prod 승격.

## 2026-08-27 병합·production 승격 확인 후 완료 처리

- Done: PR #34가 merge commit `dc92251`로 `dev`에 병합됐고, PR #35가 merge
  commit `6d8d8d9`로 `main`에 병합됐다. 구현 커밋 `4fceee3`과 계약·테스트 변경이
  현재 기본 브랜치에 모두 포함돼 있다.
- Done: 2026-08-24 수동 production 승격 workflow run `32737339349`가 성공했고,
  release `v0.1.1`이 생성됐다. 승격된 `main`에는 숫자 문자열 cooking session ID
  지원이 포함된다.
- Decided: AI 서버의 ID 마이그레이션 구현·검증·병합·배포 범위가 끝나 T-035를
  Done으로 이동한다. iOS가 `session.attach` 값을 JSON 문자열로 보내는지 확인하는
  항목은 공개 계약의 클라이언트 확인 사항으로 유지하며 서버 구현 완료를 막지 않는다.
