"""group-helper's root commands for malcontent refuse what they would pass on
to it as root.

Guards: security refusal: a uid, preset or schedule outside the helper's
checks never reaches the root malcontent call."""

import os
import subprocess
from pathlib import Path

import pytest

HELPER = (
    Path(__file__).resolve().parent.parent
    / "big-parental-controls/usr/lib/big-parental-controls/group-helper"
)
STATE_DIR = Path("/var/lib/big-parental-controls")

pytestmark = pytest.mark.skipif(
    not STATE_DIR.is_dir() and os.geteuid() != 0,
    reason="the helper creates its state folder first, which needs root here",
)


@pytest.mark.parametrize(
    "args",
    [
        ("app-store-filter", "abc", "child"),
        ("app-store-filter", "-1", "child"),
        ("app-store-filter", "\u0661\u0660\u0660\u0661", "child"),
        ("session-schedule", "\u0661\u0660\u0660\u0661", "0", "5"),
        ("app-store-filter", "1001", "adult"),
        ("app-store-filter", "1001", "child;id"),
        ("app-store-filter", "1001", "../child"),
        ("session-schedule", "1001", "100", "99"),
        ("session-schedule", "1001", "100", "100"),
        ("session-schedule", "1001", "0", "86401"),
        ("session-schedule", "1001", "x", "5"),
        ("session-schedule", "1001", "-5", "5"),
        ("session-schedule", "abc", "0", "5"),
    ],
)
def test_invalid_arguments_refused(args: tuple[str, ...]) -> None:
    # A locale where a bare bash [0-9] also matches other digits.
    result = subprocess.run(
        ["bash", str(HELPER), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        env={**os.environ, "LC_ALL": "pt_BR.UTF-8"},
    )
    assert result.returncode == 1
    assert "Invalid" in result.stderr
