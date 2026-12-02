"""Compliance actions — consent, data deletion, data export (LGPD/GDPR)."""

import json
import subprocess

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from big_parental_controls.core.constants import GROUP_HELPER
from big_parental_controls.daemon_client.client import DaemonClient
from big_parental_controls.services.activity_service import ActivityService
from big_parental_controls.utils.async_runner import run_async
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()

# Recorded with each consent; change it whenever the consent text changes.
CONSENT_NOTICE_VERSION = "2026-12"


def show_consent_dialog(
    window: object,
    user: object,
    on_accepted: callable,
    on_rejected: callable,
) -> None:
    """Show informed consent dialog before enabling monitoring."""
    display_name = user.get_real_name() or user.get_user_name()
    dialog = Adw.AlertDialog()
    dialog.set_content_width(620)
    name = {"user": GLib.markup_escape_text(display_name)}
    dialog.set_heading(_("Track how %(user)s uses the computer?") % {"user": display_name})
    # A long text with a list reads better left-aligned than as a centered body.
    body = Gtk.Label(wrap=True, xalign=0, use_markup=True, selectable=True)
    body.set_label(
        _(
            "If you turn this on, Parental Controls shows you:\n"
            "• how many minutes %(user)s used each program each day "
            "(the computer checks once a minute which programs are open);\n"
            "• the times %(user)s signed in and out, which come from the computer's own records.\n\n"
            "Turned off, you see only the total time of use per day.\n\n"
            "Never stored: websites, conversations and messages, what is on the screen, "
            "what is typed, location, camera or microphone.\n\n"
            "<b>What it is for:</b> following and guiding how %(user)s uses the computer.\n"
            "<b>Who sees it:</b> you and anyone with this computer's administrator password. "
            "%(user)s also sees their own use.\n"
            "<b>Where it stays:</b> only on this computer. Parental Controls sends nothing "
            "over the internet.\n"
            "<b>How long:</b> program use data is deleted automatically after 30 days.\n"
            "<b>%(user)s is told:</b> an icon next to the clock says parental controls are on "
            "and shows what you see.\n\n"
            "You can turn it off at any time on the page of %(user)s, and also delete the data "
            "or save a copy to a file."
        )
        % name
    )
    dialog.set_extra_child(body)
    dialog.add_response("cancel", _("Keep off"))
    dialog.add_response("consent", _("Turn on tracking"))
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")

    def on_response(
        _dialog: Adw.AlertDialog, response: str
    ) -> None:
        if response == "consent":
            on_accepted()
        else:
            on_rejected()

    dialog.connect("response", on_response)
    dialog.present(window)


def confirm_delete_data(
    window: object, username: str
) -> None:
    """Confirm and delete all activity data (LGPD Art. 18, VI)."""
    dialog = Adw.AlertDialog()
    dialog.set_heading(_("Delete Activity Data"))
    dialog.set_body(
        _(
            "The program use that Parental Controls recorded for %(user)s will be "
            "deleted for good. Daily totals and sign-in times come from the computer's "
            "own records and stay.\n\nThis cannot be undone."
        )
        % {"user": username}
    )
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("delete", _("Delete Activity Data"))
    dialog.set_response_appearance(
        "delete", Adw.ResponseAppearance.DESTRUCTIVE
    )
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")

    def on_response(
        _dialog: Adw.AlertDialog, response: str
    ) -> None:
        if response != "delete":
            return

        def do_delete() -> bool:
            result = subprocess.run(
                ["pkexec", GROUP_HELPER, "activity-delete", username],
                timeout=60,
                check=False,
            )
            return result.returncode == 0

        def on_done(deleted: bool) -> None:
            if deleted:
                window.show_toast(_("Activity data deleted for %s") % username)
            else:
                window.show_error(_("Activity data could not be deleted."))

        run_async(do_delete, on_done, lambda _error: on_done(False))

    dialog.connect("response", on_response)
    dialog.present(window)


def start_export_data(
    window: object, username: str, detailed: bool
) -> None:
    """Export activity data as JSON (GDPR Art. 20). Without `detailed`
    (monitoring off) only the daily totals go out, as the parent sees them."""
    file_dialog = Gtk.FileDialog()
    file_dialog.set_title(_("Export Activity Data"))
    file_dialog.set_initial_name(f"{username}_activity.json")

    def on_save(
        dlg: Gtk.FileDialog, result: Gio.AsyncResult
    ) -> None:
        import contextlib

        with contextlib.suppress(Exception):
            gfile = dlg.save_finish(result)
            if not gfile:
                return
            path = gfile.get_path()
            activity = ActivityService()

            def do_export() -> str:
                # Monitoring may have been turned off since the dialog opened.
                monitored = DaemonClient().get_monitored_users()
                if monitored is None:
                    raise ConnectionError("the parental controls service did not answer")
                still_detailed = detailed and username in monitored
                summary = activity.get_summary(username, days=30)
                data = {
                    "username": username,
                    "period_days": 30,
                    "daily_totals": summary.daily_totals,
                }
                if still_detailed:
                    data["hourly_distribution"] = summary.hourly_distribution
                    data["program_minutes_per_day"] = {
                        day: {
                            program.display_name: program.minutes
                            for program in activity.get_day_app_usage(username, day)
                        }
                        for day in summary.daily_totals
                    }
                    data["sessions"] = [
                        {
                            "start": s.start.isoformat(),
                            "end": (
                                s.end.isoformat()
                                if s.end
                                else None
                            ),
                            "duration_minutes": (
                                s.duration_minutes
                            ),
                            "tty": s.tty,
                            "session_type": s.session_type,
                        }
                        for s in summary.sessions
                    ]
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(
                        data, f, ensure_ascii=False, indent=2
                    )
                return path

            def on_done(saved_path: str) -> None:
                window.show_toast(
                    _("Data exported to %s") % saved_path
                )

            # A copy without the program use the password would have shown
            # is not written.
            run_async(
                do_export,
                on_done,
                lambda _error: window.show_error(_("Activity data could not be exported.")),
            )

    file_dialog.save(window, None, on_save)
