"""Removing supervision and the app-store filter it leaves for last.

Guards: security refusal: the filter of an account supervised again while the
removal waited for the administrator password is kept."""

from unittest.mock import MagicMock, patch

import pytest

from big_parental_controls.services import accounts_service
from big_parental_controls.services.accounts_service import AccountsServiceWrapper

MODULE = "big_parental_controls.services.accounts_service"


@pytest.mark.parametrize(("supervised_again", "cleared"), [(False, True), (True, False)])
def test_filter_cleared_only_when_unsupervised(supervised_again: bool, cleared: bool) -> None:
    wrapper = AccountsServiceWrapper.__new__(AccountsServiceWrapper)
    daemon = MagicMock()
    daemon.disable_user.side_effect = PermissionError("the password was not given")
    malcontent = MagicMock()
    with (
        patch(f"{MODULE}.subprocess.run", return_value=MagicMock(returncode=0)),
        patch(f"{MODULE}.DaemonClient", return_value=daemon),
        patch(f"{MODULE}.MalcontentService", return_value=malcontent),
        patch(f"{MODULE}.in_supervised_group", return_value=supervised_again),
    ):
        assert wrapper.remove_supervision("kid", 1002) is True
    assert malcontent.clear_app_filter.called is cleared


def test_group_database_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(accounts_service.pwd, "getpwnam", lambda _name: MagicMock(pw_gid=1002))
    monkeypatch.setattr(accounts_service.grp, "getgrnam", lambda _name: MagicMock(gr_gid=970))
    monkeypatch.setattr(accounts_service.os, "getgrouplist", lambda _name, _gid: [1002, 970])
    assert accounts_service.in_supervised_group("kid") is True
    monkeypatch.setattr(accounts_service.os, "getgrouplist", lambda _name, _gid: [1002])
    assert accounts_service.in_supervised_group("kid") is False
