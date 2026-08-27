# Naembii AI Test Guide

## 목적과 범위

이 디렉터리의 테스트는 `src` 아래의 실제 서비스 동작과 공개 계약을 검증합니다.
테스트 안에 운영 로직을 다시 구현하거나 테스트만 통과시키는 별도 동작을 만들지
않습니다.

## 테스트 작성 기준

- 기능을 추가하거나 변경할 때 정상 동작을 먼저 검증합니다.
- 사용자가 명시한 예외사항과 확정된 계약의 실패 경로를 함께 검증합니다.
- 저장소의 생성 AsyncAPI·계약 문서나 사용자 결정에 없는 오류 코드, 예외 동작과
  재연결 정책을 테스트가 임의로 정하지 않습니다.
- SwaggerHub와 SwaggerHub MCP는 계약 기준이나 테스트 입력으로 사용하지 않습니다.
- 버그를 수정할 때는 같은 문제가 다시 발생하면 실패하는 회귀 테스트를 추가합니다.
- 한 테스트는 하나의 관찰 가능한 동작을 검증하고 이름에 조건과 기대 결과를
  드러냅니다.
- 테스트 구조는 가능한 한 `src` 구조를 따라가며 unit, integration, contract의
  경계를 파일과 디렉터리 이름으로 구분합니다.

## 격리와 안정성

- 실제 Backend, ADK Provider, AWS와 외부 네트워크를 호출하지 않습니다. 명시적인
  인터페이스에 fake 또는 stub을 주입합니다.
- `monkeypatch`로 전역 상태를 바꾸기보다 생성자나 application wiring을 통한
  dependency injection을 우선합니다.
- 테스트 사이에 mutable 전역 객체, Runtime, Queue와 Task를 공유하지 않습니다.
- 임의의 `sleep`과 실행 순서에 의존하지 않고 고정된 입력과 명시적인 동기화를
  사용합니다.
- access token, 원본 음성, 실제 사용자 정보와 운영 credential을 fixture, snapshot,
  로그 또는 실패 메시지에 넣지 않습니다.
- WebSocket 정상 흐름은 text event 순서와 binary frame을 함께 검증하고, 동시성
  테스트는 사용자별 Runtime과 Queue가 분리되는지 확인합니다.

## 실행 방법

저장소 루트에서 전체 테스트를 실행합니다.

```bash
./test
```

파일이나 pytest 옵션을 그대로 전달할 수 있습니다.

```bash
./test tests/unit/modules/cooking_assistant
./test tests/unit/modules/cooking_assistant -k websocket
```

CI와 자동화에서는 `uv run pytest`를 직접 사용해도 됩니다. 두 실행 방식은 같은
`pyproject.toml`, `uv.lock`과 pytest 설정을 사용해야 합니다.
