"""Which launchers the helper removes when supervision ends.

Guards: persisted data: the menu overrides the helper wrote go, also after a
desktop script added actions to them, and a launcher of the account's own stays."""

import json
import os
import subprocess
import time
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


def test_stalled_account_skipped(tmp_path: Path) -> None:
    """Guards: regression: a child whose folder stalls each write held a pacman
    transaction 10 s per launcher; one failure leaves the account for later,
    while a folder the ownership repair refuses is still written."""
    for program in ("a", "b"):
        (tmp_path / program).touch()
    state = tmp_path / "acl-blocks.json"
    state.write_text(
        json.dumps(
            {
                "slow": [str(tmp_path / "a")],
                "linked": [str(tmp_path / "a")],
                "kid": [str(tmp_path / "a"), str(tmp_path / "b")],
                "other": [str(tmp_path / "a")],
            }
        )
    )
    script = (
        'eval "$(sed -n \'/^rewrite_blocked_launchers()/,/^}/p\' "$1")"; '
        "ACL_STATE=$2; top=$3; "
        'get_home() { echo "$top"; }; own_apps_dir() { case $1 in slow) return 124 ;; linked) return 1 ;; esac; }; '
        'launchers_of() { printf "%s.desktop\\t%s\\n" "${1##*/}" x "${1##*/}2" x; }; '
        "blocked_launcher() { echo entry; }; "
        'write_launcher() { echo "$1 $3"; [[ $1 != kid ]]; }; '
        "rewrite_blocked_launchers"
    )
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), str(state), str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    with_files = [line for line in result.stdout.splitlines() if line]
    assert result.returncode == 1
    assert with_files == [
        "linked a.desktop",
        "linked a2.desktop",
        "kid a.desktop",
        "other a.desktop",
        "other a2.desktop",
    ]


def test_same_launcher_left_alone(tmp_path: Path) -> None:
    """Guards: regression: every package upgrade rewrote each unchanged
    launcher, reloading the child's menu."""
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


def _detached(command: str, prelude: str = "") -> subprocess.CompletedProcess[str]:
    # The 10 s limit is cut to 1 s so a run stays short.
    script = (
        "set -e; eval \"$(sed -n '/^detached()/,/^}/p' \"$1\" | sed 's/sleep 10 /sleep 1 /')\"; "
        f"{prelude} exec 7</dev/null; status=0; detached bash -c {command!r} || status=$?; "
        "echo $status"
    )
    return subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


@pytest.mark.parametrize(
    ("command", "status"),
    [("exit 3", "3"), ("[[ ! -e /proc/$$/fd/7 ]]", "0"), ("sleep 5", "124")],
)
def test_detached_runs_alone(command: str, status: str) -> None:
    """Guards: concurrency: the command keeps no descriptor of the helper,
    such as its lock, and is given up at the time limit."""
    assert _detached(command).stdout == f"{status}\n"


def test_stuck_command_abandoned() -> None:
    """Guards: regression: a command stuck in uninterruptible I/O ignores its
    kill; the helper stopped waiting for it and held pacman's transaction."""
    result = _detached("sleep 5", prelude="kill() { :; };")
    assert result.stdout == "124\n"


def test_abandoned_command_ends_whole(tmp_path: Path) -> None:
    """Guards: concurrency: a process the command started, left running past
    the lock, could write a launcher after an unblock removed it."""
    pid_file = tmp_path / "pid"
    result = _detached(f"sleep 5 & echo $! > {pid_file}; wait")
    assert result.stdout == "124\n"
    stat = Path(f"/proc/{pid_file.read_text().strip()}/stat")
    for _ in range(50):
        if not stat.exists() or stat.read_text().split(") ")[1][0] == "Z":
            break
        time.sleep(0.02)
    else:
        pytest.fail("the command's child outlived its time limit")
