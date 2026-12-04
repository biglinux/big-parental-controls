"""Wrapper around libmalcontent GIR bindings for managing app filters and session limits."""

import subprocess
import sys

import gi

gi.require_version("Malcontent", "0")
from gi.repository import Gio, GLib, Malcontent

from big_parental_controls.core.constants import GROUP_HELPER, PKEXEC_TIMEOUT

_V = Malcontent.AppFilterOarsValue

OARS_PRESETS: dict[str, dict[str, Malcontent.AppFilterOarsValue]] = {
    "child": {
        "violence-cartoon": _V.NONE,
        "violence-fantasy": _V.NONE,
        "violence-realistic": _V.NONE,
        "violence-bloodshed": _V.NONE,
        "violence-sexual": _V.NONE,
        "violence-desecration": _V.NONE,
        "violence-slavery": _V.NONE,
        "violence-worship": _V.NONE,
        "drugs-alcohol": _V.NONE,
        "drugs-narcotics": _V.NONE,
        "drugs-tobacco": _V.NONE,
        "sex-nudity": _V.NONE,
        "sex-themes": _V.NONE,
        "sex-homosexuality": _V.NONE,
        "sex-prostitution": _V.NONE,
        "sex-adultery": _V.NONE,
        "sex-appearance": _V.NONE,
        "language-profanity": _V.NONE,
        "language-humor": _V.MILD,
        "language-discrimination": _V.NONE,
        "social-chat": _V.MILD,
        "social-info": _V.MILD,
        "social-audio": _V.NONE,
        "social-location": _V.NONE,
        "social-contacts": _V.NONE,
        "money-purchasing": _V.NONE,
        "money-gambling": _V.NONE,
    },
    "preteen": {
        "violence-cartoon": _V.MILD,
        "violence-fantasy": _V.MILD,
        "violence-realistic": _V.NONE,
        "violence-bloodshed": _V.NONE,
        "violence-sexual": _V.NONE,
        "violence-desecration": _V.NONE,
        "violence-slavery": _V.NONE,
        "violence-worship": _V.NONE,
        "drugs-alcohol": _V.NONE,
        "drugs-narcotics": _V.NONE,
        "drugs-tobacco": _V.NONE,
        "sex-nudity": _V.NONE,
        "sex-themes": _V.NONE,
        "sex-homosexuality": _V.MILD,
        "sex-prostitution": _V.NONE,
        "sex-adultery": _V.NONE,
        "sex-appearance": _V.MILD,
        "language-profanity": _V.MILD,
        "language-humor": _V.MILD,
        "language-discrimination": _V.NONE,
        "social-chat": _V.MODERATE,
        "social-info": _V.MODERATE,
        "social-audio": _V.MILD,
        "social-location": _V.NONE,
        "social-contacts": _V.MILD,
        "money-purchasing": _V.NONE,
        "money-gambling": _V.NONE,
    },
    "teen": {
        "violence-cartoon": _V.MODERATE,
        "violence-fantasy": _V.MODERATE,
        "violence-realistic": _V.MILD,
        "violence-bloodshed": _V.MILD,
        "violence-sexual": _V.NONE,
        "violence-desecration": _V.NONE,
        "violence-slavery": _V.MILD,
        "violence-worship": _V.MILD,
        "drugs-alcohol": _V.MILD,
        "drugs-narcotics": _V.NONE,
        "drugs-tobacco": _V.MILD,
        "sex-nudity": _V.NONE,
        "sex-themes": _V.MILD,
        "sex-homosexuality": _V.MODERATE,
        "sex-prostitution": _V.NONE,
        "sex-adultery": _V.NONE,
        "sex-appearance": _V.MODERATE,
        "language-profanity": _V.MODERATE,
        "language-humor": _V.MODERATE,
        "language-discrimination": _V.MILD,
        "social-chat": _V.INTENSE,
        "social-info": _V.INTENSE,
        "social-audio": _V.MODERATE,
        "social-location": _V.MILD,
        "social-contacts": _V.MODERATE,
        "money-purchasing": _V.MILD,
        "money-gambling": _V.NONE,
    },
}


class MalcontentService:
    """Service for managing parental controls via libmalcontent."""

    def __init__(self) -> None:
        self._connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self._manager = Malcontent.Manager.new(self._connection)

    def get_app_filter(self, uid: int) -> Malcontent.AppFilter:
        """Get the app filter for a user UID."""
        return self._manager.get_app_filter(
            uid,
            Malcontent.ManagerGetValueFlags.INTERACTIVE,
            None,
        )

    def set_app_filter(
        self,
        uid: int,
        blocked_paths: list[str] | None = None,
        allowed_paths: list[str] | None = None,
        oars_values: dict[str, Malcontent.AppFilterOarsValue] | None = None,
        allow_user_installation: bool = False,
        allow_system_installation: bool = False,
    ) -> None:
        """Set app filter for a user UID."""
        builder = Malcontent.AppFilterBuilder.new()

        if blocked_paths:
            for path in blocked_paths:
                builder.blocklist_path(path)

        builder.set_allow_user_installation(allow_user_installation)
        builder.set_allow_system_installation(allow_system_installation)

        if oars_values:
            for section, value in oars_values.items():
                builder.set_oars_value(section, value)

        app_filter = builder.end()
        self._manager.set_app_filter(
            uid,
            app_filter,
            Malcontent.ManagerSetValueFlags.INTERACTIVE,
            None,
        )

    def set_session_limits(
        self,
        uid: int,
        daily_start_secs: int,
        daily_end_secs: int,
    ) -> None:
        """Set daily session schedule for a user UID."""
        builder = Malcontent.SessionLimitsBuilder.new()
        # libmalcontent 0.14 added a leading `enforced` argument:
        # set_daily_schedule(enforced, start, end). Older versions take
        # (start, end) only, so check the introspected signature.
        try:
            args = Malcontent.SessionLimitsBuilder.set_daily_schedule.get_arguments()
            has_enforced = len(args) == 3
        except AttributeError:
            has_enforced = False
        if has_enforced:
            builder.set_daily_schedule(True, daily_start_secs, daily_end_secs)
        else:
            builder.set_daily_schedule(daily_start_secs, daily_end_secs)
        limits = builder.end()
        try:
            self._manager.set_session_limits(
                uid,
                limits,
                Malcontent.ManagerSetValueFlags.INTERACTIVE,
                None,
            )
        except GLib.Error as error:
            if not error.matches(Malcontent.manager_error_quark(), Malcontent.ManagerError.DISABLED):
                raise

    def clear_session_limits(self, uid: int) -> None:
        """Remove the daily hours malcontent keeps for a user UID; raises
        GLib.Error when they could not be removed."""
        builder = Malcontent.SessionLimitsBuilder.new()
        builder.set_none()
        try:
            self._manager.set_session_limits(
                uid,
                builder.end(),
                Malcontent.ManagerSetValueFlags.INTERACTIVE,
                None,
            )
        except GLib.Error as error:
            if not error.matches(Malcontent.manager_error_quark(), Malcontent.ManagerError.DISABLED):
                raise

    def clear_app_filter(self, uid: int) -> None:
        """Remove all app filter restrictions for a user. Nothing changes when
        malcontent's accountsservice extension is not set up; raises GLib.Error
        when the filter could not be cleared."""
        builder = Malcontent.AppFilterBuilder.new()
        builder.set_allow_user_installation(True)
        builder.set_allow_system_installation(True)
        try:
            self._manager.set_app_filter(
                uid,
                builder.end(),
                Malcontent.ManagerSetValueFlags.INTERACTIVE,
                None,
            )
        except GLib.Error as error:
            if not error.matches(Malcontent.manager_error_quark(), Malcontent.ManagerError.DISABLED):
                raise


# The app changes and reads other accounts' malcontent settings through
# group-helper, which runs _main below as root: the authorization the app holds
# for the helper then covers them, where malcontent would ask again for each of
# its own actions.


def _as_root(*args: str) -> str | None:
    """The helper's output, None when it failed or could not be run."""
    try:
        result = subprocess.run(
            ["pkexec", GROUP_HELPER, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=PKEXEC_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def set_store_rating(uid: int, preset: str) -> bool:
    """Give app stores the OARS preset *preset* (OARS_PRESETS) for *uid*,
    with installation forbidden."""
    return _as_root("app-store-filter", str(uid), preset) is not None


def clear_store_filter(uid: int) -> bool:
    """Lift every app-store restriction of *uid*."""
    return _as_root("app-store-filter", str(uid), "clear") is not None


def read_store_filter(uid: int) -> Malcontent.AppFilter | None:
    """The app-store filter of *uid*, None when it could not be read."""
    output = _as_root("app-store-filter", str(uid), "show")
    if output is None:
        return None
    try:
        return Malcontent.AppFilter.deserialize(GLib.Variant.parse(None, output, None, None), uid)
    except GLib.Error:
        return None


def set_session_schedule(uid: int, start_seconds: int, end_seconds: int) -> bool:
    """Tell malcontent the daily hours *uid* may use the computer: a copy of
    the PAM rule for the programs that read malcontent."""
    return _as_root("session-schedule", str(uid), str(start_seconds), str(end_seconds)) is not None


def _main(argv: list[str]) -> None:
    """Root side of group-helper's app-store-filter, session-schedule and
    remove-full, which validate the arguments."""
    service = MalcontentService()
    command, uid = argv[0], int(argv[1])
    if command == "clear":
        service.clear_app_filter(uid)
    elif command == "show":
        print(service.get_app_filter(uid).serialize().print_(True))
    elif command == "schedule":
        service.set_session_limits(uid, int(argv[2]), int(argv[3]))
    elif command == "schedule-clear":
        service.clear_session_limits(uid)
    else:
        service.set_app_filter(uid, oars_values=OARS_PRESETS[command])


if __name__ == "__main__":
    _main(sys.argv[1:])
