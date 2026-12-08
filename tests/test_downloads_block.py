"""The block on the programs a supervised child downloads.

Guards: persisted data: the helper's list keeps every other account's choice,
holds each name once, and reads as blocked for an account it does not name,
which the app reads the same way. Security refusal: the home and the
filesystems mounted in it run no program while blocked, and allowing again
unmounts only the copies the helper mounted, never the home's own mounts."""

import shutil
import subprocess
from pathlib import Path

import pytest

from big_parental_controls.services import acl_service

HELPER = (
    Path(__file__).resolve().parents[1]
    / "big-parental-controls/usr/lib/big-parental-controls/group-helper"
)


def _functions(*names: str) -> str:
    pattern = ";".join(f"/^{name}()/,/^}}/p" for name in names)
    return f'eval "$(sed -n \'{pattern}\' "$1")"; '


def _set(allowed: Path, user: str, choice: str) -> None:
    """Save *user*'s choice the way the helper does."""
    script = _functions("write_state", "allowed_with") + (
        'DOWNLOADS_ALLOWED="$2"; write_state 644 "$2" allowed_with "$3" "$4"'
    )
    subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), str(allowed), user, choice],
        check=True,
        timeout=30,
    )


def test_choices_saved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    allowed = tmp_path / "downloads-allowed"
    monkeypatch.setattr(acl_service, "DOWNLOADS_ALLOWED_FILE", str(allowed))
    assert acl_service.downloads_blocked("kid") is True
    _set(allowed, "kid", "on")
    assert allowed.read_text() == ""
    _set(allowed, "kid", "off")
    _set(allowed, "kid", "off")
    _set(allowed, "teen", "off")
    _set(allowed, "kid.2", "on")
    assert allowed.read_text() == "kid\nteen\n"
    assert acl_service.downloads_blocked("kid") is False
    assert acl_service.downloads_blocked("ki") is True
    _set(allowed, "kid", "on")
    assert allowed.read_text() == "teen\n"
    assert acl_service.downloads_blocked("kid") is True
    assert acl_service.downloads_blocked("teen") is False


def _in_namespace(tmp_path: Path, script: str) -> str:
    """Run *script* with the helper's block functions as root of a new user
    and mount namespace, for an account $ME whose home is tmp_path/home."""
    prelude = _functions(
        "noexec_mount",
        "noexec_tree",
        "mount_ids",
        "media_module_pattern",
        "allow_media_modules",
        "block_downloads",
        "allow_downloads",
    ) + (
        'eval "$(sed -n \'/^MEDIA_MODULE_DIRS=/p; /^MEDIA_MODULE_PARENTS=(/,/^)/p\' "$1")"; '
        'DOWNLOADS_MOUNTS="$2/marks"; HOME_DIR="$2/home"; '
        # An account id resolves
        'ME=$(id -un); get_home() { echo "$HOME_DIR"; }; set -u; '
        # Mounts propagate as on a systemd host
        "mount --make-rshared /; "
        # The fixture runs programs even where the host's /tmp does not
        'mount -t tmpfs fixture "$2"; cp /usr/bin/true "$2/control"; '
        '"$2/control" || { echo "the fixture runs no program" >&2; exit 1; }; '
        # A disk inside the home, as for games
        'mkdir -p "$HOME_DIR/my games"; mount -t tmpfs games "$HOME_DIR/my games"; '
        'flags() { findmnt -rn -o OPTIONS --mountpoint "$1" | tail -n 1 | '
        "tr , '\\n' | grep -cx noexec || true; }; "
    )
    result = subprocess.run(
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--mount",
            "bash",
            "-c",
            prelude + script,
            "bash",
            str(HELPER),
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _can_mount() -> bool:
    if not (shutil.which("unshare") and shutil.which("findmnt")):
        return False
    try:
        probe = subprocess.run(
            [
                "unshare",
                "--user",
                "--map-root-user",
                "--mount",
                "findmnt",
                "--kernel=listmount",
                "-rn",
                "-o",
                "UNIQ-ID",
                "/",
            ],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return False
    return probe.returncode == 0 and probe.stdout.strip() != b""


needs_namespace = pytest.mark.skipif(
    not _can_mount(), reason="needs unshare, findmnt with listmount and user namespaces"
)


@needs_namespace
def test_home_blocked_and_allowed(tmp_path: Path) -> None:
    out = _in_namespace(
        tmp_path,
        'block_downloads "$ME"; echo "blocked $(flags "$HOME_DIR") $(flags "$HOME_DIR/my games")"; '
        'block_downloads "$ME"; echo "copies $(mount_ids "$HOME_DIR" | wc -l)"; '
        'allow_downloads "$ME"; echo "allowed $(flags "$HOME_DIR") $(flags "$HOME_DIR/my games")"; '
        'findmnt -rn -o SOURCE --mountpoint "$HOME_DIR/my games"; '
        'ls "$DOWNLOADS_MOUNTS"',
    )
    assert out.split("\n")[:4] == ["blocked 1 1", "copies 1", "allowed 0 0", "games"]
    assert out.split("\n")[4:] == [""]


@needs_namespace
def test_mount_over_copy_kept(tmp_path: Path) -> None:
    """A home mounted over the blocked copy, as at sign-in, is blocked again
    and never unmounted by allowing; the covered copy stays recorded."""
    out = _in_namespace(
        tmp_path,
        'block_downloads "$ME"; mount -t tmpfs signin "$HOME_DIR"; '
        'echo "covered $(flags "$HOME_DIR")"; '
        'block_downloads "$ME"; echo "blocked $(flags "$HOME_DIR")"; '
        'allow_downloads "$ME" && echo allowed || echo "kept $(flags "$HOME_DIR")"; '
        'findmnt -rn -o SOURCE --mountpoint "$HOME_DIR" | tail -n 1; '
        'wc -l < "$DOWNLOADS_MOUNTS/$ME"',
    )
    assert out.split() == ["covered", "0", "blocked", "1", "kept", "0", "signin", "1"]


@needs_namespace
def test_noexec_home_left_alone(tmp_path: Path) -> None:
    """A home that is already its own mount without execution gets no copy."""
    out = _in_namespace(
        tmp_path,
        'mount -t tmpfs -o noexec own "$HOME_DIR"; block_downloads "$ME"; '
        'echo "copies $(mount_ids "$HOME_DIR" | wc -l)"; allow_downloads "$ME"; '
        'echo "still $(flags "$HOME_DIR")"',
    )
    assert out.split() == ["copies", "1", "still", "1"]


@needs_namespace
def test_unrecorded_copy_keeps_inner_mounts(tmp_path: Path) -> None:
    """A blocked copy that cannot be recorded is undone without unmounting the
    disks mounted inside the home, which a shared copy would take along."""
    out = _in_namespace(
        tmp_path,
        'cp /usr/bin/true "$HOME_DIR/my games/t"; '
        'mount_ids() { :; }; block_downloads "$ME" || echo failed; '
        'findmnt -rn -o SOURCE --mountpoint "$HOME_DIR/my games" | tail -n 1; '
        'echo "copies $(findmnt -rn --mountpoint "$HOME_DIR" | wc -l)"; '
        'if "$HOME_DIR/my games/t"; then echo runs; fi',
    )
    assert out.split() == ["failed", "games", "copies", "0", "runs"]


@needs_namespace
def test_unread_mounts_keep_record(tmp_path: Path) -> None:
    """When the mounts at a blocked home cannot be read, allowing its programs
    fails and keeps the record of the copy, so a later call unmounts it."""
    out = _in_namespace(
        tmp_path,
        'block_downloads "$ME"; real_ids=$(declare -f mount_ids); '
        'mount_ids() { return 1; }; allow_downloads "$ME" || echo failed; '
        'echo "record $(wc -l < "$DOWNLOADS_MOUNTS/$ME")"; '
        'eval "$real_ids"; allow_downloads "$ME" && echo "copies $(mount_ids "$HOME_DIR" | wc -l)"',
    )
    assert out.split() == ["failed", "record", "1", "copies", "0"]


@needs_namespace
def test_vanished_home_not_restricted(tmp_path: Path) -> None:
    """A home unmounted between the helper's two mount reads is not taken for
    one already restricted."""
    out = _in_namespace(
        tmp_path,
        'mount -t tmpfs -o noexec own "$HOME_DIR"; '
        'top=$(command findmnt -rn -o ID --mountpoint "$HOME_DIR" | tail -n 1); '
        'findmnt() { if [[ $* == "-rn -o ID,PARENT,OPTIONS,TARGET" ]]; then '
        'command findmnt "$@" | grep -v "^$top "; else command findmnt "$@"; fi; }; '
        'if noexec_tree "$HOME_DIR"; then echo restricted; else echo open; fi',
    )
    assert out.split() == ["open"]


@needs_namespace
def test_noexec_home_with_executable_mount_blocked(tmp_path: Path) -> None:
    """noexec on the home's own mount does not reach a disk mounted inside it,
    so that home still gets the blocked copy."""
    out = _in_namespace(
        tmp_path,
        'mount -t tmpfs -o noexec own "$HOME_DIR"; mkdir "$HOME_DIR/games"; '
        'mount -t tmpfs games "$HOME_DIR/games"; block_downloads "$ME"; block_downloads "$ME"; '
        'echo "copies $(mount_ids "$HOME_DIR" | wc -l) games $(flags "$HOME_DIR/games")"',
    )
    assert out.split() == ["copies", "2", "games", "1"]


@needs_namespace
def test_media_modules_run_in_blocked_home(tmp_path: Path) -> None:
    """A browser's Widevine folder runs its library in a blocked home, the rest
    of the home does not, and blocking again makes no second copy."""
    out = _in_namespace(
        tmp_path,
        'cdm="$HOME_DIR/.config/chromium/WidevineCdm"; mkdir -p "$cdm"; '
        'cp /usr/bin/true "$cdm/t"; cp /usr/bin/true "$HOME_DIR/game"; '
        'block_downloads "$ME"; block_downloads "$ME"; '
        'if "$cdm/t"; then echo module; fi; if ! "$HOME_DIR/game" 2>/dev/null; then echo game; fi; '
        'echo "copies $(mount_ids "$HOME_DIR" | wc -l)"; allow_downloads "$ME"; '
        'echo "left $(findmnt -rn -o TARGET | grep -c WidevineCdm)"',
    )
    assert out.split() == ["module", "game", "copies", "1", "left", "0"]


@needs_namespace
def test_linked_module_folder_stays_blocked(tmp_path: Path) -> None:
    """A media module folder that is a link to another folder of the home gives
    that folder no way to run programs."""
    out = _in_namespace(
        tmp_path,
        'mkdir -p "$HOME_DIR/.config/chromium" "$HOME_DIR/games"; '
        'cp /usr/bin/true "$HOME_DIR/games/t"; '
        'ln -s "$HOME_DIR/games" "$HOME_DIR/.config/chromium/WidevineCdm"; '
        'block_downloads "$ME"; if ! "$HOME_DIR/games/t" 2>/dev/null; then echo blocked; fi',
    )
    assert out.split() == ["blocked"]


@needs_namespace
def test_media_modules_follow_stacked_copy(tmp_path: Path) -> None:
    """A mount the child opens in a blocked home gets a second blocked copy at
    the next sign-in, and the media modules keep running in it."""
    out = _in_namespace(
        tmp_path,
        'cdm="$HOME_DIR/.config/mozilla/firefox/p/gmp-widevinecdm"; mkdir -p "$cdm" "$HOME_DIR/vault"; '
        'cp /usr/bin/true "$cdm/t"; block_downloads "$ME"; '
        'mount -t tmpfs vault "$HOME_DIR/vault"; block_downloads "$ME"; '
        'if "$cdm/t"; then echo module; fi; echo "copies $(mount_ids "$HOME_DIR" | wc -l)"',
    )
    assert out.split() == ["module", "copies", "2"]


@needs_namespace
def test_module_name_elsewhere_not_exempt(tmp_path: Path) -> None:
    """A mount that only shares a media module folder's name, outside the
    browser layouts, still makes the blocked home count as unrestricted."""
    out = _in_namespace(
        tmp_path,
        'block_downloads "$ME"; mkdir -p "$HOME_DIR/Documents/WidevineCdm"; '
        'mount -t tmpfs dl "$HOME_DIR/Documents/WidevineCdm"; '
        'if noexec_tree "$HOME_DIR"; then echo restricted; else echo open; fi',
    )
    assert out.split() == ["open"]


def _helper(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run *script* in bash with the helper's path as $1 and *args* after it."""
    return subprocess.run(
        ["bash", "-c", script, "bash", str(HELPER), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_supervised_accounts_primary_and_listed() -> None:
    """A child in the group by its primary group counts as one listed in the
    group; a failed account listing is reported, never an empty one."""
    stub = (
        'GROUP=supervised; getent() { case "$1" in '
        "group) echo 'supervised:x:964:anna,bob' ;; "
        "passwd) [[ ${FAIL-} ]] && return 2; printf '%s\\n' "
        "'bob:x:1001:1001::/home/bob:/bin/bash' 'carl:x:1002:964::/home/carl:/bin/bash' ;; esac; }; "
    )
    listed = _helper(_functions("supervised_accounts") + stub + "supervised_accounts")
    assert listed.stdout.split() == ["anna", "bob", "carl"]
    failed = _helper(_functions("supervised_accounts") + stub + "FAIL=1 supervised_accounts")
    assert failed.returncode != 0


def test_failed_shared_step_rolls_choice_back(tmp_path: Path) -> None:
    """A choice whose /dev/shm step fails goes back to the one before, which is
    applied again, and the change reports failure."""
    allowed = tmp_path / "allowed"
    script = (
        _functions("write_state", "allowed_with", "downloads_blocked", "set_downloads")
        + 'DOWNLOADS_ALLOWED="$2"; '
        'apply_downloads() { echo "apply $2"; }; shared_downloads_block() { return 1; }; '
        'set_downloads kid off; echo "status $?"; '
        "downloads_blocked kid && echo blocked"
    )
    out = _helper(script, str(allowed)).stdout.split("\n")
    assert out[:4] == ["apply off", "apply on", "status 1", "blocked"]


def test_released_homes_not_blocked_at_sign_in(tmp_path: Path) -> None:
    """After the package's release, a sign-in blocks nothing; a new choice
    lifts that again."""
    script = (
        _functions("session_downloads", "supervised_downloads")
        + 'DOWNLOADS_MOUNTS="$2"; : >"$2/.released"; '
        "in_supervised() { :; }; downloads_blocked() { :; }; "
        'block_downloads() { echo blocked; }; set_downloads() { echo "set $2"; }; '
        "session_downloads kid; supervised_downloads kid on; session_downloads kid"
    )
    out = _helper(script, str(tmp_path)).stdout.split()
    assert out == ["set", "on", "blocked"]


def test_media_pattern_matches_walk() -> None:
    """The pattern noexec_tree uses accepts the folders allow_media_modules
    walks, and not a hidden folder the walk's globs skip."""
    script = (
        'eval "$(sed -n \'/^MEDIA_MODULE_DIRS=/p; /^MEDIA_MODULE_PARENTS=(/,/^)/p\' "$1")"; '
        + _functions("media_module_pattern")
        + "p=$(media_module_pattern); for path in "
        ".mozilla/firefox/x.default/gmp-widevinecdm .config/BraveSoftware/Brave-Browser/WidevineCdm "
        ".var/app/org.mozilla.firefox/config/mozilla/firefox/p/gmp-gmpopenh264 "
        ".config/.hid/WidevineCdm Documents/WidevineCdm .config/a/b/c/WidevineCdm; do "
        "[[ $path =~ $p ]] && echo yes || echo no; done"
    )
    assert _helper(script).stdout.split() == ["yes", "yes", "yes", "no", "no", "no"]


def test_unlisted_accounts_keep_shared_block() -> None:
    """When the supervised accounts cannot be listed, /dev/shm keeps its block
    and the step fails."""
    script = (
        _functions("shared_downloads_block")
        + "supervised_accounts() { return 1; }; release_shared_block() { echo released; }; "
        'shared_downloads_block; echo "status $?"'
    )
    assert _helper(script).stdout.split() == ["status", "1"]


@pytest.mark.parametrize(
    ("saved", "current", "remounted"),
    [("7", "7", True), ("", "7", True), ("7", "9", False)],
)
def test_shared_block_undone_only_on_its_mount(
    tmp_path: Path, saved: str, current: str, remounted: bool
) -> None:
    """/dev/shm gets execution back only on the mount the helper changed, or
    from an older version's record that names none."""
    (tmp_path / ".dev-shm").write_text(saved + "\n" if saved else "", encoding="utf-8")
    script = (
        _functions("release_shared_block")
        + 'DOWNLOADS_MOUNTS="$2"; CURRENT="$3"; mount_ids() { echo "$CURRENT"; }; mount() { echo remount; }; '
        'release_shared_block; echo "status $?"; [[ -e $2/.dev-shm ]] || echo dropped'
    )
    out = _helper(script, str(tmp_path), current).stdout.split()
    assert out == (["remount"] if remounted else []) + ["status", "0", "dropped"]


def test_shared_record_kept_when_mounts_unread(tmp_path: Path) -> None:
    """A /dev/shm whose mounts cannot be read keeps its record for a retry."""
    (tmp_path / ".dev-shm").write_text("7\n", encoding="utf-8")
    script = (
        _functions("release_shared_block")
        + 'DOWNLOADS_MOUNTS="$2"; mount_ids() { return 1; }; mountpoint() { :; }; '
        "mount() { echo remount; }; "
        'release_shared_block; echo "status $?"; [[ -e $2/.dev-shm ]] && echo kept'
    )
    assert _helper(script, str(tmp_path)).stdout.split() == ["status", "1", "kept"]


@pytest.mark.parametrize(
    ("ids", "remount", "out"),
    [
        ("3\n7", 0, ["record", "7", "status", "0"]),
        ("", 0, ["status", "1"]),
        ("7", 1, ["record", "7", "status", "1"]),
    ],
)
def test_shared_block_recorded_before_remount(
    tmp_path: Path, ids: str, remount: int, out: list
) -> None:
    """The /dev/shm block is recorded with its mount before the remount, never
    with an empty id, and the record goes when the remount fails."""
    script = (
        _functions("shared_downloads_block")
        + 'DOWNLOADS_MOUNTS="$2"; IDS="$3"; REMOUNT="$4"; supervised_accounts() { echo kid; }; '
        "downloads_blocked() { :; }; noexec_mount() { return 1; }; "
        'mount_ids() { [[ -n $IDS ]] && printf "%b\\n" "$IDS"; }; '
        'mount() { [[ -e $DOWNLOADS_MOUNTS/.dev-shm ]] && echo "record $(<"$DOWNLOADS_MOUNTS/.dev-shm")"; '
        'return "$REMOUNT"; }; '
        "shared_downloads_block; status=$?; [[ -e $2/.dev-shm && $status != 0 ]] && echo leftover; "
        'echo "status $status"'
    )
    assert _helper(script, str(tmp_path), ids, str(remount)).stdout.split() == out
