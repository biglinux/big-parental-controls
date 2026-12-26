"""The window of a supervised account: the rules in force, what the guardian
sees, and where to find help."""

import locale
import os

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from big_parental_controls.supervision import (
    format_clock,
    format_minutes,
    mark_rules_seen,
    minutes_before_the_end,
    minutes_left_today,
    request_status,
    rules_seen,
)
from big_parental_controls.ui.widgets.activity_block import ActivityBlock
from big_parental_controls.utils.i18n import setup_i18n

_ = setup_i18n()

REFRESH_SECONDS = 60
# The last minutes of the day's use, when the window warns to save the work.
ENDING_MINUTES = 5
INSTALLERS = {
    "pacman",
    "pamac",
    "pamac-session",
    "pamac-manager",
    "pamac-installer",
    "pamac-daemon",
    "yay",
    "paru",
    "flatpak",
    "snap",
}

# Help resources per locale prefix (language_COUNTRY or language).
# Each entry: (name, description, uri). Phone numbers use tel: URIs.
_HELP_RESOURCES: dict[str, list[tuple[str, str, str]]] = {
    "pt_BR": [
        (
            "CVV, 188",
            "Para conversar quando você estiver triste ou com medo, a qualquer hora, de graça e sem dizer seu nome. Também por chat, em cvv.org.br",
            "tel:188",
        ),
        (
            "Disque 100",
            "Para contar sobre violência contra você ou outra criança, de graça e sem dizer seu nome",
            "tel:100",
        ),
        (
            "SaferNet",
            "Ajuda quando algo ruim acontece na internet",
            "https://new.safernet.org.br/denuncie",
        ),
    ],
    "pt": [
        ("SOS Criança", "Linha de apoio a crianças e jovens", "tel:116111"),
        ("APAV", "Apoio à vítima", "https://apav.pt"),
    ],
    "es": [
        ("ANAR", "Ayuda a niños y adolescentes", "tel:116111"),
        ("IS4K", "Internet segura para menores", "https://www.is4k.es"),
    ],
    "fr": [
        ("e-Enfance", "Protection des mineurs en ligne", "https://e-enfance.org"),
        ("119 Allô Enfance", "Enfance en danger", "tel:119"),
    ],
    "de": [
        ("Nummer gegen Kummer", "Kinder- und Jugendtelefon", "tel:116111"),
        ("klicksafe", "Sicherheit im Internet", "https://www.klicksafe.de"),
    ],
    "it": [
        ("Telefono Azzurro", "Ascolto bambini e adolescenti", "tel:19696"),
        ("Generazioni Connesse", "Sicurezza in rete", "https://www.generazioniconnesse.it"),
    ],
    "en": [
        ("Childhelp", "Child abuse hotline", "tel:18004224453"),
        ("NCMEC", "Missing & exploited children", "https://www.missingkids.org"),
        ("StopBullying", "Bullying prevention", "https://www.stopbullying.gov"),
    ],
}


def _get_help_resources() -> list[tuple[str, str, str]]:
    """Return help resources matching the current system locale."""
    lang = os.environ.get("LANG", "") or ""
    if not lang:
        try:
            lang = locale.getlocale()[0] or ""
        except ValueError:
            lang = ""
    lang_base = lang.split(".")[0]
    if lang_base in _HELP_RESOURCES:
        return _HELP_RESOURCES[lang_base]
    lang_short = lang_base.split("_")[0]
    if lang_short in _HELP_RESOURCES:
        return _HELP_RESOURCES[lang_short]
    return _HELP_RESOURCES["en"]


def _age_label(age_range: str) -> str:
    return {
        "0-12": _("0 to 12 years"),
        "13-15": _("13 to 15 years"),
        "16-17": _("16 to 17 years"),
    }.get(age_range, age_range)


def _app_names(paths: list[str]) -> str:
    """Blocked executables as the child knows them: the installers as one
    item, other programs by the name of their menu entry."""
    by_binary = {}
    for app in Gio.AppInfo.get_all():
        executable = app.get_executable()
        if executable:
            by_binary.setdefault(os.path.basename(executable), app.get_name())
    names: list[str] = []
    for path in paths:
        binary = os.path.basename(path)
        if binary in INSTALLERS:
            name = _("Installing programs")
        elif binary == "ssh":
            name = _("Remote access (SSH)")
        else:
            name = by_binary.get(binary, binary)
        if name not in names:
            names.append(name)
    return ", ".join(names) if names else _("None")


def _alert(kind: str, icon: str, title: str, text: str) -> tuple[Gtk.Box, Gtk.Label]:
    """An alert of `kind` (accent or warning) and its title label."""
    box = Gtk.Box(spacing=12, css_classes=["bpc-alert", f"bpc-alert-{kind}"])
    box.append(Gtk.Image(icon_name=icon, css_classes=["bpc-alert-icon"], valign=Gtk.Align.CENTER))
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
    heading = Gtk.Label(label=title, xalign=0, wrap=True, css_classes=["heading"])
    words.append(heading)
    words.append(Gtk.Label(label=text, xalign=0, wrap=True))
    box.append(words)
    return box, heading


def _with_margins(widget: Gtk.Widget, margin: int) -> Gtk.Widget:
    widget.set_margin_top(margin)
    widget.set_margin_bottom(margin)
    widget.set_margin_start(margin)
    widget.set_margin_end(margin)
    return widget


class SupervisedView(Adw.Bin):
    """The rules window of a supervised session, refreshed every minute."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._status: dict | None = None
        self._time_left_label: Gtk.Label | None = None
        self._time_left_bar: Gtk.LevelBar | None = None
        self._time_row: Gtk.ListBoxRow | None = None
        self._ending: Gtk.Box | None = None
        self._ending_title: Gtk.Label | None = None
        self._nav = Adw.NavigationView()
        self.set_child(self._nav)
        self._toolbar = Adw.ToolbarView()
        self._toolbar.add_top_bar(Adw.HeaderBar())
        self._banner = Adw.Banner(title=_("The rules of this account changed."))
        self._toolbar.add_top_bar(self._banner)
        self._toolbar.set_content(Adw.Spinner())
        self._nav.add(
            Adw.NavigationPage(title=_("Parental Controls"), child=self._toolbar, tag="rules")
        )
        self._load()
        self._timer = GLib.timeout_add_seconds(REFRESH_SECONDS, self._on_timer)
        self.connect("unrealize", self._on_unrealize)

    def _on_unrealize(self, _widget: Gtk.Widget) -> None:
        GLib.source_remove(self._timer)

    def _on_timer(self) -> bool:
        self._load()
        return GLib.SOURCE_CONTINUE

    def _load(self) -> None:
        request_status(self._show)

    def _show(self, status: dict | None) -> None:
        if status is None:
            self._status = None
            retry = Gtk.Button(label=_("Try again"), css_classes=["pill"], halign=Gtk.Align.CENTER)
            retry.connect("clicked", lambda _button: self._load())
            self._toolbar.set_content(
                Adw.StatusPage(
                    icon_name="dialog-error-symbolic",
                    title=_("The rules could not be read"),
                    description=_("The parental controls service did not answer."),
                    child=retry,
                )
            )
            return
        rules_id = status.get("rules_id", "")
        shown = self._status or {}
        # Today's allowed hours change at midnight without a rule changing.
        if shown.get("rules_id") != rules_id or shown.get("allowed_today") != status.get(
            "allowed_today"
        ):
            seen = rules_seen()
            changed = bool(seen) and seen != rules_id
            self._banner.set_revealed(changed)
            if changed and self._status is not None:
                # The tray reopens only a closed window; an open one asks for attention.
                self.get_root().present()
            self._toolbar.set_content(self._build_page(status))
            self._nav.pop_to_tag("rules")
            mark_rules_seen(rules_id)
        self._status = status
        self._update_time(status)

    def _build_page(self, status: dict) -> Gtk.Widget:
        inner = _with_margins(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24), 24)

        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        intro.append(Gtk.Image(icon_name="big-parental-controls", pixel_size=64))
        intro.append(
            Gtk.Label(
                label=_("This account has parental controls"), wrap=True, css_classes=["title-2"]
            )
        )
        intro.append(
            Gtk.Label(
                label=_("Your guardian chose these rules. Here you can see all of them."),
                wrap=True,
                justify=Gtk.Justification.CENTER,
            )
        )
        inner.append(intro)

        self._ending, self._ending_title = _alert(
            "warning",
            "dialog-warning-symbolic",
            "",
            _("Save what you are doing. After that, the computer leaves your account."),
        )
        self._ending.set_visible(False)
        inner.append(self._ending)
        inner.append(self._time_group(status))
        inner.append(self._monitoring_alert(status))
        inner.append(self._blocks_group(status))
        inner.append(self._help_group())

        clamp = Adw.Clamp(maximum_size=600, child=inner)
        return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)

    def _time_group(self, status: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_("Time"))
        limit = status.get("daily_limit", 0)
        if limit:
            # The time left over a level bar, laid out as a slider row.
            box = _with_margins(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12), 12)
            line = Gtk.Box(spacing=12)
            self._time_left_label = Gtk.Label(xalign=0, hexpand=True, wrap=True)
            line.append(self._time_left_label)
            line.append(Gtk.Label(label=_("Limit of %s per day") % format_minutes(limit)))
            box.append(line)
            self._time_left_bar = Gtk.LevelBar(max_value=limit)
            self._time_left_bar.update_property(
                [Gtk.AccessibleProperty.LABEL], [_("Time left today")]
            )
            box.append(self._time_left_bar)
            self._time_row = Gtk.ListBoxRow(child=box, activatable=False)
            group.add(self._time_row)
        else:
            self._time_left_label = None
            self._time_left_bar = None
            group.add(Adw.ActionRow(title=_("No daily time limit")))

        ranges = status.get("allowed_today")
        if ranges is None:
            group.add(Adw.ActionRow(title=_("You can use the computer at any time")))
        else:
            hours = Adw.ActionRow(
                title=_("Allowed hours"),
                subtitle=_("Outside them, the computer leaves your account"),
            )
            text = ", ".join(
                f"{format_clock(start)} – {format_clock(end)}"  # noqa: RUF001 an en dash marks a range
                for start, end in ranges
            )
            hours.add_suffix(
                Gtk.Label(label=text or _("None today"), css_classes=["dimmed", "numeric"])
            )
            group.add(hours)

        history = Adw.ActionRow(title=_("See your use day by day"), activatable=True)
        history.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        history.connect("activated", self._on_history, status.get("monitored", False))
        group.add(history)
        return group

    def _monitoring_alert(self, status: dict) -> Gtk.Box:
        if status.get("monitored"):
            text = _(
                "When you sign in and out, which apps you open and for how long. "
                "They do not see the websites, the conversations or what is on the screen. "
                "This stays only on this computer."
            )
        else:
            text = _(
                "How long you use the computer each day. "
                "They do not see which apps you use, the websites, the conversations or what is on the screen. "
                "This stays only on this computer."
            )
        box, _heading = _alert("accent", "view-reveal-symbolic", _("What your guardian sees"), text)
        return box

    def _blocks_group(self, status: dict) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title=_("Blocks"),
            description=_("To unblock an app or get more time, talk to your guardian."),
        )
        apps = Adw.ActionRow(
            title=_("Blocked apps"), subtitle=_app_names(status.get("blocked_apps", []))
        )
        apps.add_prefix(Gtk.Image(icon_name="action-unavailable-symbolic"))
        group.add(apps)
        if status.get("downloads_blocked"):
            downloads = Adw.ActionRow(
                title=_("Downloaded programs"),
                subtitle=_(
                    "Programs and games you download do not open on your account, "
                    "and neither does Steam"
                ),
            )
            downloads.add_prefix(Gtk.Image(icon_name="folder-download-symbolic"))
            group.add(downloads)
        provider = status.get("web_filter")
        if provider == "custom":
            # A server the guardian typed in: what it blocks is theirs to say.
            web_state = _("Custom DNS server")
        elif provider:
            web_state = _("Adult websites and other inappropriate ones do not open")
        else:
            web_state = _("Off")
        web = Adw.ActionRow(title=_("Website filter"), subtitle=web_state)
        web.add_prefix(Gtk.Image(icon_name="web-browser-symbolic"))
        group.add(web)
        age = Adw.ActionRow(
            title=_("Age given to apps"),
            subtitle=_(
                "Apps use it to hide what is not for your age. If it is wrong, ask your guardian to fix it."
            ),
        )
        age.add_prefix(Gtk.Image(icon_name="avatar-default-symbolic"))
        age.add_suffix(
            Gtk.Label(label=_age_label(status.get("age_range", "")), css_classes=["dimmed"])
        )
        group.add(age)
        return group

    def _help_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title=_("Need help?"),
            description=_(
                "Talk to a trusted adult, from your family or school. "
                "These conversations do not show up in what your guardian sees."
            ),
        )
        for name, description, uri in _get_help_resources():
            row = Adw.ActionRow(title=name, subtitle=description, activatable=True)
            if uri.startswith("tel:"):
                row.add_prefix(Gtk.Image(icon_name="call-start-symbolic"))
                # Most desktops cannot dial: the number has to be there to read.
                number = Gtk.Label(
                    label=uri.removeprefix("tel:"), css_classes=["dimmed", "numeric"]
                )
                row.add_suffix(number)
            else:
                row.add_prefix(Gtk.Image(icon_name="help-browser-symbolic"))
            row.connect("activated", self._on_help_row_activated, uri)
            group.add(row)
        return group

    def _update_time(self, status: dict) -> None:
        if self._time_left_label is not None and minutes_left_today(status) is not None:
            # The allowed hours can end the day before the daily limit does.
            left = minutes_before_the_end(status)
            text = _("%s left today") % format_minutes(left)
            self._time_left_label.set_label(text)
            limit = _("Limit of %s per day") % format_minutes(status["daily_limit"])
            self._time_row.update_property([Gtk.AccessibleProperty.LABEL], [f"{text}. {limit}"])
            self._time_left_bar.set_value(left)
        ending = minutes_before_the_end(status)
        warn = ending is not None and ending <= ENDING_MINUTES
        newly = warn and not self._ending.get_visible()
        self._ending.set_visible(warn)
        if warn:
            title = _("Your time today ends in %s") % format_minutes(ending)
            self._ending_title.set_label(title)
            if newly:
                self._ending.announce(title, Gtk.AccessibleAnnouncementPriority.HIGH)

    def _on_history(self, _row: Adw.ActionRow, monitored: bool) -> None:
        block = _with_margins(ActivityBlock(), 24)
        block.load_user(GLib.get_user_name(), detailed=monitored)
        clamp = Adw.Clamp(maximum_size=600, child=block)
        toolbar = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=clamp, vexpand=True))
        toolbar.add_top_bar(Adw.HeaderBar())
        self._nav.push(Adw.NavigationPage(title=_("Your use"), child=toolbar))

    def _on_help_row_activated(self, _row: Adw.ActionRow, uri: str) -> None:
        Gtk.UriLauncher(uri=uri).launch(self.get_root(), None, None)
