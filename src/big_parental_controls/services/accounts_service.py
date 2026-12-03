"""Wrapper around AccountsService GIR bindings for user management."""

import contextlib
import grp
import json
import os
import pwd
import subprocess
import tempfile
import time

import gi

gi.require_version("AccountsService", "1.0")
from gi.repository import AccountsService, GLib

from big_parental_controls.core.constants import (
    GROUP_HELPER,
    MIN_HUMAN_UID,
    SUPERVISED_GROUP,
)
from big_parental_controls.daemon_client.client import DaemonClient
from big_parental_controls.services.malcontent_service import OARS_PRESETS, MalcontentService
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()

# ECA Digital age groups, in the order the age selectors list them.
AGE_GROUPS = ("0-12", "13-15", "16-17")
_OARS_PRESET = {"0-12": "child", "13-15": "preteen", "16-17": "teen"}


def in_supervised_group(username: str) -> bool | None:
    """Whether the account is supervised now, by the group database rather than
    a process's groups: supervision may start or end after a session did. None
    when the database could not answer."""
    try:
        account = pwd.getpwnam(username)
    except KeyError:
        return False
    except OSError:
        return None
    try:
        supervised_gid = grp.getgrnam(SUPERVISED_GROUP).gr_gid
    except KeyError:
        return False
    except OSError:
        return None
    try:
        return supervised_gid in os.getgrouplist(username, account.pw_gid)
    except OSError:
        return None


class AppStoreRatingError(RuntimeError):
    """The age group was saved, but the app stores kept their old rating."""


class AppStoreFilterError(RuntimeError):
    """Supervision was removed, but the app stores kept their content filter."""


def has_open_session(username: str) -> bool:
    """Whether `username` is signed in. Processes keep the groups they
    started with, so a change of supervision reaches an open session only
    at the next sign-in. Background and service-manager sessions are no
    sign-in. When loginctl cannot tell, the answer is yes."""
    try:
        sessions = json.loads(
            subprocess.run(
                ["loginctl", "list-sessions", "--json=short"],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            ).stdout
        )
        if not isinstance(sessions, list):
            return True
        return any(
            session["user"] == username and session["class"].startswith("user")
            for session in sessions
        )
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        return True


def supervision_removed_notice(username: str) -> str:
    """What a parent reads once supervision of `username` is removed."""
    if has_open_session(username):
        return _("Supervision removed from %(user)s. Some rules end only after %(user)s signs in again.") % {
            "user": username
        }
    return _("Supervision removed from %s.") % username


class AccountsServiceWrapper:
    """Service for managing system user accounts."""

    def __init__(self) -> None:
        self._manager = AccountsService.UserManager.get_default()
        deadline = time.monotonic() + 5
        while not self._manager.props.is_loaded:
            if time.monotonic() > deadline:
                break
            GLib.MainContext.default().iteration(True)

    def list_users(self) -> list[AccountsService.User]:
        """List all human users (UID >= 1000, not nobody)."""
        users = self._manager.list_users()
        return [
            u
            for u in users
            if u.get_uid() >= MIN_HUMAN_UID and u.get_user_name() != "nobody"
        ]

    def get_user_by_uid(self, uid: int) -> AccountsService.User | None:
        """Find a user by UID."""
        for user in self._manager.list_users():
            if user.get_uid() == uid:
                return user
        return None

    def get_user_by_name(self, username: str) -> AccountsService.User | None:
        """Find a user by username."""
        return self._manager.get_user(username)

    def is_admin(self, user: AccountsService.User) -> bool:
        """Check if user has admin privileges (wheel group)."""
        return user.get_account_type() == AccountsService.UserAccountType.ADMINISTRATOR

    def is_supervised(self, user: AccountsService.User) -> bool:
        """Check if user is in the supervised group."""
        try:
            result = subprocess.run(
                ["id", "-nG", user.get_user_name()],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
        except subprocess.CalledProcessError:
            return False
        else:
            groups = result.stdout.strip().split()
            return SUPERVISED_GROUP in groups

    def get_current_user(self) -> AccountsService.User | None:
        """Return the AccountsService.User for the currently logged-in user."""
        username = os.environ.get("USER") or os.getlogin()
        return self.get_user_by_name(username)

    def is_current_user_supervised(self) -> bool:
        """Check if the user running this process is supervised."""
        try:
            return in_supervised_group(pwd.getpwuid(os.getuid()).pw_name) is True
        except KeyError:
            return False

    def create_supervised_user(
        self, username: str, fullname: str, password: str
    ) -> AccountsService.User | None:
        """Create a new supervised user with a single privileged helper call.

        The group-helper 'create-full' command handles useradd, chpasswd,
        group assignment, and ACL defaults in one pkexec session so the
        admin is prompted for credentials only once.
        """
        fd, pwfile = tempfile.mkstemp()
        try:
            with os.fdopen(fd, "w") as fh:
                fh.write(password)
            os.chmod(pwfile, 0o600)
            subprocess.run(
                ["pkexec", GROUP_HELPER, "create-full", username, fullname, pwfile],
                check=True,
                timeout=60,
            )
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(pwfile)
            raise
        # Helper deletes pwfile itself; wait for AccountsService to detect new user
        deadline = time.monotonic() + 5.0
        while True:
            GLib.MainContext.default().iteration(False)
            for user in self._manager.list_users():
                if user.get_user_name() == username:
                    return user
            if time.monotonic() > deadline:
                break
            GLib.MainContext.default().iteration(True)
        return None

    def remove_supervision(self, username: str, uid: int) -> bool:
        """End supervision completely: blocks, limits, web filter, age group,
        group membership, activity tracking and the app-store content filter.
        Raises AppStoreFilterError when only the app-store filter is left."""
        result = subprocess.run(
            ["pkexec", GROUP_HELPER, "remove-full", username],
            check=False,
            timeout=60,
        )
        if result.returncode != 0:
            return False
        # Tracking and its consent record end only once supervision is gone.
        # When the daemon refuses or rejects the call, it still stops tracking
        # an account that is no longer supervised within a minute.
        with contextlib.suppress(PermissionError, RuntimeError):
            DaemonClient().disable_user(username)
        # The filter goes last: left behind, it restricts an account that is
        # no longer supervised, never a supervised one left without it. The
        # wait for the password above lets another administrator supervise the
        # account again meanwhile, with its own filter: unless the account is
        # known to be unsupervised, the filter stays.
        if in_supervised_group(username) is not False:
            raise AppStoreFilterError(
                _("Supervision was removed, but app stores still limit what %s can install.")
                % username
            )
        try:
            MalcontentService().clear_app_filter(uid)
        except GLib.Error as error:
            raise AppStoreFilterError(
                _("Supervision was removed, but app stores still limit what %s can install.")
                % username
            ) from error
        return True

    def set_age_group(self, username: str, uid: int, age_group: str) -> None:
        """Store the age group the age signal reports, and give app stores the
        matching content rating. Raises RuntimeError when the age group is not
        saved, and AppStoreRatingError when only the app stores missed it."""
        try:
            result = subprocess.run(
                ["pkexec", GROUP_HELPER, "set-age-profile", username, age_group],
                check=False,
                timeout=60,
            )
        except (subprocess.TimeoutExpired, OSError) as error:
            raise RuntimeError(_("The age group could not be saved.")) from error
        if result.returncode != 0:
            raise RuntimeError(_("The age group could not be saved."))
        try:
            MalcontentService().set_app_filter(uid, oars_values=OARS_PRESETS[_OARS_PRESET[age_group]])
        except GLib.Error as error:
            raise AppStoreRatingError(_("App stores did not receive the age group.")) from error

    def add_supervised_status(self, user: AccountsService.User) -> None:
        """Add a user to the supervised group."""
        subprocess.run(
            ["pkexec", GROUP_HELPER, "add", user.get_user_name()],
            check=True,
            timeout=30,
        )

    def delete_user(self, uid: int, remove_files: bool = False) -> bool:
        """Delete a user account via group-helper (includes parental controls cleanup)."""
        user = self.get_user_by_uid(uid)
        if user is None:
            return False
        username = user.get_user_name()
        if not username:
            return False
        try:
            result = subprocess.run(
                ["pkexec", GROUP_HELPER, "delete-user", username],
                check=False,
                timeout=60,
            )
            return result.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False
