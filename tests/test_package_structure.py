"""Integration-style tests that verify the desktop entry and package structure."""

import os
import re
import shlex
import subprocess
import tempfile
import unittest

from gi.repository import GioUnix

# Base directory of the package
PKG_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "big-parental-controls",
)


class TestDesktopEntry(unittest.TestCase):
    """Validate the .desktop file."""

    def setUp(self):
        self.desktop_file = os.path.join(
            PKG_DIR, "usr", "share", "applications", "big-parental-controls.desktop"
        )

    def test_desktop_file_exists(self):
        self.assertTrue(os.path.isfile(self.desktop_file))

    def test_desktop_file_has_required_keys(self):
        with open(self.desktop_file) as f:
            content = f.read()

        required_keys = [
            "Type=Application",
            "Name=",
            "Comment=",
            "Exec=big-parental-controls",
            "Icon=big-parental-controls",
            "Categories=",
            "Terminal=false",
        ]
        for key in required_keys:
            self.assertIn(key, content, f"Missing key: {key}")

    def test_desktop_file_has_pt_br_translation(self):
        with open(self.desktop_file) as f:
            content = f.read()

        self.assertIn("Name[pt_BR]=", content)
        self.assertIn("Comment[pt_BR]=", content)

    def test_desktop_file_has_settings_category(self):
        with open(self.desktop_file) as f:
            content = f.read()

        self.assertIn("Settings", content)


class TestPackageStructure(unittest.TestCase):
    """Validate the package directory structure."""

    def test_launcher_exists(self):
        path = os.path.join(PKG_DIR, "usr", "bin", "big-parental-controls")
        self.assertTrue(os.path.isfile(path))

    def test_icon_exists(self):
        path = os.path.join(
            PKG_DIR,
            "usr",
            "share",
            "icons",
            "hicolor",
            "scalable",
            "apps",
            "big-parental-controls.svg",
        )
        self.assertTrue(os.path.isfile(path))

    def test_polkit_rules_exists(self):
        path = os.path.join(
            PKG_DIR,
            "usr",
            "share",
            "polkit-1",
            "rules.d",
            "50-big-parental-controls.rules",
        )
        self.assertTrue(os.path.isfile(path))

    def test_dbus_service_file_exists(self):
        path = os.path.join(
            PKG_DIR,
            "usr",
            "share",
            "dbus-1",
            "services",
            "br.com.biglinux.AgeSignal.service",
        )
        self.assertTrue(os.path.isfile(path))

    def test_dbus_interface_xml_exists(self):
        path = os.path.join(
            PKG_DIR,
            "usr",
            "share",
            "dbus-1",
            "interfaces",
            "br.com.biglinux.AgeSignal.xml",
        )
        self.assertTrue(os.path.isfile(path))

    def test_systemd_user_service_exists(self):
        path = os.path.join(PKG_DIR, "usr", "lib", "systemd", "user", "big-age-signal.service")
        self.assertTrue(os.path.isfile(path))

    def test_rust_age_signal_source_exists(self):
        age_signal_dir = os.path.join(PKG_DIR, "..", "big-age-signal")
        self.assertTrue(
            os.path.isdir(age_signal_dir),
            "Missing big-age-signal Rust source directory",
        )
        cargo_toml = os.path.join(age_signal_dir, "Cargo.toml")
        self.assertTrue(
            os.path.isfile(cargo_toml),
            "Missing big-age-signal/Cargo.toml",
        )


class TestPkgbuild(unittest.TestCase):
    """Validate PKGBUILD structure."""

    def setUp(self):
        self.pkgbuild = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "pkgbuild",
            "PKGBUILD",
        )

    def test_pkgbuild_exists(self):
        self.assertTrue(os.path.isfile(self.pkgbuild))

    def test_pkgbuild_has_pkgname(self):
        with open(self.pkgbuild) as f:
            content = f.read()
        self.assertIn("pkgname=big-parental-controls", content)

    def test_pkgbuild_has_required_depends(self):
        with open(self.pkgbuild) as f:
            content = f.read()
        block = re.search(r"^depends=\((.*?)^\)", content, re.S | re.M)[1]
        depends = set(re.findall(r"'([^']+)'", block))
        required_deps = {
            "python",
            "python-gobject",
            "gtk4",
            "libadwaita",
            "libmalcontent",
            "malcontent",
            "accountsservice",
            "polkit",
        }
        self.assertLessEqual(required_deps, depends)

    def test_install_file_exists(self):
        install_file = os.path.join(os.path.dirname(self.pkgbuild), "big-parental-controls.install")
        self.assertTrue(os.path.isfile(install_file))

    def test_install_file_creates_group(self):
        install_file = os.path.join(os.path.dirname(self.pkgbuild), "big-parental-controls.install")
        with open(install_file) as f:
            content = f.read()
        self.assertIn("supervised", content)
        self.assertIn("groupadd", content)


class TestMalcontentPanel(unittest.TestCase):
    """Guards: regression: malcontent's panel stays out of the menu while
    Parental Controls is installed, and comes back when it is removed."""

    PANEL = "/usr/share/applications/org.freedesktop.MalcontentControl.desktop"

    def test_hidden_then_restored(self):
        hook = os.path.join(
            PKG_DIR,
            "usr",
            "share",
            "libalpm",
            "hooks",
            "big-parental-controls-hide-malcontent.hook",
        )
        install = os.path.join(
            os.path.dirname(PKG_DIR), "pkgbuild", "big-parental-controls.install"
        )
        with open(hook) as f:
            exec_line = next(line for line in f if line.startswith("Exec = "))
        # pacman splits Exec as shlex does for quotes without escapes.
        hide = shlex.split(exec_line.removeprefix("Exec = "))
        self.assertIn(self.PANEL, hide[-1])
        with open(install) as f:
            show = next(line for line in f if self.PANEL in line)

        with tempfile.TemporaryDirectory() as tmp:
            panel = os.path.join(tmp, "panel.desktop")
            with open(panel, "w") as f:
                f.write(
                    "[Desktop Entry]\nName=Parental Controls\nExec=true\nType=Application\n"
                    "Actions=Render;\n\n[Desktop Action Render]\nName=Render\nExec=true\n"
                )
            missing = os.path.join(tmp, "missing.desktop")
            subprocess.run(
                [*hide[:-1], hide[-1].replace(self.PANEL, missing)], check=True, timeout=10
            )
            for _ in range(2):
                subprocess.run(
                    [*hide[:-1], hide[-1].replace(self.PANEL, panel)], check=True, timeout=10
                )
            self.assertFalse(GioUnix.DesktopAppInfo.new_from_filename(panel).should_show())
            with open(panel) as f:
                self.assertEqual(f.read().count("NoDisplay"), 1)

            subprocess.run(["bash", "-c", show.replace(self.PANEL, panel)], check=True, timeout=10)
            self.assertTrue(GioUnix.DesktopAppInfo.new_from_filename(panel).should_show())


class TestDBusServiceFile(unittest.TestCase):
    """Validate D-Bus service file format."""

    def setUp(self):
        self.service_file = os.path.join(
            PKG_DIR,
            "usr",
            "share",
            "dbus-1",
            "services",
            "br.com.biglinux.AgeSignal.service",
        )

    def test_has_dbus_service_section(self):
        with open(self.service_file) as f:
            content = f.read()
        self.assertIn("[D-BUS Service]", content)

    def test_has_bus_name(self):
        with open(self.service_file) as f:
            content = f.read()
        self.assertIn("Name=br.com.biglinux.AgeSignal", content)

    def test_has_exec(self):
        with open(self.service_file) as f:
            content = f.read()
        self.assertIn("Exec=", content)


class TestSystemdService(unittest.TestCase):
    """Validate systemd user service file."""

    def setUp(self):
        self.service_file = os.path.join(
            PKG_DIR, "usr", "lib", "systemd", "user", "big-age-signal.service"
        )

    def test_has_unit_section(self):
        with open(self.service_file) as f:
            content = f.read()
        self.assertIn("[Unit]", content)
        self.assertIn("[Service]", content)
        self.assertIn("[Install]", content)

    def test_is_dbus_type(self):
        with open(self.service_file) as f:
            content = f.read()
        self.assertIn("Type=dbus", content)

    def test_has_matching_bus_name(self):
        with open(self.service_file) as f:
            content = f.read()
        self.assertIn("BusName=br.com.biglinux.AgeSignal", content)


if __name__ == "__main__":
    unittest.main()
