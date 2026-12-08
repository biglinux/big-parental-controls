"""User detail page — all settings and activity for a single supervised user."""

import os
import subprocess

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from big_parental_controls.daemon_client.client import DaemonClient
from big_parental_controls.services import acl_service, age_defaults, dns_providers, time_service
from big_parental_controls.services.accounts_service import (
    AGE_GROUPS,
    AccountsServiceWrapper,
    AppStoreFilterError,
    AppStoreRatingError,
    hold_authorization,
    supervision_removed_notice,
)
from big_parental_controls.services.dns_service import DnsService
from big_parental_controls.ui.compliance import (
    CONSENT_NOTICE_VERSION,
    confirm_delete_data,
    show_consent_dialog,
    start_export_data,
)
from big_parental_controls.ui.widgets.activity_block import ActivityBlock
from big_parental_controls.utils.async_runner import run_async
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()

_MONITOR_SUBTITLE = _("Minutes per program and sign-in times. Turned off, only the daily total.")


class UserDetailPage(Gtk.Box):
    """All settings and activity graphs for a single supervised user."""

    def __init__(self, user: object, window: object, **kwargs: object) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0, **kwargs)
        self._user = user
        self._window = window
        self._username: str = user.get_user_name()
        self._uid: int = user.get_uid()
        self._accounts = AccountsServiceWrapper()
        self._daemon = DaemonClient()
        # Whether the activity shown has program detail; None before it loads.
        self._detailed_activity: bool | None = None

        session_user = self._accounts.get_user_by_uid(os.getuid())
        self._session_is_admin: bool = (
            session_user is None or not self._accounts.is_supervised(session_user)
        )

        self._build_ui()

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(700)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        inner.set_margin_top(24)
        inner.set_margin_bottom(24)
        inner.set_margin_start(24)
        inner.set_margin_end(24)

        inner.append(self._build_summary_block())
        inner.append(self._build_profile_block())
        inner.append(self._build_app_filter_block())
        inner.append(self._build_dns_block())
        inner.append(self._build_time_block())
        inner.append(self._build_monitoring_block())

        # Activity block (charts + sessions)
        self._activity_block = ActivityBlock()
        inner.append(self._activity_block)

        inner.append(self._build_actions_block())

        clamp.set_child(inner)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)

        self._overlay = Gtk.Overlay()
        self._overlay.set_child(toolbar)
        self.append(self._overlay)

    def _show_loading_overlay(self) -> None:
        backdrop = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        backdrop.add_css_class("bpc-loading-overlay")
        backdrop.set_valign(Gtk.Align.FILL)
        backdrop.set_halign(Gtk.Align.FILL)
        backdrop.set_hexpand(True)
        backdrop.set_vexpand(True)
        spinner = Gtk.Spinner()
        spinner.set_size_request(48, 48)
        spinner.set_halign(Gtk.Align.CENTER)
        spinner.set_valign(Gtk.Align.CENTER)
        spinner.start()
        backdrop.append(spinner)
        backdrop.set_can_target(True)
        self._loading_backdrop = backdrop
        self._overlay.add_overlay(backdrop)

    def _hide_loading_overlay(self) -> None:
        backdrop = getattr(self, "_loading_backdrop", None)
        if backdrop is not None:
            self._overlay.remove_overlay(backdrop)
            self._loading_backdrop = None

    def _build_summary_block(self) -> Adw.PreferencesGroup:
        """User info and online status."""
        group = Adw.PreferencesGroup()
        group.set_title(self._user.get_real_name() or self._username)

        status_row = Adw.ActionRow()
        status_row.set_title(_("Account"))
        status_row.set_subtitle(self._username)
        status_row.add_prefix(
            Gtk.Image(icon_name="avatar-default-symbolic")
        )
        group.add(status_row)
        return group

    def _build_profile_block(self) -> Adw.PreferencesGroup:
        """Age profile and activity data management."""
        group = Adw.PreferencesGroup()
        group.set_title(_("Profile"))

        # Age range selector
        age_row = Adw.ComboRow()
        age_row.set_title(_("Age Group"))
        age_row.set_subtitle(_("ECA Digital classification"))
        age_model = Gtk.StringList.new(
            [_("Child (0\u201312)"), _("Adolescent (13\u201315)"), _("Adolescent (16\u201317)")]
        )
        age_row.set_model(age_model)

        # Empty until the daemon answers: a range nobody read is never shown.
        age_row.set_selected(Gtk.INVALID_LIST_POSITION)
        age_row.set_sensitive(False)

        saved = 0

        def _on_age_changed(row: Adw.ComboRow, _pspec: object) -> None:
            selected = row.get_selected()
            if selected == saved:
                return
            recommended = age_defaults.load()[AGE_GROUPS[selected]]
            if not recommended:
                save_age(row, selected, {})
                return

            dialog = Adw.AlertDialog(heading=_("Apply recommended settings?"))
            dialog.set_body(
                _("Recommended for this age group:")
                + "\n\n"
                + "\n".join(age_defaults.describe(recommended))
                + "\n\n"
                + _("They replace the current settings of this user.")
            )
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("age", _("Change Age Only"))
            dialog.add_response("apply", _("Apply"))
            dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
            # Enter never relaxes what the parent already set.
            dialog.set_default_response("age" if self._apply_would_loosen(recommended) else "apply")
            dialog.set_close_response("cancel")

            def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
                if response == "cancel":
                    row.set_selected(saved)
                else:
                    save_age(row, selected, recommended if response == "apply" else {})

            dialog.connect("response", on_response)
            dialog.present(self._window)

        def save_age(row: Adw.ComboRow, selected: int, recommended: dict) -> None:
            # The recommendation is saved for the age group in force.
            row.set_sensitive(False)
            recommend_row.set_sensitive(False)

            def save() -> list[str]:
                rating_error = None
                try:
                    self._accounts.set_age_group(self._username, self._uid, AGE_GROUPS[selected])
                except AppStoreRatingError as error:
                    rating_error = error
                failed = age_defaults.apply(self._username, self._uid, recommended)
                if rating_error and failed:
                    raise AppStoreRatingError(
                        f"{rating_error}\n{_('Some recommended settings could not be applied.')}"
                    )
                if rating_error:
                    raise rating_error
                return failed

            def on_saved(failed: list[str]) -> None:
                nonlocal saved
                saved = selected
                if failed:
                    row.set_subtitle(_("Some recommended settings could not be applied."))
                else:
                    row.set_subtitle(_("ECA Digital classification"))
                row.set_sensitive(True)
                recommend_row.set_sensitive(True)

            def on_failed(error: Exception) -> None:
                nonlocal saved
                # The row shows the age group in force: the new one when only
                # the app stores missed it, the old one when it was not saved.
                if isinstance(error, AppStoreRatingError):
                    saved = selected
                else:
                    row.set_selected(saved)
                row.set_subtitle(str(error))
                row.set_sensitive(True)
                recommend_row.set_sensitive(True)

            run_async(save, on_saved, on_failed)

        def read_age() -> str | None:
            # The daemon answers an administrator polkit still remembers; past
            # those few minutes, the password is asked here, once for the page.
            if not hold_authorization():
                raise PermissionError("the administrator password was not given")
            return self._daemon.get_age_group(self._uid)

        def show_age(current: str | None) -> None:
            self._load_activity()
            if current not in AGE_GROUPS:
                age_row.set_subtitle(_("The parental controls service did not answer."))
                return
            nonlocal saved
            saved = AGE_GROUPS.index(current)
            age_row.set_selected(saved)
            age_row.set_sensitive(True)
            recommend_row.set_sensitive(True)
            age_row.connect("notify::selected", _on_age_changed)

        def show_refused(_error: Exception) -> None:
            # The program detail would ask for the password just refused.
            self._load_activity(detailed=False)
            age_row.set_subtitle(_("Administrator authentication is required to change settings."))

        run_async(read_age, show_age, show_refused)
        group.add(age_row)

        # This child's settings become the recommendation for its age group.
        recommend_row = Adw.ActionRow(
            title=_("Use as recommended settings"),
            subtitle=_(
                "Offer this user's daily limit, allowed hours and web filter "
                "for new accounts and age changes in the same age group."
            ),
            activatable=True,
            sensitive=False,
        )
        recommend_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        recommend_row.connect("activated", lambda _row: self._on_use_as_recommended(AGE_GROUPS[saved]))
        group.add(recommend_row)

        # Delete Activity Data
        delete_row = Adw.ActionRow()
        delete_row.set_title(_("Delete Activity Data"))
        delete_row.set_subtitle(
            _("Permanently remove the recorded program use (LGPD Art. 18)")
        )
        delete_row.set_activatable(True)
        delete_row.add_css_class("error")
        delete_row.add_suffix(Gtk.Image(icon_name="user-trash-symbolic"))
        delete_row.connect("activated", self._on_delete_data)
        group.add(delete_row)

        # Export Activity Data
        export_row = Adw.ActionRow()
        export_row.set_title(_("Export Activity Data"))
        export_row.set_subtitle(
            _("Download data as JSON file (GDPR Art. 20)")
        )
        export_row.set_activatable(True)
        export_row.add_suffix(Gtk.Image(icon_name="document-save-symbolic"))
        export_row.connect("activated", self._on_export_data)
        group.add(export_row)

        return group

    def _build_monitoring_block(self) -> Adw.PreferencesGroup:
        """Toggle for process monitoring with consent dialog."""
        group = Adw.PreferencesGroup()
        self._monitor_switch = Adw.SwitchRow()
        self._monitor_switch.set_title(_("Track program use"))
        self._monitor_switch.set_subtitle(_MONITOR_SUBTITLE)
        group.add(self._monitor_switch)

        def fetch() -> list[str] | None:
            return self._daemon.get_monitored_users()

        def on_done(monitored: list[str] | None) -> None:
            if monitored is None:
                self._monitor_switch.set_sensitive(False)
                self._monitor_switch.set_subtitle(_("The parental controls service did not answer."))
                return
            self._monitor_switch.set_active(self._username in monitored)
            if self._session_is_admin:
                self._monitor_switch.connect(
                    "notify::active", self._on_monitor_toggled
                )
            else:
                self._monitor_switch.set_sensitive(False)

        run_async(fetch, on_done)
        return group

    def _on_monitor_toggled(
        self, row: Adw.SwitchRow, _pspec: object
    ) -> None:
        if row.get_active():
            show_consent_dialog(
                window=self._window,
                user=self._user,
                on_accepted=lambda: self._change_monitoring(True),
                on_rejected=lambda: self._set_monitor_switch(False),
            )
        else:
            self._change_monitoring(False)

    def _change_monitoring(self, active: bool) -> None:
        # One change at a time: a turn-off sent while a turn-on is still
        # pending could reach the daemon first and leave tracking on.
        self._monitor_switch.set_sensitive(False)

        def change() -> tuple[bool | None, str]:
            subtitle = _("The parental controls service did not answer.")
            try:
                if active:
                    self._daemon.enable_user(self._username, self._uid, CONSENT_NOTICE_VERSION)
                else:
                    self._daemon.disable_user(self._username)
            except PermissionError:
                # The person did not give the administrator password.
                subtitle = _MONITOR_SUBTITLE
            except RuntimeError:
                subtitle = _("Program use tracking could not be changed.")
            # The daemon's list is what is in force, whatever the call answered.
            monitored = self._daemon.get_monitored_users()
            if monitored is None:
                return None, _("The parental controls service did not answer.")
            return self._username in monitored, subtitle

        def show(outcome: tuple[bool | None, str]) -> None:
            monitored, subtitle = outcome
            self._monitor_switch.set_sensitive(True)
            # Unread, the state stays as it was before the change: an unanswered
            # turn-off is never shown as done.
            self._set_monitor_switch(not active if monitored is None else monitored)
            self._monitor_switch.set_subtitle(_MONITOR_SUBTITLE if monitored == active else subtitle)
            self._load_activity()

        run_async(
            change,
            show,
            lambda _error: show((None, _("The parental controls service did not answer."))),
        )

    def _load_activity(self, detailed: bool = True) -> None:
        """Show the activity in the detail monitoring allows; only the daily
        totals when not *detailed*."""

        def fetch() -> bool | None:
            monitored = self._daemon.get_monitored_users()
            return None if monitored is None else self._username in monitored

        def show(monitored: bool | None) -> None:
            if monitored is None:
                # Unread: shown activity stays; a first load shows the totals,
                # which do not come from the daemon.
                if self._detailed_activity is not None:
                    return
                monitored = False
            self._detailed_activity = monitored and detailed
            self._activity_block.load_user(self._username, detailed=self._detailed_activity)

        run_async(fetch, show)

    def _set_monitor_switch(self, active: bool) -> None:
        self._monitor_switch.disconnect_by_func(
            self._on_monitor_toggled
        )
        self._monitor_switch.set_active(active)
        self._monitor_switch.connect(
            "notify::active", self._on_monitor_toggled
        )

    def _on_delete_data(self, _row: Adw.ActionRow) -> None:
        confirm_delete_data(self._window, self._username)

    def _on_export_data(self, _row: Adw.ActionRow) -> None:
        start_export_data(self._window, self._username)

    def _build_time_block(self) -> Adw.PreferencesGroup:
        """Screen time limits — link to full editor."""
        group = Adw.PreferencesGroup()
        group.set_title(_("Screen Time"))
        edit_row = Adw.ActionRow()
        edit_row.set_title(_("Edit Time Limits"))
        edit_row.set_subtitle(
            _("Set allowed hours and daily duration")
        )
        edit_row.set_activatable(True)
        edit_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        edit_row.connect(
            "activated",
            lambda _r: self._window.show_time_limits(self._user),
        )
        group.add(edit_row)
        return group

    def _build_app_filter_block(self) -> Adw.PreferencesGroup:
        """App access control — link to full editor."""
        group = Adw.PreferencesGroup()
        group.set_title(_("App Access"))
        edit_row = Adw.ActionRow()
        edit_row.set_title(_("Manage Allowed Apps"))
        edit_row.set_subtitle(
            _("Choose which applications this user can run")
        )
        edit_row.set_activatable(True)
        edit_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        edit_row.connect(
            "activated",
            lambda _r: self._window.show_app_filter(self._user),
        )
        group.add(edit_row)

        self._downloads_switch = Adw.SwitchRow(
            title=_("Block downloaded programs"),
            subtitle=_(
                "Programs saved in this account's personal folders do not open, "
                "Steam and its games included"
            ),
            sensitive=False,
        )
        self._downloads_handler = self._downloads_switch.connect(
            "notify::active", self._on_downloads_toggled
        )
        group.add(self._downloads_switch)
        self._downloads_group = group
        self._load_downloads_blocked()
        return group

    def _load_downloads_blocked(self) -> None:
        """Show the saved choice; the switch acts once it is shown."""

        def show(blocked: bool) -> None:
            with self._downloads_switch.handler_block(self._downloads_handler):
                self._downloads_switch.set_active(blocked)
            self._downloads_switch.set_sensitive(True)
            self._downloads_switch.set_visible(True)

        def unreadable(error: Exception) -> None:
            # A switch would show a choice nobody knows, so it hides until a
            # read succeeds; the group's header holds the button that reads again.
            self._downloads_switch.set_visible(False)
            self._window.show_error(str(error))
            retry = Gtk.Button(label=_("Try again"), valign=Gtk.Align.CENTER)

            def read_again(_button: Gtk.Button) -> None:
                self._downloads_group.set_header_suffix(None)
                self._load_downloads_blocked()

            retry.connect("clicked", read_again)
            self._downloads_group.set_header_suffix(retry)

        run_async(
            lambda: acl_service.downloads_blocked(self._username),
            show,
            unreadable,
        )

    def _on_downloads_toggled(self, row: Adw.SwitchRow, _pspec: object) -> None:
        blocked = row.get_active()
        # One change at a time; the saved choice shows once it is done.
        row.set_sensitive(False)

        def failed(error: Exception) -> None:
            # 126: the password was not given, which needs no message.
            if not (isinstance(error, subprocess.CalledProcessError) and error.returncode == 126):
                self._window.show_error(
                    _("Could not finish changing the downloaded programs block. Try again.")
                )
            self._load_downloads_blocked()

        run_async(
            lambda: acl_service.set_downloads_blocked(self._username, blocked),
            lambda _result: self._load_downloads_blocked(),
            failed,
        )

    def _build_dns_block(self) -> Adw.PreferencesGroup:
        """Web filter — link to full editor."""
        group = Adw.PreferencesGroup()
        group.set_title(_("Web Filter"))
        edit_row = Adw.ActionRow()
        edit_row.set_title(_("Edit Web Filter"))
        edit_row.set_subtitle(
            _("Choose DNS provider to block inappropriate content")
        )
        edit_row.set_activatable(True)
        edit_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        edit_row.connect(
            "activated",
            lambda _r: self._window.show_dns_settings(self._user),
        )
        group.add(edit_row)
        return group

    def _build_actions_block(self) -> Adw.PreferencesGroup:
        """Destructive actions: remove supervision or delete user."""
        group = Adw.PreferencesGroup()
        group.set_title(_("Account Actions"))

        remove_row = Adw.ActionRow()
        remove_row.set_title(_("Remove Supervision"))
        remove_row.set_subtitle(
            _("Keep the account but remove parental controls")
        )
        remove_row.set_activatable(True)
        remove_row.add_css_class("error")
        remove_row.connect("activated", self._on_remove_supervision)
        group.add(remove_row)

        delete_row = Adw.ActionRow()
        delete_row.set_title(_("Delete User"))
        delete_row.set_subtitle(
            _("Permanently remove the account and all data")
        )
        delete_row.set_activatable(True)
        delete_row.add_css_class("error")
        delete_row.connect("activated", self._on_delete_user)
        group.add(delete_row)

        return group

    def _apply_would_loosen(self, recommended: dict) -> bool:
        """Whether applying *recommended* relaxes one of this child's settings."""
        config = DnsService().get_dns_for_user(self._uid)
        current = None
        if config:
            current = age_defaults.filter_key(config, dns_providers.load())
        return age_defaults.would_loosen(
            recommended,
            time_service.get_daily_limit(self._username),
            time_service.get_schedule(self._username),
            current,
        )

    def _on_use_as_recommended(self, age_range: str) -> None:
        current, skipped = age_defaults.from_current(self._username, self._uid)
        if not current:
            self._window.show_error(_("This user has no limit or filter to recommend."))
            return
        # Saving replaces the whole range: what this user does not have keeps
        # the current recommendation instead of disappearing.
        entry, kept = age_defaults.merge_recommendation(
            current, age_defaults.to_spec(age_defaults.load()[age_range])
        )
        lines = age_defaults.describe(age_defaults.resolve_entry(entry))
        body = _("Recommended for this age group:") + "\n\n" + "\n".join(lines)
        if kept:
            names = {
                "daily_minutes": _("daily limit"),
                "schedule": _("allowed hours"),
                "dns": _("web filter"),
            }
            body += "\n\n" + _("Kept from the current recommendation: %s.") % ", ".join(
                names[key] for key in kept if key in names
            )
        if "schedule" in skipped and "schedule" not in kept:
            body += "\n\n" + _(
                "Allowed hours are not included: they differ between days or "
                "have several ranges."
            )
        if "dns" in skipped and "dns" not in kept:
            body += "\n\n" + _(
                "The web filter is not included: its server address cannot be used "
                "as a recommendation."
            )
        dialog = Adw.AlertDialog(heading=_("Use as recommended settings?"), body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save"))
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "save":
                return

            def done(saved: bool) -> None:
                if saved:
                    self._window.show_toast(_("Recommended settings saved."))
                else:
                    self._window.show_error(_("Could not save the recommended settings."))

            run_async(
                lambda: age_defaults.save_local(age_range, entry),
                done,
                lambda _exc: done(False),
            )

        dialog.connect("response", on_response)
        dialog.present(self._window)

    def _on_remove_supervision(self, _row: Adw.ActionRow) -> None:
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Remove Supervision?"))
        dialog.set_body(
            _(
                "Parental controls end for %(user)s, and the program use recorded for "
                "%(user)s is deleted. The account stays, without restrictions. "
                "This cannot be undone."
            )
            % {"user": self._username}
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance(
            "remove", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_remove_response)
        dialog.present(self._window)

    def _on_remove_response(
        self, dialog: Adw.AlertDialog, response: str
    ) -> None:
        if response != "remove":
            return

        self._show_loading_overlay()

        username = self._username

        def do_remove() -> tuple[bool, str, str | None]:
            try:
                removed = self._accounts.remove_supervision(username, self._uid)
                warning = None
            except AppStoreFilterError as error:
                removed, warning = True, str(error)
            notice = supervision_removed_notice(username) if removed else ""
            return removed, notice, warning

        def on_done(outcome: tuple[bool, str, str | None]) -> None:
            removed, notice, warning = outcome
            self._hide_loading_overlay()
            if not removed:
                self._window.show_error(_("Supervision could not be removed."))
                return
            self._window.refresh_main_and_pop()
            if warning:
                self._window.show_error(warning)
            else:
                self._window.show_toast(notice)

        def on_error(_error: Exception) -> None:
            self._hide_loading_overlay()
            self._window.show_error(_("Supervision could not be removed."))

        run_async(do_remove, on_done, on_error)

    def _on_delete_user(self, _row: Adw.ActionRow) -> None:
        """First confirmation: ask if user should be deleted."""
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Delete User '%s'?") % self._username)
        dialog.set_body(
            _("This will permanently delete the account and the "
              "home folder with all files. This action cannot be undone.")
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("delete", _("Delete Permanently"))
        dialog.set_response_appearance(
            "delete", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_delete_first_response)
        dialog.present(self._window)

    def _on_delete_first_response(
        self, _dialog: Adw.AlertDialog, response: str,
    ) -> None:
        if response != "delete":
            return
        # Second confirmation
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Are you sure?"))
        dialog.set_body(
            _("ALL data of user '%s' will be permanently erased, "
              "including documents, photos and settings. "
              "This action CANNOT be undone.") % self._username
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("confirm", _("Yes, delete everything"))
        dialog.set_response_appearance(
            "confirm", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_delete_final_response)
        dialog.present(self._window)

    def _on_delete_final_response(
        self, _dialog: Adw.AlertDialog, response: str,
    ) -> None:
        if response != "confirm":
            return

        self._show_loading_overlay()
        username = self._username
        uid = self._user.get_uid()

        def do_delete() -> bool:
            return self._accounts.delete_user(uid, remove_files=True)

        def on_done(ok: bool) -> None:
            self._hide_loading_overlay()
            if ok:
                self._window.refresh_main_and_pop()
                self._window.show_toast(
                    _("User '%s' has been deleted.") % username
                )
            else:
                self._window.show_toast(
                    _("Failed to delete user '%s'.") % username
                )

        run_async(do_delete, on_done)
