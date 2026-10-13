# T-046 Sulafat 음성 전환·뽀글이 대화 범위 완화와 배포

Append-only 실행 기록. 끝에만 추가하고 과거 엔트리는 수정하지 않는다.
정정은 `(corrects <timestamp>)`로 시작하는 새 엔트리로 남긴다.

## 2026-10-13T13:34:40+0900 음성·대화 범위 변경과 배포 착수

- Decided: 사용자 요청으로 공유 음성을 Kore에서 Sulafat로 전환하고 자기소개·기능
  설명·인사·요리 중 가벼운 대화를 허용한다. 조리 안전, 신뢰 문맥과 도구 결과
  확인 규칙은 유지한다. 기존 T-039 완료 이력은 변경하지 않는다.
- Done: 같은 모델의 Sulafat 임시 자기소개 샘플 생성에서 음성 수락·정상 턴 완료와
  대본 일치를 확인했다. 사용자 선택 근거는 대화의 임시 WAV 비교 결과다.
- Next: 단위·전체 검사와 실모델 행동 평가를 마친 뒤 main 빌드→dev 배포를 진행한다.
  prod 승격 범위는 사용자에게 확인 중이며 배포 증거를 뒤에 추가한다.

## 2026-10-13T13:39:12+0900 대화 범위 변경·평가 시나리오와 로컬 검증

- Done: 음성 설정·프롬프트·회귀 테스트·15개 수동 평가 시나리오와 ADR-0006을 추가했다.
  `UV_CACHE_DIR=/private/tmp/naembii-uv-cache uv run --no-sync pytest` → 437 passed,
  `uv run --no-sync mypy src` → 41 files 통과, `ruff format --check src tests scripts`
  → 67 files 통과, AsyncAPI `--check` → 최신 상태, 변경 파일 lint·pre-commit 통과.
- Decided: 기존 사용자 미커밋 변경인 `src/naembii_ai/config.py` 주석은 보존·커밋 제외한다.
  전체 로컬 lint/pre-commit의 E501은 이 주석(101자)에서만 발생했다. 배포 커밋의
  클린 checkout 전체 검사와 CI로 실제 이미지 입력을 별도 검증한다.
- Decided: 사용자가 dev와 prod 모두 배포하도록 명시했다. dev 합성 게스트 한 개로
  음성·도구 왕복을 확인하고 같은 digest를 prod로 승격한다. prod 제품 데이터는 변경하지 않는다.
- Next: 실제 Gemini 행동 평가와 PR CI 통과 뒤 dev 배포·기능 확인, prod 승격을 실행한다.

## 2026-10-13T13:44:00+0900 배포 음성 설정 우선순위 확인 경로 보강

- Done: 구현 커밋 `7e60007`을 작업 브랜치에 푸시했다. commit·push 훅 통과.
- Decided: ECS 실행 태스크의 음성 override는 저장소 설정만으로 확정할 수 없다.
  dev/prod 배포 단계에 해당 환경변수·secret 이름의 존재 여부만 출력해 실제 값이나
  자격증명을 노출하지 않고 Sulafat 이미지 기본값의 적용 근거를 확인한다.
  이미지 이외 태스크 설정을 변경하지 않는 기존 승격 정책은 유지한다.
- Next: 실제 배포 로그의 두 override 지표, 새 PRIMARY revision과 health/readiness,
  dev 음성·도구 왕복을 확인하고 prod 승격 결과를 기록한다.
