# syntax=docker/dockerfile:1

# 배포 이미지 두 종류를 한 파일에서 만듭니다. 빌드할 stage는 --target으로 고릅니다.
#
#   production    서비스만 담습니다. 실서비스용입니다.
#   internal-test 서비스 + 테스트 하네스. iOS 내부 테스트용입니다
#                 (docs/adr/0002-internal-test-deployment-on-ecs.md).
#
# 두 이미지의 차이는 `tests/manual/` 세 파일뿐이고, 그 차이가 곧 보안 경계입니다 —
# 하네스는 JWT를 발급하는 토큰 발급기라 실서비스 이미지에 들어가면 안 됩니다.
# 나머지(파이썬·의존성·config.yaml)는 완전히 같고, 환경별로 달라지는 값은
# 이미지가 아니라 배포 환경이 환경변수·Secret으로 주입합니다.
#
# internal-test는 하나의 ECS Task 안에서 두 컨테이너가 같은 이미지를 서로 다른
# command로 실행합니다.
#   ai-server : /app/.venv/bin/naembii-ai
#   harness   : /app/.venv/bin/python -u /app/tests/manual/harness_server.py
#
# 빌드 컨텍스트는 항상 저장소 루트입니다(COPY 경로가 루트 기준).
#   docker buildx build -f deploy/Dockerfile --target production .
# 제외 목록은 컨텍스트 루트의 .dockerignore가 소유합니다. 이 파일 옆에
# Dockerfile.dockerignore를 두는 방식은 BuildKit에서만 동작해서, 레거시
# 빌더로 빌드하면 조용히 무시되고 로컬 비밀값이 이미지에 들어갑니다.

ARG PYTHON_VERSION=3.12
# uv 버전을 고정해야 같은 커밋이 항상 같은 방식으로 빌드됩니다.
ARG UV_VERSION=0.9.22

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# ---------------------------------------------------------------------------
# builder — 잠긴 의존성으로 /app/.venv를 만듭니다. 런타임 이미지에는 남지 않습니다.
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

COPY --from=uv /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    # 캐시 마운트와 레이어 사이에 하드링크를 걸 수 없으므로 복사로 설치합니다.
    UV_LINK_MODE=copy \
    # 베이스 이미지의 Python만 쓰고 빌드 중 인터프리터를 내려받지 않습니다.
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# 의존성만 먼저 설치합니다. 소스만 바뀐 커밋은 이 레이어를 그대로 재사용합니다.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    uv sync --locked --no-dev --no-install-project --no-editable

COPY pyproject.toml uv.lock ./
COPY src ./src

# 서비스 자신을 설치합니다. --no-editable이라 런타임 이미지는 src/를 필요로 하지 않습니다.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ---------------------------------------------------------------------------
# runtime-base — 두 이미지가 공유하는 실행 환경입니다. 직접 빌드하지 않고
# 아래 production·internal-test가 이 stage를 이어받습니다. uv와 빌드 캐시는
# 여기에 들어가지 않습니다.
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime-base

# 컨테이너를 root로 실행하지 않습니다.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

ENV PATH="/app/.venv/bin:${PATH}" \
    # 로그가 CloudWatch로 즉시 흐르도록 버퍼링을 끕니다.
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY --from=builder --chown=app:app /app/.venv /app/.venv

# 설정은 실행 디렉터리 기준 상대경로로 읽으므로 WORKDIR에 둡니다(src/naembii_ai/config.py).
# 비밀값과 환경별 값은 이미지가 아니라 배포 환경이 환경변수로 주입합니다.
COPY --chown=app:app config.yaml ./config.yaml

USER app

# 실제 노출은 배포 정의가 정합니다. 여기 값은 문서 목적입니다.
EXPOSE 8000

CMD ["naembii-ai"]

# ---------------------------------------------------------------------------
# internal-test — 위에 테스트 하네스를 얹습니다. 하네스는 토큰을 발급하고
# 백엔드를 대신하므로 이 stage는 내부 테스트 배포에서만 씁니다(ADR 0002).
# ---------------------------------------------------------------------------
FROM runtime-base AS internal-test

# 하네스는 자기 파일 옆에서 목업 데이터와 페이지를 읽습니다.
# COPY는 빌드 컨텍스트에서 실행되므로 위의 USER와 무관하며, 소유자는 --chown이 정합니다.
COPY --chown=app:app \
    tests/manual/harness_server.py \
    tests/manual/mock_recipes.json \
    tests/manual/harness.html \
    ./tests/manual/

# 하네스 컨테이너가 CMD를 덮어써서 이 포트로 뜹니다.
EXPOSE 8800

# ---------------------------------------------------------------------------
# production — runtime-base 그대로입니다. 하네스가 없다는 것이 이 stage의 내용입니다.
#
# 이 stage를 파일 마지막에 두는 이유는 --target 없이 빌드했을 때 docker가
# 마지막 stage를 만들기 때문입니다. 실수로 타깃을 빠뜨리면 토큰 발급기가 없는
# 쪽이 나오는 편이 안전합니다.
# ---------------------------------------------------------------------------
FROM runtime-base AS production
