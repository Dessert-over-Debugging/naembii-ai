# API 계약 생성·공개 운영

요리비서 WebSocket v1은 코드에서 생성한 AsyncAPI를 저장소와 GitHub로 공개합니다.
SwaggerHub와 SwaggerHub MCP는 사용하지 않습니다. FastAPI의 OpenAPI와 WebSocket
AsyncAPI는 표현 대상과 공개 위치가 서로 다릅니다.

## 소유권과 공개 링크

| 대상 | 원본 | 공개 위치 |
| --- | --- | --- |
| HTTP `/healthz`·`/readyz` | FastAPI route와 response model | local의 `/docs`·`/openapi.json`(development는 2026-10-26부터 중지) |
| WebSocket text event payload | Pydantic protocol model | 생성 AsyncAPI |
| 공개 text event 목록 | `ClientTextEvent`·`ServerTextEvent` union | 생성 AsyncAPI operation |
| WebSocket 경로·PCM·close code | capability 코드 상수 | 생성 AsyncAPI extension과 channel |
| 이벤트 순서·생명주기 의미 | 계약 문서와 생성기의 수동 metadata | 계약 문서·생성 AsyncAPI |

- 저장소 산출물:
  `docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml`
- 팀 공유용 안정 링크:
  `https://github.com/Dessert-over-Debugging/naembii-ai/blob/main/docs/specs/cooking-assistant-websocket-v1.asyncapi.yaml`
- 상세 의미 계약:
  `docs/contracts/cooking-assistant-websocket-v1.md`

생성 YAML을 직접 고치지 않습니다. 코드와 생성 YAML이 다르면 코드가 기준이며,
생성기를 다시 실행해 YAML을 갱신합니다. GitHub `main`이 공개 게시 위치이므로 별도
외부 게시 계정, 토큰, 동기화 workflow가 필요하지 않습니다.

## 계약 변경 방법

### payload 필드 변경

`src/naembii_ai/modules/cooking_assistant/api/v1/protocol/`의 Pydantic 모델을
수정합니다. 필드 타입, 필수 여부, 길이·수치 제약과 class docstring이 생성 schema에
반영됩니다.

### text event 추가·삭제

이벤트 class를 선언하거나 삭제하는 것만으로는 공개 계약이 바뀌지 않습니다.
사람이 방향별 union을 명시적으로 수정해야 합니다.

- 클라이언트→서버: `ClientTextEvent`
- 서버→클라이언트: `ServerTextEvent`

생성기는 두 union의 discriminator variant만 공개합니다. 따라서 실수로 선언된 class가
자동으로 외부 계약에 들어가지 않습니다.

### 경로·오디오·close code 변경

- 경로: `api/v1/contract.py`
- PCM: `api/v1/protocol/audio.py`
- close code: `application/connection_lifecycle.py`의 공개 상수

이 값은 생성기가 직접 import합니다. 공개 의미나 호환성이 달라지면 생성기 metadata,
계약 문서, 성공·실패 테스트도 같은 변경에서 갱신합니다.

## 로컬 생성과 pre-commit

명시적으로 생성하려면 저장소 루트에서 실행합니다.

```bash
uv run python scripts/generate_cooking_assistant_asyncapi.py
```

관련 코드나 생성 YAML을 commit하려 하면 pre-commit hook도 같은 명령을 실행합니다.
생성 결과가 달라지면 hook이 commit을 멈추므로 YAML diff를 검토하고 직접 staging한 뒤
다시 commit합니다. hook은 계약 변경을 숨기지 않도록 `git add`를 대신하지 않습니다.

수정 없이 drift만 확인하려면 다음 명령을 사용합니다.

```bash
uv run python scripts/generate_cooking_assistant_asyncapi.py --check
```

## CI 검증

PR과 `main`·`dev` push의 CI는 다음 순서로 검사합니다.

1. pre-commit 전체 hook 실행 — 필요한 생성 변경이 있으면 실패
2. 생성기 `--check` — 커밋된 YAML과 현재 코드가 같은지 확인
3. Node 24에서 고정된 공식 AsyncAPI CLI로 규격 검증
4. mypy와 전체 pytest

문서는 현재 공식 minor인 AsyncAPI 3.1.0을 사용합니다. CI는 오류 수준의 규격 위반을
실패시키며, 이후 사양 major 상승은 호환성과 공개 렌더러를 별도로 검토한 변경에서
수행합니다.

## FastAPI HTTP 문서 접근 정책

| 환경 | `/docs`·`/redoc`·`/openapi.json` | `/healthz`·`/readyz` |
| --- | --- | --- |
| local·test·development·staging | 활성 | 활성 |
| production | 비활성(404) | 활성 |

이 표는 현재 코드가 보장하는 정책이며, 운영도 이 코드를 포함한 main 빌드로 돌고
있습니다. production 배포는 main 머지 시 자동으로 이뤄집니다(ADR 0009).

production에서 HTTP 문서를 꺼도 health/readiness endpoint와
`/v1/ai/realtime` WebSocket route는 없어지지 않습니다. 협업에 필요한 WebSocket
계약은 GitHub의 생성 AsyncAPI를 사용합니다.

## 버전 정책

이번 코드 생성 재기준선은 WebSocket API 1.1.0입니다. 폐기된 SwaggerHub 1.0.0
등록본과 내용이 다르므로(세션 ID 제약 완화, 종료 코드·런타임 의미 공개) 같은
번호를 재사용하지 않고 minor를 올려, 기존 1.0.0 소비자가 재비교하도록 신호를
줍니다. 이후 변경은 다음 원칙을 따릅니다.

- 설명 정정이나 호환 가능한 제약 완화: patch
- 기존 클라이언트가 무시할 수 있는 이벤트·필드 추가: minor
- 필수 필드 추가, 필드 삭제·재해석, 순서·종료 의미의 파괴적 변경: 새 major와
  `/v2` 전송 경계

버전 변경도 코드, 생성 AsyncAPI, 계약 문서와 클라이언트 공유 기록을 같은 변경으로
처리합니다.
