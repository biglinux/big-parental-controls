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
        assert client.get_monitored_users() is None


ACCESS_DENIED = "GDBus.Error:org.freedesktop.DBus.Error.AccessDenied: no"


class TestEnableDisable:
    @patch(REPLY)
    def test_enable_success(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = (True,)
        assert client.enable_user("minibruno", 1002, "2026-12") is True
        args = mock_reply.call_args.args[2]
        assert (args.get_type_string(), args.unpack()) == ("(sus)", ("minibruno", 1002, "2026-12"))

    @patch(REPLY)
    def test_enable_failure(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error("unreachable")
        assert client.enable_user("minibruno", 1002, "2026-12") is False

    @patch(REPLY)
    def test_enable_password_refused(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(Gio.dbus_error_quark(), ACCESS_DENIED, 9)
        with pytest.raises(PermissionError):
            client.enable_user("minibruno", 1002, "2026-12")

    @patch(REPLY)
    def test_enable_rejected(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(
            Gio.dbus_error_quark(), "GDBus.Error:org.freedesktop.DBus.Error.InvalidArgs: no", 1
        )
        with pytest.raises(RuntimeError):
            client.enable_user("minibruno", 1002, "2026-12")

    @patch(REPLY)
    def test_disable_success(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = (True,)
        assert client.disable_user("minibruno") is True

    @patch(REPLY)
    def test_disable_refused(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = (False,)
        assert client.disable_user("minibruno") is False

    @patch(REPLY)
    def test_disable_not_administrator(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(Gio.dbus_error_quark(), ACCESS_DENIED, 9)
        with pytest.raises(PermissionError):
            client.disable_user("minibruno")


DAY = "2026-12-02"


class TestJsonReads:
    @patch(REPLY)
    def test_app_usage_keeps_accents(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = ('[{"app": "gimp", "display_name": "Edição", "minutes": 90}]',)
        assert client.get_day_app_usage("minibruno", DAY) == [
            {"app": "gimp", "display_name": "Edição", "minutes": 90}
        ]

    @pytest.mark.parametrize(
        "answer",
        [
            "{not json}",
            "",
            "{}",
            '[{"app": "gimp"}]',
            '[{"app": 1, "minutes": 5}]',
            '[{"app": "gimp", "minutes": true}]',
        ],
    )
    @patch(REPLY)
    def test_malformed_answer_raises(self, mock_reply, answer: str, client: DaemonClient) -> None:
        mock_reply.return_value = (answer,)
        with pytest.raises(ValueError):
            client.get_day_app_usage("minibruno", DAY)

    @patch(REPLY)
    def test_app_usage(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = ('[{"app": "firefox", "minutes": 45}]',)
        assert client.get_day_app_usage("minibruno", DAY) == [{"app": "firefox", "minutes": 45}]
        args = mock_reply.call_args.args[2]
        assert (args.get_type_string(), args.unpack()) == ("(ss)", ("minibruno", DAY))

    @patch(REPLY)
    def test_empty_usage(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = ("[]",)
        assert client.get_day_app_usage("minibruno", DAY) == []

    @patch(REPLY)
    def test_daemon_down_raises(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error("unreachable")
        with pytest.raises(GLib.Error):
            client.get_day_app_usage("minibruno", DAY)

    @patch(REPLY)
    def test_password_refused(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(Gio.dbus_error_quark(), ACCESS_DENIED, 9)
        with pytest.raises(PermissionError):
            client.get_day_app_usage("minibruno", DAY)


class TestAgeGroup:
    @patch(REPLY)
    def test_answered(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.return_value = ("13-15",)
        assert client.get_age_group(1002) == "13-15"
        args = mock_reply.call_args.args[2]
        assert (args.get_type_string(), args.unpack()) == ("(u)", (1002,))

    @patch(REPLY)
    def test_refused(self, mock_reply, client: DaemonClient) -> None:
        mock_reply.side_effect = GLib.Error.new_literal(Gio.dbus_error_quark(), ACCESS_DENIED, 9)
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
