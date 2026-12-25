# SPDX-License-Identifier: Apache-2.0
"""Smoke tests for the SIMP package scaffold."""

import simp


def test_version_is_non_empty_string() -> None:
    assert isinstance(simp.__version__, str)
    assert simp.__version__.strip() != ""
