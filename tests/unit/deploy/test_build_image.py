"""`deploy/build-image`의 안전장치가 실제로 걸리는지 검증합니다.

이 스크립트가 틀리면 되돌릴 수 없는 산출물이 나갑니다 — ECR 태그는 immutable이라
잘못 올린 이미지는 고칠 수 없고, 하네스가 든 이미지가 실서비스 저장소에 들어가면
누구나 토큰을 만들 수 있습니다. 그래서 정상 경로보다 **거절 경로**를 주로
검증합니다.

스크립트는 `.py`가 아니라 실행 파일이라 경로로 직접 읽어 들입니다.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPOSITORY_ROOT / "deploy" / "build-image"


@pytest.fixture(scope="module")
def build_image() -> ModuleType:
    """실행 스크립트를 모듈로 읽어 함수 단위로 검증할 수 있게 합니다."""
    loader = importlib.machinery.SourceFileLoader("build_image", str(SCRIPT_PATH))
    spec = importlib.util.spec_from_loader("build_image", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture
def worktree(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str, bool], None]]:
    """git 조회를 대신해 작업 트리 상태를 고정합니다."""

    def set_state(commit: str, dirty: bool) -> None:
        def fake_capture(command: list[str]) -> str:
            if command[:2] == ["git", "rev-parse"]:
                return commit
            if command[:2] == ["git", "status"]:
                return " M src/naembii_ai/main.py" if dirty else ""
            raise AssertionError(f"예상하지 못한 명령: {command}")

        monkeypatch.setattr(build_image, "_capture", fake_capture)

    yield set_state


def _completed(
    returncode: int, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    """`_probe`가 돌려주는 형태의 결과를 만듭니다."""
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


# --------------------------------------------------------------------------
# 산출물 경계 — 타깃과 저장소의 대응은 명령행에서 바꿀 수 없어야 합니다.
# --------------------------------------------------------------------------


def test_each_target_has_its_own_repository(build_image: ModuleType) -> None:
    """하네스가 든 이미지와 실서비스 이미지가 같은 저장소를 쓰지 않습니다."""
    repositories = build_image.REPOSITORY_BY_TARGET
    assert repositories["production"] != repositories["internal-test"]
    assert len(set(repositories.values())) == len(repositories)


def test_targets_match_the_dockerfile_stages(build_image: ModuleType) -> None:
    """스크립트가 아는 타깃이 Dockerfile에 실제로 있는 stage여야 합니다."""
    dockerfile = (REPOSITORY_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    for target in build_image.REPOSITORY_BY_TARGET:
        assert f"AS {target}" in dockerfile


def test_repository_and_tag_cannot_be_overridden(build_image: ModuleType) -> None:
    """저장소·태그 재정의 수단이 다시 생기면 실패합니다.

    두 값을 사람이 고를 수 있으면 하네스 이미지를 실서비스 저장소에 올리거나,
    커밋과 다른 내용을 커밋 태그로 올리는 경로가 열립니다.
    """
    with pytest.raises(SystemExit):
        build_image._parse_arguments(["production", "--repository", "naembii-ai"])
    with pytest.raises(SystemExit):
        build_image._parse_arguments(["production", "--tag", "latest"])


# --------------------------------------------------------------------------
# 커밋 태그 — 태그가 이미지 내용을 가리키지 못하면 올리지 않습니다.
# --------------------------------------------------------------------------


def test_clean_worktree_is_tagged_with_the_commit(build_image: ModuleType) -> None:
    """깨끗한 트리에서는 태그가 곧 커밋입니다."""
    tag = build_image._resolve_tag(commit="abc1234", dirty=False, allow_dirty=False, pushing=True)
    assert tag == "abc1234"


def test_dirty_worktree_cannot_be_pushed(build_image: ModuleType) -> None:
    """커밋하지 않은 변경이 있으면 --allow-dirty를 줘도 올리지 못합니다."""
    for allow_dirty in (False, True):
        with pytest.raises(build_image.BuildError):
            build_image._resolve_tag(
                commit="abc1234", dirty=True, allow_dirty=allow_dirty, pushing=True
            )


def test_dirty_local_build_is_marked_in_the_tag(build_image: ModuleType) -> None:
    """로컬 확인용 더러운 빌드는 허용하되 태그로 드러냅니다."""
    tag = build_image._resolve_tag(commit="abc1234", dirty=True, allow_dirty=True, pushing=False)
    assert tag == "abc1234-dirty"


def test_dirty_local_build_needs_an_explicit_flag(build_image: ModuleType) -> None:
    """더러운 트리를 말없이 빌드하지 않습니다."""
    with pytest.raises(build_image.BuildError):
        build_image._resolve_tag(commit="abc1234", dirty=True, allow_dirty=False, pushing=False)


def test_worktree_changed_during_build_blocks_the_push(
    build_image: ModuleType, worktree: Callable[[str, bool], None]
) -> None:
    """빌드 중 파일이 저장되면 그 이미지는 커밋 태그로 나가지 못합니다."""
    worktree("abc1234", True)
    with pytest.raises(build_image.BuildError):
        build_image._assert_unchanged_since("abc1234")

    worktree("def5678", False)
    with pytest.raises(build_image.BuildError):
        build_image._assert_unchanged_since("abc1234")


def test_unchanged_worktree_allows_the_push(
    build_image: ModuleType, worktree: Callable[[str, bool], None]
) -> None:
    """빌드 전후가 같으면 통과합니다."""
    worktree("abc1234", False)
    build_image._assert_unchanged_since("abc1234")


# --------------------------------------------------------------------------
# ECR — 조회 실패를 "없음"으로 읽지 않고, immutable이 아니면 올리지 않습니다.
# --------------------------------------------------------------------------


def _repository_payload(*, mutability: str, scan_on_push: bool) -> str:
    """describe-repositories 응답에서 이 스크립트가 읽는 부분만 만듭니다."""
    return json.dumps(
        {
            "repositories": [
                {
                    "imageTagMutability": mutability,
                    "imageScanningConfiguration": {"scanOnPush": scan_on_push},
                }
            ]
        }
    )


def _patch_probe(
    build_image: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    result: subprocess.CompletedProcess[str],
) -> None:
    """조회 한 번을 고정된 결과로 대체합니다."""
    monkeypatch.setattr(build_image, "_probe", lambda command: result)


def test_mutable_repository_is_refused(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MUTABLE 저장소에서는 같은 태그가 다른 내용을 가리킬 수 있습니다."""
    _patch_probe(
        build_image,
        monkeypatch,
        _completed(0, _repository_payload(mutability="MUTABLE", scan_on_push=True)),
    )
    with pytest.raises(build_image.BuildError, match="MUTABLE"):
        build_image._require_immutable_repository("naembii-ai", "ap-northeast-2")


def test_immutable_repository_is_accepted(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """정상 저장소는 통과합니다."""
    _patch_probe(
        build_image,
        monkeypatch,
        _completed(0, _repository_payload(mutability="IMMUTABLE", scan_on_push=True)),
    )
    build_image._require_immutable_repository("naembii-ai", "ap-northeast-2")


def test_missing_repository_reports_how_to_create_it(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """없는 저장소는 자동 생성하지 않고 만드는 방법을 알려 줍니다."""
    _patch_probe(
        build_image, monkeypatch, _completed(255, stderr="RepositoryNotFoundException: nope")
    )
    with pytest.raises(build_image.BuildError, match="create-repository"):
        build_image._require_immutable_repository("naembii-ai", "ap-northeast-2")


def test_repository_lookup_failure_is_not_read_as_absence(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """권한·throttle 실패를 "없음"으로 읽으면 만들라는 엉뚱한 안내가 나갑니다."""
    _patch_probe(build_image, monkeypatch, _completed(255, stderr="AccessDeniedException: denied"))
    with pytest.raises(build_image.BuildError) as failure:
        build_image._require_immutable_repository("naembii-ai", "ap-northeast-2")
    assert "create-repository" not in str(failure.value)


def test_existing_tag_is_reported_as_published(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """이미 올라간 태그는 다시 올리지 않습니다."""
    _patch_probe(build_image, monkeypatch, _completed(0, "{}"))
    assert build_image._image_already_published("naembii-ai", "abc1234", "ap-northeast-2") is True


def test_absent_tag_is_reported_as_missing(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """없는 태그는 올릴 수 있습니다."""
    _patch_probe(build_image, monkeypatch, _completed(255, stderr="ImageNotFoundException: nope"))
    assert build_image._image_already_published("naembii-ai", "abc1234", "ap-northeast-2") is False


def test_image_lookup_failure_does_not_fall_through_to_push(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """조회가 실패했는데 "없음"으로 읽으면 올리면 안 될 때 올리게 됩니다."""
    _patch_probe(build_image, monkeypatch, _completed(255, stderr="ThrottlingException: slow down"))
    with pytest.raises(build_image.BuildError):
        build_image._image_already_published("naembii-ai", "abc1234", "ap-northeast-2")


# --------------------------------------------------------------------------
# 빌드 명령과 자격증명
# --------------------------------------------------------------------------


def test_platform_follows_the_deployment_definition(build_image: ModuleType) -> None:
    """빌드 아키텍처를 사람이 고르지 않고 배포 정의에서 읽습니다."""
    definition = json.loads(
        (REPOSITORY_ROOT / "deploy" / "ecs" / "task-definition.json").read_text(encoding="utf-8")
    )
    architecture = definition["runtimePlatform"]["cpuArchitecture"]
    expected = build_image.PLATFORM_BY_CPU_ARCHITECTURE[architecture]
    assert build_image._default_platform() == expected


def test_build_always_names_a_stage(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--target 없이 빌드하면 의도한 것과 다른 stage가 나옵니다."""
    issued: list[list[str]] = []
    monkeypatch.setattr(build_image, "_run", issued.append)
    build_image._build(target="production", platform="linux/arm64", image="naembii-ai:abc1234")

    command = issued[0]
    assert command[command.index("--target") + 1] == "production"
    assert command[command.index("--platform") + 1] == "linux/arm64"


def test_build_loads_locally_and_never_pushes_itself(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """빌드와 푸시가 한 명령으로 붙으면 그 사이에 대조할 자리가 없어집니다."""
    issued: list[list[str]] = []
    monkeypatch.setattr(build_image, "_run", issued.append)
    build_image._build(target="production", platform="linux/arm64", image="naembii-ai:abc1234")

    command = issued[0]
    assert "--load" in command
    assert "--push" not in command


def _assert_with_current_id(build_image: ModuleType, *, current: str, built: str) -> None:
    """`_image_id`가 주어진 값을 돌려주는 상태에서 대조를 수행합니다."""
    original = build_image._image_id
    build_image._image_id = lambda image: current  # type: ignore[assignment]
    try:
        build_image._assert_still_the_built_image("naembii-ai:abc1234", built)
    finally:
        build_image._image_id = original  # type: ignore[assignment]


def test_retagged_local_image_is_not_pushed(build_image: ModuleType) -> None:
    """다른 빌드가 같은 이름을 덮어썼으면 그 이미지를 올리지 않습니다."""
    with pytest.raises(build_image.BuildError):
        _assert_with_current_id(build_image, current="sha256:other", built="sha256:mine")


def test_unchanged_local_image_is_pushed(build_image: ModuleType) -> None:
    """이름이 여전히 방금 만든 이미지를 가리키면 통과합니다."""
    _assert_with_current_id(build_image, current="sha256:mine", built="sha256:mine")


def test_push_run_verifies_source_and_image_before_pushing(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """빌드 → 소스 대조 → 이미지 대조 → 푸시 순서가 지켜져야 합니다.

    대조가 푸시 뒤로 밀리면 검사는 통과하는데 이미 나간 뒤가 됩니다.
    """
    steps: list[str] = []

    monkeypatch.setattr(build_image, "_require_tools", lambda **kwargs: None)
    monkeypatch.setattr(build_image, "_worktree_revision", lambda: ("abc1234", False))
    monkeypatch.setattr(build_image, "_run_repository_checks", lambda: steps.append("checks"))
    monkeypatch.setattr(build_image, "_registry_uri", lambda region: "1234.dkr.ecr.r.amazonaws.com")
    monkeypatch.setattr(
        build_image, "_require_immutable_repository", lambda repository, region: None
    )
    monkeypatch.setattr(
        build_image, "_image_already_published", lambda repository, tag, region: False
    )
    monkeypatch.setattr(build_image, "_login_to_registry", lambda registry, region: None)
    monkeypatch.setattr(
        build_image,
        "_build",
        lambda **kwargs: steps.append("build"),
    )
    monkeypatch.setattr(build_image, "_image_id", lambda image: "sha256:mine")
    monkeypatch.setattr(
        build_image, "_assert_unchanged_since", lambda commit: steps.append("verify-source")
    )
    monkeypatch.setattr(
        build_image,
        "_assert_still_the_built_image",
        lambda image, built_id: steps.append("verify-image"),
    )
    monkeypatch.setattr(
        build_image, "_run", lambda command: steps.append(command[0] + " " + command[1])
    )

    assert build_image.main(["production", "--push"]) == 0
    assert steps == ["checks", "build", "verify-source", "verify-image", "docker push"]


def test_push_uses_the_commit_as_both_tag_and_comparison(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """태그와 대조 기준이 같은 git 조회 한 번에서 나와야 합니다.

    둘이 각각 git을 읽으면 그 사이에 HEAD가 옮겨졌을 때 커밋 A의 태그로
    커밋 B의 내용이 나갈 수 있습니다.
    """
    revisions = iter([("aaaaaaa", False), ("bbbbbbb", False)])
    monkeypatch.setattr(build_image, "_require_tools", lambda **kwargs: None)
    monkeypatch.setattr(build_image, "_worktree_revision", lambda: next(revisions))
    monkeypatch.setattr(build_image, "_registry_uri", lambda region: "reg")
    monkeypatch.setattr(
        build_image, "_require_immutable_repository", lambda repository, region: None
    )
    monkeypatch.setattr(
        build_image, "_image_already_published", lambda repository, tag, region: False
    )
    monkeypatch.setattr(build_image, "_login_to_registry", lambda registry, region: None)
    monkeypatch.setattr(build_image, "_build", lambda **kwargs: None)
    monkeypatch.setattr(build_image, "_image_id", lambda image: "sha256:mine")
    monkeypatch.setattr(build_image, "_assert_still_the_built_image", lambda image, built: None)

    compared: list[str] = []
    monkeypatch.setattr(build_image, "_assert_unchanged_since", compared.append)
    pushed: list[str] = []
    monkeypatch.setattr(build_image, "_run", lambda command: pushed.append(command[-1]))

    build_image.main(["production", "--push", "--skip-checks"])

    # 두 번째 git 조회가 소비되지 않아야 합니다 — 한 번만 읽는다는 뜻입니다.
    assert compared == ["aaaaaaa"]
    assert pushed == ["reg/naembii-ai:aaaaaaa"]


def test_registry_password_never_becomes_an_argument(
    build_image: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """명령행 인자는 같은 호스트의 다른 프로세스에 그대로 보입니다."""
    monkeypatch.setattr(build_image, "_capture", lambda command: "super-secret-token")
    seen: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["command"] = command
        seen["input"] = kwargs.get("input")
        return _completed(0)

    monkeypatch.setattr(build_image.subprocess, "run", fake_run)
    build_image._login_to_registry("1234.dkr.ecr.ap-northeast-2.amazonaws.com", "ap-northeast-2")

    assert "super-secret-token" not in " ".join(seen["command"])
    assert seen["input"] == "super-secret-token"
