"""Which launchers the helper removes when supervision ends.

Guards: persisted data: the menu overrides the helper wrote go, also after a
desktop script added actions to them, and a launcher of the account's own stays."""

import os
import subprocess
from pathlib import Path

import pytest

HELPER = (
    Path(__file__).resolve().parents[1]
    / "big-parental-controls/usr/lib/big-parental-controls/group-helper"
)

OURS = "[Desktop Entry]\nNoDisplay=true\n"
# BigLinux's session script adds GPU actions to every launcher in the folder.
OURS_WITH_ACTIONS = (
    "[Desktop Entry]\nNoDisplay=true\n\nActions=SoftwareRender;\n\n"
    "[Desktop Action SoftwareRender]\nName=Software Render\nExec=SoftwareRender \n"
)
OURS_WITH_COMMENT = "# hidden by parental controls\n[Desktop Entry]\nNoDisplay=true\n"
OURS_BLOCKED = (
    "[Desktop Entry]\nType=Application\nName=Game\nIcon=game\nNoDisplay=true\n"
    "X-Big-Parental-Blocked=true\n"
    "Exec=python3 -I -m big_parental_controls.blocked_notice game.desktop\n"
)
OWN_HIDDEN = "[Desktop Entry]\nType=Application\nName=Game\nExec=game\nNoDisplay=true\n"
OWN_SHOWN = "[Desktop Entry]\nType=Application\nName=Notes\nExec=notes\n"


def _remove_overrides(apps: Path) -> int:
    # as_user and own_apps_dir switch to the account's user; the test runs as one already.
    script = (
        'as_user() { "${@:2}"; }; own_apps_dir() { :; }; '
        'eval "$(sed -n \'/^BLOCKED_KEY=/p;/^remove_launcher_overrides()/,/^}/p\' "$1")"; '
        'remove_launcher_overrides nobody "$2"'
    )
    return subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), str(apps)], check=False, timeout=30
    ).returncode


@pytest.mark.parametrize(
    ("content", "removed"),
    [
        (OURS, True),
        (OURS_WITH_ACTIONS, True),
        (OURS_WITH_COMMENT, True),
        (OURS_BLOCKED, True),
        (OWN_HIDDEN, False),
        (OWN_SHOWN, False),
    ],
)
def test_only_overrides_removed(tmp_path: Path, content: str, removed: bool) -> None:
    launcher = tmp_path / "app.desktop"
    launcher.write_text(content)
    assert _remove_overrides(tmp_path) == 0
    assert launcher.exists() is not removed


def test_link_kept(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text(OURS)
    (tmp_path / "link.desktop").symlink_to(target)
    assert _remove_overrides(tmp_path) == 0
    assert (tmp_path / "link.desktop").is_symlink()


def _launchers_of(apps: Path | list[Path], program: str) -> list[str]:
    folders = apps if isinstance(apps, list) else [apps]
    script = (
        'eval "$(sed -n \'/^launchers_of()/,/^}/p;/^program_launchers()/,/^}/p\' "$1")"; '
        'APPLICATION_DIRS=("${@:3}"); launchers_of "$2"'
    )
    out = subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), program, *map(str, folders)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return sorted(line.split("\t")[0] for line in out.stdout.splitlines())


def test_launchers_of_program(tmp_path: Path) -> None:
    """Guards: regression: a blocked program hides the launchers that start it,
    not every launcher whose command line contains its name."""
    launchers = {
        "kpat.desktop": "[Desktop Entry]\nExec=kpat %U\n",
        "full-path.desktop": "[Desktop Entry]\nExec=/usr/bin/ssh host\n",
        "quoted.desktop": '[Desktop Entry]\nExec="/usr/bin/ssh" -X host\n',
        "askpass.desktop": "[Desktop Entry]\nExec=ksshaskpass\n",
        "action.desktop": (
            "[Desktop Entry]\nExec=konsole\nActions=Remote;\n\n"
            "[Desktop Action Remote]\nExec=ssh host\n"
        ),
        "no-exec.desktop": "[Desktop Entry]\nName=Link\n",
        "env.desktop": "[Desktop Entry]\nExec=env -u LANG UBUNTU_MENUPROXY=0 kpat %F\n",
        "env-long.desktop": "[Desktop Entry]\nExec=env --unset LANG --chdir /tmp kpat\n",
        "spaced.desktop": '[Desktop Entry]\nExec=env "/opt/my games/kpat" -x\n',
        "escaped.desktop": '[Desktop Entry]\nExec="/opt/a \\\\"b\\\\"/kpat"\n',
    }
    for name, content in launchers.items():
        (tmp_path / name).write_text(content)
    # Opening a FIFO without a writer blocks: it must be skipped, not read.
    os.mkfifo(tmp_path / "hidden.desktop")
    (tmp_path / "kde").mkdir()
    (tmp_path / "kde" / "remote.desktop").write_text("[Desktop Entry]\nExec=ssh host\n")
    (tmp_path / "linked.desktop").symlink_to(tmp_path / "kpat.desktop")
    assert _launchers_of(tmp_path, "/usr/bin/ssh") == [
        "full-path.desktop",
        "kde-remote.desktop",
        "quoted.desktop",
    ]
    assert _launchers_of(tmp_path, "/usr/sbin/kpat") == [
        "env-long.desktop",
        "env.desktop",
        "escaped.desktop",
        "kpat.desktop",
        "linked.desktop",
        "spaced.desktop",
    ]
    assert _launchers_of(tmp_path, "/usr/bin/env") == []


def test_first_folder_launcher_decides(tmp_path: Path) -> None:
    """Guards: regression: a launcher id the menu takes from an earlier folder is
    hidden only when that launcher starts the program."""
    first, second = tmp_path / "local", tmp_path / "share"
    first.mkdir()
    second.mkdir()
    (first / "game.desktop").write_text("[Desktop Entry]\nExec=other-game\n")
    (second / "game.desktop").write_text("[Desktop Entry]\nExec=kpat\n")
    (first / "cards.desktop").write_text("[Desktop Entry]\nExec=kpat\n")
    (second / "cards.desktop").write_text("[Desktop Entry]\nExec=other-game\n")
    (second / "kpat.desktop").write_text("[Desktop Entry]\nExec=kpat\n")
    assert _launchers_of([first, second], "/usr/bin/kpat") == ["cards.desktop", "kpat.desktop"]


def _blocked_launcher(desktop_id: str, launcher: Path) -> subprocess.CompletedProcess[str]:
    script = (
        'eval "$(sed -n \'/^BLOCKED_KEY=/p;/^blocked_launcher()/,/^}/p\' "$1")"; '
        'blocked_launcher "$2" "$3"'
    )
    return subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), desktop_id, str(launcher)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_blocked_launcher_keeps_name_and_icon(tmp_path: Path) -> None:
    """Guards: regression: a blocked app pinned to the child's panel showed its
    raw id and opened nothing, since the override was no valid entry."""
    launcher = tmp_path / "game.desktop"
    launcher.write_text(
        "[Desktop Entry]\nType=Application\nName=Game\nName[pt_BR]=Jogo\n"
        "Icon=game\nExec=game %U\nCategories=Game;\n\n"
        "[Desktop Action new]\nName=New Game\nExec=game --new\n"
    )
    entry = _blocked_launcher("game.desktop", launcher).stdout
    assert entry.splitlines() == [
        "[Desktop Entry]",
        "Type=Application",
        "Name=Game",
        "Name[pt_BR]=Jogo",
        "Icon=game",
        "NoDisplay=true",
        "StartupNotify=false",
        "X-Big-Parental-Blocked=true",
        "Exec=python3 -I -m big_parental_controls.blocked_notice game.desktop",
    ]
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "game.desktop").write_text(entry)
    assert _remove_overrides(tmp_path / "apps") == 0
    assert not (tmp_path / "apps" / "game.desktop").exists()


def test_odd_id_gets_no_command(tmp_path: Path) -> None:
    launcher = tmp_path / "x.desktop"
    launcher.write_text("[Desktop Entry]\nName=X\nExec=x\n")
    assert "Exec=" not in _blocked_launcher("a b;rm.desktop", launcher).stdout


def test_unreadable_launcher_fails(tmp_path: Path) -> None:
    assert _blocked_launcher("x.desktop", tmp_path / "gone.desktop").returncode != 0


def test_same_launcher_left_alone(tmp_path: Path) -> None:
    """Guards: regression: each change of blocks rewrites every blocked
    launcher, and rewriting an unchanged one reloaded the child's menu."""
    apps = tmp_path / "apps"
    script = (
        'eval "$(sed -n \'/^write_launcher()/,/^}/p\' "$1")"; '
        'as_user() { "${@:2}"; }; write_launcher kid "$2" game.desktop "$3"'
    )

    def write(entry: str) -> None:
        subprocess.run(
            ["bash", "-c", script, "bash", str(HELPER), str(apps), entry], check=True, timeout=30
        )

    write("[Desktop Entry]\nName=Game")
    first = (apps / "game.desktop").stat().st_ino
    write("[Desktop Entry]\nName=Game")
    assert (apps / "game.desktop").stat().st_ino == first
    write("[Desktop Entry]\nName=Jogo")
    assert (apps / "game.desktop").read_text() == "[Desktop Entry]\nName=Jogo\n"
    assert os.listdir(apps) == ["game.desktop"]


def _home_steps(
    start: str, setup: str, own_status: int, write_status: dict[str, int]
) -> tuple[list[str], int]:
    # A step of the helper from the line START to its command's end, with the
    # home's operations recorded instead of run.
    statuses = " ".join(f"{name}) return {status} ;;" for name, status in write_status.items())
    script = (
        f"own_apps_dir() {{ echo own; return {own_status}; }}; "
        f"status_of() {{ case $1 in {statuses} esac; }}; "
        'unhide_launcher() { echo "unhide $3"; status_of "$3"; }; '
        'hide_launcher() { echo "hide $3 $4"; status_of "$3"; }; '
        "USERNAME=kid APPS_DIR=/apps; "
        f"{setup} "
        'set -e; eval "$(sed -n "/$2/,/^        ;;/p" "$1" | sed \'$d\')"'
    )
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), start],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result.stdout.splitlines(), result.returncode


BOTH = ["own", "unhide a.desktop", "unhide b.desktop", "hide c.desktop /c", "hide d.desktop /d"]


@pytest.mark.parametrize(
    ("own_status", "write_status", "calls", "status"),
    [
        (0, {}, BOTH, 0),
        (137, {}, ["own"], 1),
        (0, {"b.desktop": 137}, ["own", "unhide a.desktop", "unhide b.desktop"], 1),
        (0, {"a.desktop": 1}, BOTH, 1),
        (0, {"c.desktop": 137}, BOTH[:4], 0),
    ],
)
def test_stalled_folder_left_once(
    own_status: int, write_status: dict[str, int], calls: list[str], status: int
) -> None:
    """Guards: regression: a folder that did not answer cost the time limit
    once per launcher, past the app's wait, after the change was saved; an
    unblock whose override stayed reported success."""
    setup = (
        "UNHIDE_LAUNCHERS=($'a.desktop\\t/a' $'b.desktop\\t/b'); "
        "HIDE_LAUNCHERS=($'c.desktop\\t/c' $'d.desktop\\t/d');"
    )
    steps = _home_steps("# Menu entries, the unblocked ones first", setup, own_status, write_status)
    assert steps == (calls, status)


@pytest.mark.parametrize(
    ("own_status", "calls"),
    [(0, ["own", "hide x.desktop /x", "hide y.desktop /y"]), (137, ["own"])],
)
def test_new_account_folder_left_once(own_status: int, calls: list[str]) -> None:
    """Guards: regression: a new account's folder that did not answer cost the
    time limit once per default launcher, past the app's wait."""
    setup = (
        "HOME_DIR=/home/kid; DEFAULT_BLOCKS=(/usr); "
        "launchers_of() { printf 'x.desktop\\t/x\\ny.desktop\\t/y\\n'; };"
    )
    steps = _home_steps(
        "# A folder that does not answer is left at its first", setup, own_status, {}
    )
    assert steps == (calls, 0)
