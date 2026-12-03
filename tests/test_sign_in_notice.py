"""The notice after supervision changes: an open session keeps its groups until
the next sign-in, so a signed-in account is told to sign in again."""

import json
import subprocess
from unittest.mock import patch

import pytest

from big_parental_controls.services.accounts_service import has_open_session

MODULE = "big_parental_controls.services.accounts_service"


def session(user: str, session_class: str) -> dict:
    """A row as `loginctl list-sessions --json=short` prints it (systemd 262)."""
    return {
        "session": "4",
        "uid": 1004,
        "user": user,
        "seat": None,
        "leader": 6305,
        "class": session_class,
        "tty": None,
        "idle": False,
        "since": None,
    }


def completed(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout)


@pytest.mark.parametrize(
    ("result", "signed_in"),
    [
        (completed(json.dumps([session("kid", "user")])), True),
        (completed(json.dumps([session("kid", "user-early")])), True),
        (completed(json.dumps([session("mom", "user")])), False),
        (completed(json.dumps([session("kid", "manager")])), False),
        (completed(json.dumps([session("kid", "background")])), False),
        (completed("[]"), False),
        (completed("not json"), True),
        (completed("{}"), True),
        (subprocess.CalledProcessError(1, "loginctl"), True),
        (FileNotFoundError("loginctl"), True),
    ],
)
def test_open_session_detected(result: object, signed_in: bool) -> None:
    run = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
    with patch(f"{MODULE}.subprocess.run", **run):
        assert has_open_session("kid") is signed_in
