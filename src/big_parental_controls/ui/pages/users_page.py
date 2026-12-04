"""Users page — manage supervised accounts."""

import grp
import os
import pwd

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from big_parental_controls.services import acl_service, age_defaults
from big_parental_controls.services.accounts_service import (
    AGE_GROUPS,
    AccountsServiceWrapper,
    AppStoreFilterError,
    AppStoreRatingError,
    has_open_session,
    supervision_removed_notice,
)
from big_parental_controls.utils.async_runner import run_async
from big_parental_controls.utils.i18n import setup_i18n
from big_parental_controls.utils.username import to_login

_ = setup_i18n()


def _login_taken(login: str) -> bool:
    """useradd refuses a name an account or a group already has."""
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try:
            lookup(login)
        except KeyError:
            continue
        return True
    return False


class UsersPage(Gtk.Box):
    """Page for creating, removing, and managing supervised accounts."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0, **kwargs)
        self._accounts = AccountsServiceWrapper()
        self._sup_rows: list[Adw.ActionRow] = []
        self._other_rows: list[Adw.ActionRow] = []
        self._build_ui()
        self._refresh_users()

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(600)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        inner.set_margin_top(24)
        inner.set_margin_bottom(24)
        inner.set_margin_start(24)
        inner.set_margin_end(24)

        # Prominent create button — visible and clear for all users
        create_group = Adw.PreferencesGroup()
        self._add_btn = Adw.ButtonRow()
        self._add_btn.set_title(_("Create Supervised User"))
        self._add_btn.set_start_icon_name("list-add-symbolic")
        self._add_btn.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Create supervised user")]
        )
        self._add_btn.connect("activated", self._on_create_clicked)
        create_group.add(self._add_btn)
        inner.append(create_group)

        self._all_group = Adw.PreferencesGroup()
        self._all_group.set_title(_("Other Users"))
        self._all_group.set_description(_("Add supervision to an existing account."))

        inner.append(self._all_group)

        clamp.set_child(inner)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)

        self._overlay = Gtk.Overlay()
        self._overlay.set_child(toolbar)
        self.append(self._overlay)

    def _refresh_users(self) -> None:
        """Reload the list of unsupervised users."""
        for row in self._other_rows:
            self._all_group.remove(row)
        self._sup_rows.clear()
        self._other_rows.clear()

        users = self._accounts.list_users()
        for user in users:
            is_sup = self._accounts.is_supervised(user)
            is_adm = self._accounts.is_admin(user)
            # Supervising the account running this app would lock it out.
            if is_sup or is_adm or user.get_uid() == os.getuid():
                continue

            row = Adw.ActionRow()
            row.set_title(user.get_real_name() or user.get_user_name())
            row.set_subtitle(user.get_user_name())

            icon = Gtk.Image(
                icon_name="avatar-default-symbolic",
                pixel_size=32,
                accessible_role=Gtk.AccessibleRole.PRESENTATION,
            )
            row.add_prefix(icon)

            add_btn = Gtk.Button(icon_name="list-add-symbolic")
            add_btn.add_css_class("flat")
            add_btn.set_valign(Gtk.Align.CENTER)
            add_btn.set_tooltip_text(_("Add supervision"))
            add_btn.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [_("Add supervision to %s") % user.get_user_name()],
            )
            add_btn.connect("clicked", self._on_add_supervised, user)
            row.add_suffix(add_btn)

            self._all_group.add(row)
            self._other_rows.append(row)

    def _on_create_clicked(self, _button: Gtk.Button) -> None:
        """Show dialog to create a new supervised user."""
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Create Supervised User"))
        dialog.set_body(_("Set up a new supervised account on this computer."))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)

        group = Adw.PreferencesGroup()

        username_row = Adw.EntryRow()
        username_row.set_title(_("Username"))
        group.add(username_row)

        fullname_row = Adw.EntryRow()
        fullname_row.set_title(_("Full Name"))
        group.add(fullname_row)

        password_row = Adw.PasswordEntryRow()
        password_row.set_title(_("Password"))
        group.add(password_row)

        confirm_row = Adw.PasswordEntryRow()
        confirm_row.set_title(_("Confirm Password"))
        group.add(confirm_row)

        age_row = Adw.ComboRow()
        age_row.set_title(_("Age Group"))
        age_model = Gtk.StringList.new(
            [_("Child (0–12)"), _("Adolescent (13–15)"), _("Adolescent (16–17)")]
        )
        age_row.set_model(age_model)
        group.add(age_row)
        recommended_row = self._recommended_row(age_row)
        group.add(recommended_row)

        content.append(group)
        dialog.set_extra_child(content)

        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("create", _("Create"))
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")
        dialog.set_response_enabled("create", False)

        # Mirror state: while True, typing in username mirrors to fullname.
        # Set False the moment the user manually edits fullname.
        mirror = [True]
        fullname_hid: list[int | None] = [None]

        def _validate(*_args: object) -> None:
            typed = username_row.get_text().strip()
            uname = to_login(typed)
            taken = bool(uname) and _login_taken(uname)
            if taken:
                username_row.set_title(_("The username %s is already in use") % uname)
            elif typed and uname and uname != typed:
                # Show the real login when it differs from what was typed.
                username_row.set_title(_("Username") + " → " + uname)
            else:
                username_row.set_title(_("Username"))
            if (typed and not uname) or taken:
                username_row.add_css_class("error")
            else:
                username_row.remove_css_class("error")
            password = password_row.get_text()
            conf = confirm_row.get_text()
            ok = bool(uname) and not taken and bool(password) and password == conf
            dialog.set_response_enabled("create", ok)
            if password and conf and password != conf:
                confirm_row.add_css_class("error")
            else:
                confirm_row.remove_css_class("error")

        def _on_username_changed(row: Adw.EntryRow) -> None:
            if mirror[0]:
                hid = fullname_hid[0]
                if hid is not None:
                    fullname_row.handler_block(hid)
                fullname_row.set_text(row.get_text())
                if hid is not None:
                    fullname_row.handler_unblock(hid)
            _validate()

        def _on_fullname_changed(row: Adw.EntryRow) -> None:
            # User manually typed in fullname → stop mirroring.
            # If they clear it → resume mirroring.
            mirror[0] = not bool(row.get_text())
            _validate()

        username_row.connect("changed", _on_username_changed)
        fullname_hid[0] = fullname_row.connect("changed", _on_fullname_changed)
        password_row.connect("changed", _validate)
        confirm_row.connect("changed", _validate)

        dialog.connect(
            "response",
            self._on_create_response,
            username_row,
            fullname_row,
            password_row,
            confirm_row,
            age_row,
            recommended_row,
        )
        dialog.present(self.get_root())

    def _on_create_response(
        self,
        dialog: Adw.AlertDialog,
        response: str,
        username_row: Adw.EntryRow,
        fullname_row: Adw.EntryRow,
        password_row: Adw.PasswordEntryRow,
        confirm_row: Adw.PasswordEntryRow,
        age_row: Adw.ComboRow,
        recommended_row: Adw.SwitchRow,
    ) -> None:
        if response != "create":
            return

        typed = username_row.get_text().strip()
        username = to_login(typed)
        fullname = fullname_row.get_text().strip() or typed
        password = password_row.get_text()

        if not username or not password:
            self._show_error(_("Username and password are required."))
            return

        age_range = AGE_GROUPS[age_row.get_selected()]
        recommended = self._chosen_recommendation(recommended_row, age_range)

        loading = self._show_loading_overlay(_("Creating user %s…") % username)
        self._add_btn.set_sensitive(False)

        def do_create() -> str | None:
            user = self._accounts.create_supervised_user(username, fullname, password)
            if user is None:
                raise RuntimeError(_("Failed to create user."))
            # The account exists from here on: a failure is reported beside it.
            return self._set_age_and_recommendation(user, age_range, recommended)

        def on_done(age_error: str | None) -> None:
            self._hide_loading_overlay(loading)
            self._add_btn.set_sensitive(True)
            self._show_outcome(_("User %s created.") % username, age_error)

        def on_error(exc: Exception) -> None:
            self._hide_loading_overlay(loading)
            self._add_btn.set_sensitive(True)
            self._show_error(str(exc))

        run_async(do_create, on_done, on_error)

    def _on_remove_supervised(self, _button: Gtk.Button, user: object) -> None:
        """Confirm and remove supervised status from user."""
        username = user.get_user_name()
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Remove Supervision"))
        dialog.set_body(
            _(
                "Parental controls end for %(user)s, and the program use recorded for "
                "%(user)s is deleted. The account stays, without restrictions. "
                "This cannot be undone."
            )
            % {"user": username}
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect("response", self._on_remove_response, user)
        dialog.present(self.get_root())

    def _on_remove_response(
        self, dialog: Adw.AlertDialog, response: str, user: object
    ) -> None:
        if response != "remove":
            return

        username = user.get_user_name()
        uid = user.get_uid()

        def do_remove() -> tuple[str, str | None]:
            """Removes supervision; the notice, and the warning to show when part is left."""
            try:
                removed = self._accounts.remove_supervision(username, uid)
                warning = None
            except AppStoreFilterError as error:
                removed, warning = True, str(error)
            if not removed:
                raise RuntimeError(_("Supervision could not be removed."))
            return supervision_removed_notice(username), warning

        def on_done(outcome: tuple[str, str | None]) -> None:
            notice, warning = outcome
            self._refresh_users()
            if warning:
                self._show_error(warning)
            else:
                self._show_success(notice)

        def on_error(exc: Exception) -> None:
            self._show_error(str(exc))

        run_async(do_remove, on_done, on_error)

    def _on_add_supervised(self, _button: Gtk.Button, user: object) -> None:
        """Ask the age group, then add supervised status to an existing user."""
        username = user.get_user_name()
        age_row = Adw.ComboRow(title=_("Age Group"))
        age_row.set_model(
            Gtk.StringList.new(
                [_("Child (0–12)"), _("Adolescent (13–15)"), _("Adolescent (16–17)")]  # noqa: RUF001 the catalogs translate these with the en dash
            )
        )
        recommended_row = self._recommended_row(age_row)
        rows = Gtk.ListBox(css_classes=["boxed-list"], selection_mode=Gtk.SelectionMode.NONE)
        rows.append(age_row)
        rows.append(recommended_row)
        dialog = Adw.AlertDialog(heading=_("Add supervision to %s") % username, extra_child=rows)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("add", _("Add supervision"))
        dialog.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "add":
                age_range = AGE_GROUPS[age_row.get_selected()]
                self._add_supervision(
                    user, age_range, self._chosen_recommendation(recommended_row, age_range)
                )

        dialog.connect("response", on_response)
        dialog.present(self.get_root())

    def _add_supervision(self, user: object, age_range: str, recommended: dict) -> None:
        username = user.get_user_name()
        loading = self._show_loading_overlay(_("Adding supervision…"))

        def do_add() -> tuple[str, str | None]:
            self._accounts.add_supervised_status(user)
            acl_service.apply_default_blocks(username)
            # Supervision is in force from here on: a failure is reported beside it.
            age_error = self._set_age_and_recommendation(user, age_range, recommended)
            if not has_open_session(username):
                return _("%s is now supervised.") % username, age_error
            message = _("%(user)s is now supervised. Some rules start only after %(user)s signs in again.") % {
                "user": username
            }
            # The error replaces the success message; the sign-in notice must stay.
            return message, age_error and f"{age_error}\n{message}"

        def on_done(result: tuple[str, str | None]) -> None:
            self._hide_loading_overlay(loading)
            self._show_outcome(*result)

        def on_error(exc: Exception) -> None:
            self._hide_loading_overlay(loading)
            self._show_error(str(exc))

        run_async(do_add, on_done, on_error)

    @staticmethod
    def _recommended_row(age_row: Adw.ComboRow) -> Adw.SwitchRow:
        """A switch offering the recommended settings of the age group the
        row shows, listed in its subtitle; hidden for a group without any.
        Its settings are read once, so the ones applied are the ones shown."""
        defaults = age_defaults.load()
        row = Adw.SwitchRow(title=_("Apply recommended settings"), active=True)
        row.recommendations = defaults

        def show_recommendation(*_args: object) -> None:
            entry = defaults[AGE_GROUPS[age_row.get_selected()]]
            row.set_visible(bool(entry))
            row.set_subtitle(" · ".join(age_defaults.describe(entry)))

        age_row.connect("notify::selected", show_recommendation)
        show_recommendation()
        return row

    @staticmethod
    def _chosen_recommendation(row: Adw.SwitchRow, age_range: str) -> dict:
        if row.get_visible() and row.get_active():
            return row.recommendations[age_range]
        return {}

    def _set_age_and_recommendation(self, user: object, age_range: str, recommended: dict) -> str | None:
        """Save the age group and apply the recommended settings; what failed,
        for the outcome message."""
        errors = []
        try:
            self._accounts.set_age_group(user.get_user_name(), user.get_uid(), age_range)
        except AppStoreRatingError as error:
            errors.append(str(error))
        except RuntimeError as error:
            # Another age group's settings would not match the one in force.
            return str(error)
        if age_defaults.apply(user.get_user_name(), user.get_uid(), recommended):
            errors.append(_("Some recommended settings could not be applied."))
        return "\n".join(errors) or None

    def _show_success(self, message: str) -> None:
        window = self.get_root()
        if hasattr(window, "show_toast"):
            window.show_toast(message)

    def _show_outcome(self, message: str, error: str | None) -> None:
        """Show the new account list, then the outcome; an error replaces the
        success message, since the list already shows what was done."""
        # Read before the refresh, which may take this page out of the window.
        window = self.get_root()
        if hasattr(window, "refresh_main_and_pop"):
            window.refresh_main_and_pop()
        else:
            self._refresh_users()
        if error and hasattr(window, "show_error"):
            window.show_error(error)
        elif hasattr(window, "show_toast"):
            window.show_toast(message)

    def _show_error(self, message: str) -> None:
        window = self.get_root()
        if hasattr(window, "show_error"):
            window.show_error(message)

    def _show_loading_overlay(self, message: str) -> Gtk.Box:
        """Overlay the entire page with a semi-transparent loading screen."""
        backdrop = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        backdrop.add_css_class("bpc-loading-overlay")
        backdrop.set_hexpand(True)
        backdrop.set_vexpand(True)

        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        center.set_halign(Gtk.Align.CENTER)
        center.set_valign(Gtk.Align.CENTER)
        center.set_hexpand(True)
        center.set_vexpand(True)

        spinner = Gtk.Spinner()
        spinner.set_spinning(True)
        spinner.set_size_request(48, 48)
        spinner.set_halign(Gtk.Align.CENTER)
        center.append(spinner)

        lbl = Gtk.Label(label=message)
        lbl.add_css_class("title-3")
        center.append(lbl)

        backdrop.append(center)
        self._overlay.add_overlay(backdrop)
        return backdrop

    def _hide_loading_overlay(self, widget: Gtk.Box) -> None:
        self._overlay.remove_overlay(widget)

    def refresh(self) -> None:
        """Refresh the user list."""
        self._refresh_users()
