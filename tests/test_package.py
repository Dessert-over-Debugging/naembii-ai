"""Smoke tests for the initial Python package layout."""

import naembii_ai


def test_package_is_importable() -> None:
    """The package must be installable by uv and importable by test tooling."""
    assert naembii_ai.__doc__
