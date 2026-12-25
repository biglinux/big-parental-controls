"""Which files a block on an app's program holds.

Guards: security refusal: a child cannot start a blocked app through the
distribution's program behind a BigLinux wrapper or through the binaries of
the app's own folder, while the wrapper several browsers share and the folders
of runtimes, toolkits and the system are never held; persisted data: blocks
saved with fewer files are extended."""

import struct
from pathlib import Path

import pytest

from big_parental_controls import program_files as module
from big_parental_controls.program_files import expand_blocks, program_files


def _script(path: Path, body: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)
    return path


def _elf_bytes(
    kind: int = 3,
    interp: bool = True,
    order: str = "<",
    wide: bool = True,
    table_offset: int | None = None,
    entry_size: int | None = None,
) -> bytes:
    """An ELF header and program table (System V gABI): *kind* 2 is a
    fixed-address executable, 3 a position-independent one or a library; a
    table entry of type 3 (PT_INTERP) names the loader, 1 (PT_LOAD) does not."""
    header_size, size = (64, 56) if wide else (52, 32)
    offset = header_size if table_offset is None else table_offset
    ident = b"\x7fELF" + bytes([2 if wide else 1, 1 if order == "<" else 2, 1]) + bytes(9)
    fields = "HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"
    sizes = (header_size, size if entry_size is None else entry_size, 2, 64, 0, 0)
    header = ident + struct.pack(order + fields, kind, 62, 1, 0, offset, 0, 0, *sizes)
    table = b"".join(
        struct.pack(order + "I", kind_of) + bytes(size - 4) for kind_of in (6, 3 if interp else 1)
    )
    return header + table


def _elf(path: Path, kind: int = 3, interp: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_elf_bytes(kind, interp))
    path.chmod(0o755)
    return path


@pytest.mark.parametrize(
    ("content", "program"),
    [
        (_elf_bytes(), True),
        (_elf_bytes(kind=2, interp=False), True),
        (_elf_bytes(order=">", wide=False), True),
        (_elf_bytes(interp=False), False),
        (_elf_bytes(kind=1), False),
        (_elf_bytes()[:40], False),
        (b"\x7fELF", False),
        (b"\x7fELF\x02", False),
        (_elf_bytes(table_offset=1 << 63), False),
        (_elf_bytes(table_offset=(1 << 64) - 1), False),
        (_elf_bytes(entry_size=0), False),
        (_elf_bytes(entry_size=0xFFFF), False),
        (b"#!/bin/sh\nexec true\n", False),
        (b"", False),
    ],
)
def test_elf_programs(tmp_path: Path, content: bytes, program: bool) -> None:
    """Guards: security refusal: a malformed header from a folder in /opt
    is no program and never stops the root helper."""
    (tmp_path / "file").write_bytes(content)
    assert module._is_program(str(tmp_path / "file")) is program


@pytest.fixture
def system(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    local, usr, lib, opt = (tmp_path / name for name in ("local", "usr", "lib", "opt"))
    for folder in (local, usr, lib, opt):
        folder.mkdir()
    monkeypatch.setattr(module, "PROGRAM_DIR", str(usr))
    monkeypatch.setattr(module, "WRAPPER_DIR", str(local))
    monkeypatch.setattr(module, "PRIVATE_ROOTS", (str(lib), str(opt)))
    monkeypatch.setattr(module, "THIRD_PARTY_ROOT", str(opt))
    (tmp_path / "sbin").symlink_to(usr)
    monkeypatch.setenv("PATH", f"{local}:{tmp_path / 'sbin'}:{usr}")
    return tmp_path


def test_program_files(system: Path) -> None:
    local, usr, lib, opt = (system / name for name in ("local", "usr", "lib", "opt"))
    firefox = lib / "firefox"
    _script(usr / "firefox", f'exec {firefox / "firefox"} "$@"\n')
    _script(local / "firefox", f'exec {usr / "firefox"} "$@"\n')
    _elf(firefox / "firefox")
    _elf(firefox / "firefox-bin", kind=2, interp=False)
    _elf(firefox / "libxul.so", interp=False)
    (firefox / "application.ini").write_text("[App]\n")

    _script(usr / "brave", f"exec -a brave '{lib / 'brave-browser' / 'brave'}' --flag\n")
    _elf(lib / "brave-browser" / "brave")
    (local / "brave").symlink_to(_script(local / "chromium-base", 'exec "${0/local/}"\n'))

    chrome = opt / "google" / "chrome"
    _script(usr / "google-chrome-stable", f'exec {chrome / "google-chrome"} $FLAGS "$@"\n')
    _script(chrome / "google-chrome", 'HERE=${0%/*}\nexec -a "$0" "$HERE/chrome" "$@"\n')
    _elf(chrome / "chrome")
    _elf(chrome / "chrome-sandbox")

    office = lib / "libreoffice" / "program"
    (usr / "libreoffice").symlink_to(_script(office / "soffice", 'exec "$sd_prog/oosplash"\n'))
    _elf(office / "oosplash")

    _elf(lib / "jvm" / "bin" / "java")
    _elf(lib / "jvm" / "bin" / "javac")
    (usr / "java").symlink_to(lib / "jvm" / "bin" / "java")
    _script(usr / "cards", f"exec {lib / 'jvm' / 'bin' / 'java'} -jar cards.jar\n")

    jdk = lib / "jvm" / "java-17" / "bin"
    _elf(jdk / "jshell")
    _elf(jdk / "java")
    _elf(lib / "electron44" / "electron")
    _script(usr / "electron44", f'exec {lib / "electron44" / "electron"} "$@"\n')
    _script(usr / "signal", f"exec {lib / 'electron44' / 'electron'} app.asar\n")
    qt = lib / "qt6" / "bin"
    (usr / "designer6").symlink_to(_elf(qt / "designer"))
    (usr / "qmake6").symlink_to(_elf(qt / "qmake"))
    (usr / "vivaldi-stable").symlink_to(_script(opt / "vivaldi" / "vivaldi"))
    _elf(opt / "vivaldi" / "vivaldi-bin")
    (local / "chrome").symlink_to(local / "chromium-base")
    (local / "chrome-beta").symlink_to(_script(local / "google-chrome-beta"))
    _script(usr / "google-chrome-beta")
    (local / "edge").symlink_to(_script(local / "microsoft-edge"))
    _elf(usr / "chromium")
    _elf(lib / "chromium" / "chromium")
    _elf(lib / "chromium" / "chrome_crashpad_handler")
    (usr / "init").symlink_to(_elf(lib / "systemd" / "systemd"))
    _elf(lib / "systemd" / "systemd-executor")
    ibus = _elf(lib / "ibus" / "ibus-ui-gtk3")
    _elf(lib / "ibus" / "ibus-portal")
    (usr / "heroic").symlink_to(_elf(opt / "Heroic" / "heroic"))
    _elf(opt / "Heroic" / "chrome-sandbox")
    (usr / "shared-game").symlink_to(_elf(opt / "shared-game" / "shared-game"))
    _elf(opt / "shared-game" / "helper")
    (opt / "shared-game").chmod(0o775)
    bricscad = opt / "bricsys" / "bricscad" / "v26"
    (usr / "bricscad-v26").symlink_to(_script(bricscad / "bricscad.sh"))
    _elf(bricscad / "bricscad")
    _elf(opt / "lib" / "bin" / "tool")
    (usr / "bin-tool").symlink_to(opt / "lib" / "bin" / "tool")

    steam = lib / "steam"
    _script(usr / "steam", f'exec {steam / "steam"} "$@"\n')
    (steam / "steam").parent.mkdir(parents=True)
    (steam / "steam").symlink_to(_script(steam / "bin_steam.sh"))

    _script(usr / "qdbus")
    (local / "qdbus").symlink_to(_script(usr / "qdbus6"))
    _script(local / "game")
    _script(usr / "kate")

    _elf(usr / "pamac-manager")
    _script(local / "pamac-manager", f'exec {usr / "pamac-manager"} "$@"\n')
    (usr / "pamac-installer").symlink_to("pamac-manager")

    def files(program: str) -> list[str]:
        return [str(Path(file).relative_to(system)) for file in program_files(program)]

    ff = ["lib/firefox/firefox", "lib/firefox/firefox-bin"]
    assert files("firefox") == ["usr/firefox", "local/firefox", *ff]
    assert files(str(local / "firefox")) == ["usr/firefox", "local/firefox", *ff]
    assert files(str(usr / "firefox")) == ["usr/firefox", "local/firefox", *ff]
    assert files("brave") == ["usr/brave", "lib/brave-browser/brave"]
    assert files("google-chrome-stable") == [
        "sbin/google-chrome-stable",
        "opt/google/chrome/chrome",
        "opt/google/chrome/chrome-sandbox",
        "opt/google/chrome/google-chrome",
    ]
    assert files("steam") == ["sbin/steam", "lib/steam/bin_steam.sh"]
    assert files("libreoffice") == ["sbin/libreoffice", "lib/libreoffice/program/oosplash"]
    assert files("cards") == ["sbin/cards"]
    assert files(str(jdk / "jshell")) == ["lib/jvm/java-17/bin/jshell"]
    assert files("signal") == ["sbin/signal"]
    assert files("designer6") == ["sbin/designer6"]
    assert files("vivaldi-stable") == ["sbin/vivaldi-stable", "opt/vivaldi/vivaldi-bin"]
    assert files("chrome") == ["usr/chrome"]
    assert files("chrome-beta") == ["usr/google-chrome-beta"]
    assert files("edge") == ["usr/edge"]
    assert files(str(chrome / "google-chrome")) == [
        "opt/google/chrome/google-chrome",
        "opt/google/chrome/chrome",
        "opt/google/chrome/chrome-sandbox",
    ]
    assert files("chromium") == [
        "sbin/chromium",
        "lib/chromium/chrome_crashpad_handler",
        "lib/chromium/chromium",
    ]
    assert files("init") == ["sbin/init"]
    assert files(str(ibus)) == ["lib/ibus/ibus-ui-gtk3"]
    assert files("heroic") == ["sbin/heroic", "opt/Heroic/chrome-sandbox", "opt/Heroic/heroic"]
    assert files("shared-game") == ["sbin/shared-game"]
    assert files("bricscad-v26") == ["sbin/bricscad-v26", "opt/bricsys/bricscad/v26/bricscad"]
    assert files("bin-tool") == ["sbin/bin-tool"]
    assert files("qdbus") == ["usr/qdbus", "local/qdbus"]
    assert files("game") == ["local/game"]
    assert files("kate") == ["sbin/kate"]
    assert files("pamac-manager") == ["usr/pamac-manager", "local/pamac-manager"]
    _elf(usr / "pamac")
    assert files("pamac-manager") == ["usr/pamac-manager", "local/pamac-manager", "usr/pamac"]
    assert files("pamac-installer") == ["sbin/pamac-installer", "usr/pamac"]
    assert files("pamac") == ["sbin/pamac"]
    assert program_files("missing") == ["missing"]
    assert program_files(str(opt / "gone")) == [str(opt / "gone")]


def test_saved_blocks_expanded(system: Path) -> None:
    local, usr, lib = system / "local", system / "usr", system / "lib"
    _script(usr / "firefox", f"exec {lib / 'firefox' / 'firefox'}\n")
    _script(local / "firefox", f"exec {usr / 'firefox'}\n")
    _elf(lib / "firefox" / "firefox")
    _script(usr / "brave")
    (local / "brave").symlink_to(_script(local / "chromium-base"))
    gone = str(usr / "uninstalled")
    saved = [str(local / "firefox"), str(system / "sbin" / "firefox"), str(local / "brave"), gone]
    kept, dropped = expand_blocks(saved)
    held = ["local/firefox", "usr/firefox", "lib/firefox/firefox", "usr/brave"]
    assert kept == sorted([*(str(system / path) for path in held), gone])
    assert dropped == [str(local / "brave")]


def test_saved_pamac_expanded(system: Path) -> None:
    """The pamac command installs what the window does, so a list saved before
    it existed gains it, also one that names the window by its installer link."""
    usr = system / "usr"
    manager, installer = str(usr / "pamac-manager"), usr / "pamac-installer"
    pacman, pamac = str(_elf(usr / "pacman")), str(_elf(usr / "pamac"))
    _elf(usr / "pamac-manager")
    installer.symlink_to("pamac-manager")
    assert expand_blocks([manager]) == ([pamac, manager], [])
    assert expand_blocks([str(installer)]) == ([pamac, str(installer)], [])
    assert expand_blocks([pacman]) == ([pacman], [])
