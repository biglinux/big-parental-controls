"""The files a block on an app's program holds. A child can start a program by
any path that reaches it, so the block covers the command a launcher names,
the distribution's program behind a BigLinux wrapper, and the programs of the
app's own folder in /usr/lib or /opt, where a browser keeps the binary its
launch script hands over to."""

from __future__ import annotations

import functools
import os
import re
import shutil
import stat
import struct

# The distribution's programs; BigLinux's same-name wrappers come first on the
# search path and hand over to the program of the same name here.
PROGRAM_DIR = "/usr/bin"
WRAPPER_DIR = "/usr/local/bin"
# Folders whose subfolders hold the files of an app, a runtime or a toolkit;
# the second holds only apps installed apart from the distribution.
PRIVATE_ROOTS = ("/usr/lib", "/opt")
THIRD_PARTY_ROOT = "/opt"

# A launch script's `exec /full/path`, also as `exec -a NAME /full/path`
_EXEC = re.compile(rb"^[ \t]*exec[ \t]+(?:-a[ \t]+\S+[ \t]+)?[\"']?(/[^\s\"';|&]+)", re.MULTILINE)
_WORD_BREAK = re.compile(r"[/._-]+")
# Folder names that say nothing of the app they belong to
_GENERIC = {"bin", "lib", "lib64", "libexec", "share", "program"}
_SCRIPT_LIMIT = 1 << 16
# Program table bytes read at most; real programs have a few dozen entries
_TABLE_LIMIT = 1 << 12
_ET_EXEC, _ET_DYN, _PT_INTERP = 2, 3, 3


def program_files(program: str) -> list[str]:
    """The files to block for *program*, a launcher's command or the path of a
    blocked file; the first is the one its row shows. A link to a wrapper is
    left out: BigLinux links several browser names to one."""
    found = program if program.startswith("/") else shutil.which(program)
    if found is None or not os.path.exists(found):
        return [program]
    name = os.path.basename(found)
    twin, wrapper = os.path.join(PROGRAM_DIR, name), os.path.join(WRAPPER_DIR, name)
    folder = os.path.realpath(os.path.dirname(found))
    if folder not in (PROGRAM_DIR, WRAPPER_DIR):
        # A launcher that names a file in a third-party app's folder holds that
        # folder too; the distribution's folders hold system parts (ibus).
        if not folder.startswith(THIRD_PARTY_ROOT + "/"):
            return [found]
        return [found, *(own for own in _app_programs(found) if own != found)]
    if folder == WRAPPER_DIR and _shared_wrapper(found):
        # The program of the same name, else the one of the name the link
        # names (chrome to google-chrome-stable). With neither, the wrapper
        # hands over to a program that is not there, and nothing runs.
        named = os.path.join(PROGRAM_DIR, os.path.basename(os.readlink(found)))
        files = [named if not os.path.exists(twin) and os.path.exists(named) else twin]
    elif (
        os.path.exists(wrapper)
        and not _shared_wrapper(wrapper)
        and os.path.exists(twin)
        and not os.path.samefile(wrapper, twin)
    ):
        files = [twin, wrapper]
    else:
        files = [found]
    for command in list(files):
        files += [own for own in _app_programs(command) if own not in files]
    return files


def expand_blocks(paths: list[str]) -> tuple[list[str], list[str]]:
    """The saved blocks *paths* with every file of their programs, and the
    paths no block holds any more (a link to a shared wrapper)."""
    kept = sorted({file for path in paths for file in program_files(path)})
    held = set(map(os.path.realpath, kept))
    return kept, [path for path in paths if os.path.realpath(path) not in held]


def _shared_wrapper(path: str) -> bool:
    return os.path.islink(path) and os.path.dirname(os.path.realpath(path)) == WRAPPER_DIR


def _app_programs(command: str) -> list[str]:
    """The programs in the app's own folder below PRIVATE_ROOTS, found from
    *command*: the folder it links into (Vivaldi, LibreOffice), the one its
    script execs by full path (Firefox, Brave, Chrome), or a folder of its name
    holding a program of its name, for a compiled launcher (Chromium). Pamac's
    window brings the other programs of Pamac that install."""
    real = os.path.realpath(command)
    name = os.path.basename(command)
    entries = [real, *map(os.path.realpath, _exec_targets(real))]
    entries += [os.path.realpath(os.path.join(root, name, name)) for root in PRIVATE_ROOTS]
    programs: set[str] = set()
    for entry in entries:
        folder = os.path.dirname(entry)
        if os.path.exists(entry) and _app_folder(folder, name, entry):
            programs.update(_programs_in(folder))
            # A script the launcher hands over to (Steam's) is no ELF program,
            # but a child could start it by its path all the same.
            if entry != real and _executable_file(entry):
                programs.add(entry)
    if real == os.path.join(PROGRAM_DIR, "pamac-manager"):
        # The session service installs AppImages and Flatpaks for the user,
        # which ask for no password, for whoever calls it over D-Bus.
        others = [os.path.join(PROGRAM_DIR, other) for other in ("pamac", "pamac-session")]
        programs.update(filter(os.path.exists, others))
    return sorted(programs)


def _app_folder(folder: str, name: str, entry: str) -> bool:
    """Whether *folder* holds the files of the app *name* runs: a folder on
    its path below PRIVATE_ROOTS shares a word with *name* (firefox,
    brave-browser for brave, google for google-chrome-stable), only the owner
    of that root can change any of them, and the search path's links reach no
    program in it but *entry*, unlike a runtime's or a toolkit's folder (Java,
    Qt)."""
    root = next((root for root in PRIVATE_ROOTS if folder.startswith(root + "/")), None)
    if root is None or _words(name).isdisjoint(_words(folder[len(root) :]) - _GENERIC):
        return False
    try:
        owner = os.stat(root).st_uid
        path = folder
        while path != root:
            info = os.stat(path)
            if info.st_uid != owner or info.st_mode & 0o022:
                return False
            path = os.path.dirname(path)
    except OSError:
        return False
    return all(os.path.dirname(target) != folder or target == entry for target in _linked())


def _words(name: str) -> set[str]:
    return {word for word in _WORD_BREAK.split(name.lower()) if len(word) > 2}


def _linked() -> frozenset[str]:
    return _link_targets(PROGRAM_DIR, os.stat(PROGRAM_DIR).st_mtime_ns)


@functools.lru_cache(maxsize=1)
def _link_targets(folder: str, _changed: int) -> frozenset[str]:
    """The files the links in *folder* reach, as of its change time *_changed*."""
    with os.scandir(folder) as entries:
        return frozenset(os.path.realpath(entry.path) for entry in entries if entry.is_symlink())


def _open_regular(path: str) -> int | None:
    """A descriptor of the regular file *path*, never of a link, a FIFO or a
    device someone swapped in for it; None otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    if stat.S_ISREG(os.fstat(fd).st_mode):
        return fd
    os.close(fd)
    return None


def _exec_targets(path: str) -> list[str]:
    """The full paths the launch script at *path* execs."""
    fd = _open_regular(path)
    if fd is None:
        return []
    try:
        with open(fd, "rb") as script:
            if script.read(2) != b"#!":
                return []
            text = script.read(_SCRIPT_LIMIT)
    except OSError:
        return []
    return [os.fsdecode(target) for target in _EXEC.findall(text)]


def _executable_file(path: str) -> bool:
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and bool(info.st_mode & 0o111)


def _programs_in(folder: str) -> list[str]:
    try:
        with os.scandir(folder) as entries:
            return [
                entry.path
                for entry in entries
                if entry.is_file(follow_symlinks=False)
                and entry.stat(follow_symlinks=False).st_mode & 0o111
                and _is_program(entry.path)
            ]
    except OSError:
        return []


def _is_program(path: str) -> bool:
    """An ELF file the kernel can start: a fixed-address executable, or a
    position-independent one that names its loader. Libraries name none, but
    for the C library, which runs as a program too."""
    fd = _open_regular(path)
    if fd is None:
        return False
    try:
        with open(fd, "rb") as elf:
            header = elf.read(64)
            if len(header) < 6 or header[:4] != b"\x7fELF":
                return False
            if header[4] not in (1, 2) or header[5] not in (1, 2):
                return False
            order = "<" if header[5] == 1 else ">"
            wide = header[4] == 2
            if len(header) < (64 if wide else 52):
                return False
            kind: int = struct.unpack_from(order + "H", header, 16)[0]
            if kind != _ET_DYN:
                return kind == _ET_EXEC
            (table_offset,) = struct.unpack_from(
                order + ("Q" if wide else "I"), header, 32 if wide else 28
            )
            entry_size, count = struct.unpack_from(order + "2H", header, 54 if wide else 42)
            if entry_size != (56 if wide else 32) or table_offset >= os.fstat(fd).st_size:
                return False
            elf.seek(table_offset)
            table = elf.read(min(entry_size * count, _TABLE_LIMIT))
    except OSError:
        return False
    interp = struct.pack(order + "I", _PT_INTERP)
    return any(table[start : start + 4] == interp for start in range(0, len(table), entry_size))
