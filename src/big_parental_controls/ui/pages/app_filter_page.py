"""App filter page — manage per-user app access."""

import json
import os

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GioUnix, GLib, Gtk

from big_parental_controls.core.constants import ACL_STATE_FILE, GROUP_HELPER
from big_parental_controls.program_files import PROGRAM_DIR, WRAPPER_DIR, program_files
from big_parental_controls.services.accounts_service import AccountsServiceWrapper
from big_parental_controls.services.malcontent_service import read_store_filter
from big_parental_controls.utils.async_runner import run_async
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()


def _system_launcher(app_info: Gio.AppInfo) -> Gio.AppInfo | None:
    """The system launcher with *app_info*'s id, the one the child's menu
    shows; None when only this account's own copy exists."""
    own_data = os.path.join(GLib.get_user_data_dir(), "")
    if not (app_info.get_filename() or "").startswith(own_data):
        return app_info
    for data_dir in GLib.get_system_data_dirs():
        path = os.path.join(data_dir, "applications", app_info.get_id() or "")
        if not path.startswith(own_data) and os.path.isfile(path):
            return GioUnix.DesktopAppInfo.new_from_filename(path)
    return None


def _program(app_info: Gio.AppInfo) -> str:
    """The program a launcher runs: in `env VAR=value program`, the program,
    so that blocking it never blocks env for every script."""
    exe = app_info.get_executable()
    if os.path.basename(exe) != "env":
        return exe
    try:
        _parsed, argv = GLib.shell_parse_argv(app_info.get_commandline() or "")
    except GLib.Error:
        return exe
    words = iter(argv[1:])
    for word in words:
        if word in ("-u", "--unset", "-C", "--chdir"):
            next(words, None)
        elif not word.startswith("-") and "=" not in word:
            return word
    return exe


class AppFilterPage(Gtk.Box):
    """Page for managing per-user app access control."""

    def __init__(self, user: object | None = None, **kwargs: object) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0, **kwargs)
        self._accounts = AccountsServiceWrapper()
        self._initial_user = user
        self._selected_uid: int | None = None
        self._selected_username: str | None = None
        self._pending_changes: dict[str, bool] = {}
        self._rows: list[Adw.SwitchRow] = []
        # Every row whose program holds a file, by the file's real path
        self._rows_by_file: dict[str, list[Adw.SwitchRow]] = {}
        self._filter_text: str = ""
        self._load_serial = 0
        self._build_ui()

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

        # User selector
        selector_group = Adw.PreferencesGroup()
        self._user_combo = Adw.ComboRow()
        self._user_combo.set_title(_("User"))
        self._user_model = Gtk.StringList()
        self._user_combo.set_model(self._user_model)
        self._user_combo.connect("notify::selected", self._on_user_changed)
        selector_group.add(self._user_combo)
        inner.append(selector_group)

        # Empty state
        self._empty_status = Adw.StatusPage()
        self._empty_status.set_icon_name("application-x-executable-symbolic")
        self._empty_status.set_title(_("Select a User"))
        self._empty_status.set_description(_("Choose a supervised user to manage app access."))
        inner.append(self._empty_status)

        # Search entry
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_placeholder_text(_("Filter apps…"))
        self._search_entry.set_visible(False)
        self._search_entry.connect("search-changed", self._on_search_changed)
        inner.append(self._search_entry)

        # Apps group
        self._apps_group = Adw.PreferencesGroup()
        self._apps_group.set_title(_("Installed Apps"))
        self._apps_group.set_visible(False)
        inner.append(self._apps_group)

        # In the header bar, the button stays in view over a list of every app.
        self._apply_btn = Gtk.Button(label=_("Apply Changes"))
        self._apply_btn.add_css_class("suggested-action")
        self._apply_btn.set_sensitive(False)
        self._apply_btn.connect("clicked", self._on_apply)
        header.pack_end(self._apply_btn)

        clamp.set_child(inner)
        scrolled.set_child(clamp)
        toolbar.set_content(scrolled)
        self.append(toolbar)

        self._populate_user_combo()

    def _populate_user_combo(self) -> None:
        """Populate user dropdown with supervised users."""
        self._supervised_users = []
        self._user_model.splice(0, self._user_model.get_n_items(), [])

        preselect_idx = 0
        for user in self._accounts.list_users():
            if self._accounts.is_supervised(user):
                if (
                    self._initial_user is not None
                    and user.get_uid() == self._initial_user.get_uid()
                ):
                    preselect_idx = len(self._supervised_users)
                self._supervised_users.append(user)
                label = user.get_real_name() or user.get_user_name()
                self._user_model.append(label)

        if self._supervised_users:
            self._user_combo.set_selected(preselect_idx)

    def _on_user_changed(self, combo: Adw.ComboRow, _pspec: object) -> None:
        idx = combo.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(self._supervised_users):
            return

        user = self._supervised_users[idx]
        self._selected_uid = user.get_uid()
        self._selected_username = user.get_user_name()
        self._empty_status.set_visible(False)
        self._apps_group.set_visible(True)
        self._search_entry.set_visible(True)
        self._pending_changes.clear()
        self._apply_btn.set_sensitive(False)
        self._filter_text = ""
        self._search_entry.set_text("")
        self._load_apps()

    def _load_apps(self) -> None:
        """Load installed apps and their blocked status."""
        for row in self._rows:
            self._apps_group.remove(row)
        self._rows.clear()
        self._rows_by_file.clear()

        # The filter is read through pkexec, which can wait for the password;
        # only the answer for the latest selection fills the list.
        self._load_serial += 1
        serial = self._load_serial
        uid = self._selected_uid
        if uid is None:
            return
        username = self._selected_username or ""
        apps = [
            app_info
            for app_info in map(_system_launcher, Gio.AppInfo.get_all())
            if app_info is not None and app_info.should_show() and app_info.get_executable()
        ]
        apps.sort(key=lambda app_info: GLib.utf8_collate_key(app_info.get_display_name(), -1))
        programs = {_program(app_info) for app_info in apps}

        def gather() -> tuple[object, list[str], dict[str, list[str]]]:
            # Finding a program's files reads scripts and scans folders
            saved: list[str] = []
            try:
                with open(ACL_STATE_FILE) as state:
                    saved = json.load(state).get(username, [])
            except (OSError, json.JSONDecodeError):
                pass
            files_of = {program: program_files(program) for program in programs | set(saved)}
            return read_store_filter(uid), saved, files_of

        def show(result: tuple[object, list[str], dict[str, list[str]]]) -> None:
            if serial == self._load_serial:
                self._fill_apps(apps, *result)

        def show_error(error: Exception) -> None:
            if serial == self._load_serial:
                self._show_error(str(error))

        run_async(gather, show, show_error)

    def _fill_apps(
        self,
        apps: list[Gio.AppInfo],
        store_filter: object,
        saved: list[str],
        files_of: dict[str, list[str]],
    ) -> None:
        """Add a row per app of *apps*, allowed unless *saved* blocks a file of
        its program (*files_of*) or *store_filter*, the user's app-store filter
        (None: unknown), does."""
        # What each saved block holds: a saved link to a shared wrapper holds
        # its program, and goes with that program's row.
        held_by = {
            path: {os.path.realpath(path), *map(os.path.realpath, files_of[path])} for path in saved
        }
        # The files the rows stand for; blocked files outside them get rows of their own
        covered: set[str] = set()
        for app_info in apps:
            files = files_of[_program(app_info)]
            command = files[0]
            # A program that is not installed runs nothing to block.
            if not os.path.isabs(command):
                continue
            name = app_info.get_display_name()
            targets = set(map(os.path.realpath, files))
            blocks = [path for path, held in held_by.items() if held & targets]
            # Saved paths outside the program's files, lifted with the row but
            # never set again: a shared wrapper link would block every browser.
            links = [path for path in blocks if path not in files]
            covered |= targets

            # ACL state takes priority over malcontent OARS
            if blocks:
                allowed = False
            elif store_filter is not None:
                allowed = store_filter.is_appinfo_allowed(app_info)
            else:
                allowed = True

            row = Adw.SwitchRow()
            # App names and paths are text, not markup: "&" would blank the row.
            row.set_use_markup(False)
            row.set_title(name)
            row.set_subtitle(command)
            row.set_active(allowed)
            row.connect("notify::active", self._on_app_toggled, files, links)

            icon = app_info.get_icon()
            if icon:
                img = Gtk.Image.new_from_gicon(icon)
                img.set_pixel_size(32)
                row.add_prefix(img)

            row.set_visible(self._row_matches_filter(name, command))
            self._add_row(row, targets)

        # The block is on the program, so an app sharing it with others (a
        # multicall program such as big-host) names what goes with it.
        siblings: dict[Adw.SwitchRow, list[Adw.SwitchRow]] = {row: [] for row in self._rows}
        for rows in self._rows_by_file.values():
            for row in rows:
                siblings[row] += [
                    other for other in rows if other is not row and other not in siblings[row]
                ]
        for row, others in siblings.items():
            if others:
                note = _("Also blocks %s") % ", ".join(other.get_title() for other in others)
                row.set_subtitle(f"{row.get_subtitle()}\n{note}")
                row.set_visible(self._row_matches_filter(row.get_title(), row.get_subtitle()))

        # Show ACL-blocked apps that have no visible .desktop entry
        # (e.g. /usr/bin/rustdesk installed but NoDisplay=true system-wide),
        # commands first, so the files of their program join their row
        commands = {os.path.realpath(PROGRAM_DIR), os.path.realpath(WRAPPER_DIR)}

        def command_first(path: str) -> tuple[bool, str]:
            return os.path.realpath(os.path.dirname(path)) not in commands, path

        for blocked_path in sorted(saved, key=command_first):
            # A file an uninstall removed blocks nothing until the app returns
            if held_by[blocked_path] & covered or not os.path.exists(blocked_path):
                continue
            files = files_of[blocked_path]
            targets = set(map(os.path.realpath, files))
            blocks = [path for path, held in held_by.items() if held & targets]
            links = [path for path in blocks if path not in files]
            covered |= targets
            program = files[0]
            name = os.path.basename(program)
            row = Adw.SwitchRow()
            row.set_use_markup(False)
            row.set_title(name)
            row.set_subtitle(program)
            row.set_active(False)
            row.connect("notify::active", self._on_app_toggled, files, links)
            img = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
            img.set_pixel_size(32)
            row.add_prefix(img)
            row.set_visible(self._row_matches_filter(name, program))
            self._add_row(row, targets)

    def _add_row(self, row: Adw.SwitchRow, targets: set[str]) -> None:
        self._apps_group.add(row)
        self._rows.append(row)
        for target in targets:
            self._rows_by_file.setdefault(target, []).append(row)

    def _row_matches_filter(self, name: str, path: str) -> bool:
        if not self._filter_text:
            return True
        needle = self._filter_text.lower()
        return needle in name.lower() or needle in path.lower()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        self._filter_text = entry.get_text().strip()
        for row in self._rows:
            title = row.get_title()
            subtitle = row.get_subtitle() or ""
            row.set_visible(self._row_matches_filter(title, subtitle))

    def _on_app_toggled(
        self, row: Adw.SwitchRow, _pspec: object, files: list[str], links: list[str]
    ) -> None:
        active = row.get_active()
        for file in files:
            self._pending_changes[file] = active
        for link in links:
            if active:
                self._pending_changes[link] = True
            else:
                self._pending_changes.pop(link, None)
        # The block is on the program's files: every app that starts one follows.
        for file in files:
            for sibling in self._rows_by_file.get(os.path.realpath(file), []):
                sibling.set_active(active)
        self._apply_btn.set_sensitive(True)

    def _on_apply(self, _button: Gtk.Button) -> None:
        """Apply pending changes via ACL batch."""
        if not self._selected_username or not self._pending_changes:
            return

        username = self._selected_username
        block_paths = [path for path, allowed in self._pending_changes.items() if not allowed]
        unblock_paths = [path for path, allowed in self._pending_changes.items() if allowed]

        def do_apply() -> None:
            import subprocess

            block_list = "\n".join(block_paths)
            unblock_list = "\n".join(unblock_paths)
            try:
                subprocess.run(
                    ["pkexec", GROUP_HELPER, "acl-batch", username, block_list, unblock_list],
                    check=True,
                    timeout=60,
                )
            except subprocess.SubprocessError as error:
                raise RuntimeError(_("App access could not be updated.")) from error

        # The rows show the saved blocks again either way: after a failure
        # some of the changes may have been made.
        def on_done(_result: object) -> None:
            self._pending_changes.clear()
            self._apply_btn.set_sensitive(False)
            self._load_apps()
            self._show_success(_("App access updated."))

        def on_error(exc: Exception) -> None:
            self._pending_changes.clear()
            self._apply_btn.set_sensitive(False)
            self._load_apps()
            self._show_error(str(exc))

        run_async(do_apply, on_done, on_error)

    def _show_success(self, message: str) -> None:
        window = self.get_root()
        if hasattr(window, "show_toast"):
            window.show_toast(message)

    def _show_error(self, message: str) -> None:
        window = self.get_root()
        if hasattr(window, "show_error"):
            window.show_error(message)

    def refresh(self) -> None:
        """Refresh user list and app list."""
        self._populate_user_combo()
