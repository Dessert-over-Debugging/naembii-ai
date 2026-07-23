"""초기 Python 패키지 구조를 확인하는 스모크 테스트입니다."""

import naembii_ai


def test_package_is_importable() -> None:
    """`uv`로 설치한 패키지를 테스트 환경에서 불러올 수 있는지 확인합니다."""
    assert naembii_ai.__doc__
