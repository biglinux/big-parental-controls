"""Tests for the DaemonClient D-Bus wrapper.

Replies are the unpacked tuples GDBus returns for the daemon's signatures:
`as` for the monitored users, `b` for the toggles, `s` holding JSON for the
activity reads."""

from unittest.mock import MagicMock, patch

import pytest
from gi.repository import Gio, GLib

from big_parental_controls.daemon_client import client as daemon_client
from big_parental_controls.daemon_client.client import DaemonClient

CALL = "big_parental_controls.daemon_client.client._call"
REPLY = "big_parental_controls.daemon_client.client._reply"


@pytest.fixture
def client() -> DaemonClient:
    return DaemonClient()


class TestGetMonitoredUsers:
    @patch(CALL)
    def test_multiple_users(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (["minibruno", "tata"],)
        assert client.get_monitored_users() == ["minibruno", "tata"]

    @patch(CALL)
    def test_empty_list(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ([],)
        assert client.get_monitored_users() == []

    @patch(CALL)
    def test_daemon_unavailable(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.get_monitored_users() == []


class TestEnableDisable:
    @patch(CALL)
    def test_enable_success(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (True,)
        assert client.enable_user("minibruno", 1002) is True
        args = mock_call.call_args.args[2]
        assert (args.get_type_string(), args.unpack()) == ("(su)", ("minibruno", 1002))

    @patch(CALL)
    def test_enable_failure(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.enable_user("minibruno", 1002) is False

    @patch(CALL)
    def test_disable_success(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (True,)
        assert client.disable_user("minibruno") is True

    @patch(CALL)
    def test_disable_refused(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = (False,)
        assert client.disable_user("minibruno") is False


class TestJsonReads:
    @patch(CALL)
    def test_app_usage_keeps_accents(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ('[{"app": "gimp", "display_name": "Edição", "minutes": 90}]',)
        assert client.get_app_usage("minibruno") == [
            {"app": "gimp", "display_name": "Edição", "minutes": 90}
        ]

    @patch(CALL)
    def test_malformed_json_gives_default(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("{not json}",)
        assert client.get_app_usage("minibruno") == []

    @patch(CALL)
    def test_app_usage(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ('[{"app": "firefox", "minutes": 45}]',)
        assert client.get_app_usage("minibruno", 2) == [{"app": "firefox", "minutes": 45}]
        args = mock_call.call_args.args[2]
        assert (args.get_type_string(), args.unpack()) == ("(su)", ("minibruno", 2))

    @patch(CALL)
    def test_empty_reply_gives_default(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("",)
        assert client.get_app_usage("minibruno") == []

    @patch(CALL)
    def test_empty_usage(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = ("[]",)
        assert client.get_app_usage("minibruno") == []

    @patch(CALL)
    def test_daemon_down_gives_default(self, mock_call, client: DaemonClient) -> None:
        mock_call.return_value = None
        assert client.get_app_usage("minibruno") == []


class TestAgeGroup:
    @patch(REPLY)
    def test_answered(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = ("13-15",)
        assert client.get_age_group(1002) == "13-15"
        args = mock_reply.call_args.args[2]
        assert (args.get_type_string(), args.unpack()) == ("(u)", (1002,))

    @patch(REPLY)
    def test_refused(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(
            Gio.dbus_error_quark(), "GDBus.Error:org.freedesktop.DBus.Error.AccessDenied: no", 9
        )
        with pytest.raises(PermissionError):
            client.get_age_group(1002)

    @patch(REPLY)
    def test_unanswered(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(
            Gio.dbus_error_quark(), "GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown: no", 2
        )
        assert client.get_age_group(1002) is None


class TestCall:
    def test_reply_unpacked(self) -> None:
        bus = MagicMock()
        bus.call_sync.return_value = GLib.Variant("(as)", (["kid"],))
        with patch.object(daemon_client.Gio, "bus_get_sync", return_value=bus):
            assert daemon_client._call("iface", "Method") == (["kid"],)
        assert bus.call_sync.call_args.args[:4] == (
            daemon_client.BUS_NAME,
            daemon_client.OBJECT_PATH,
            "iface",
            "Method",
        )

    def test_failure_is_none(self) -> None:
        bus = MagicMock()
        bus.call_sync.side_effect = GLib.Error("unreachable")
        with patch.object(daemon_client.Gio, "bus_get_sync", return_value=bus):
            assert daemon_client._call("iface", "Method") is None
