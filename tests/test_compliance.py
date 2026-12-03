"""Tests for legal compliance — verify required legal references exist in source code.

These tests scan source files for required legal text, so they don't
need GTK or a running display.
"""

import pathlib

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parent.parent / "src"
UI_PAGES_DIR = SRC_DIR / "big_parental_controls" / "ui" / "pages"
UI_DIR = SRC_DIR / "big_parental_controls" / "ui"
# The window a supervised session opens from its tray icon.
CHILD_VIEW_PATH = UI_PAGES_DIR / "supervised_view.py"


def _read_source(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


class TestLegalReferencesInWelcome:
    """Legal framework references must exist in the main view."""

    @pytest.fixture(autouse=True)
    def _load_source(self) -> None:
        self.source = _read_source(UI_PAGES_DIR / "main_view.py")

    def test_eca_digital_reference(self) -> None:
        assert "15.211/2025" in self.source

    def test_lgpd_reference(self) -> None:
        assert "13.709/2018" in self.source

    def test_gdpr_reference(self) -> None:
        assert "2016/679" in self.source

    def test_uk_children_code_reference(self) -> None:
        assert "Children's Code" in self.source

    def test_eu_dsa_reference(self) -> None:
        assert "2022/2065" in self.source


class TestSupportChannels:
    """Support channels must exist in the codebase."""

    @pytest.fixture(autouse=True)
    def _load_sources(self) -> None:
        main_view = _read_source(UI_PAGES_DIR / "main_view.py")
        child_view = _read_source(CHILD_VIEW_PATH)
        self.all_sources = main_view + child_view

    def test_cvv_188_present(self) -> None:
        assert "CVV 188" in self.all_sources or "CVV" in self.all_sources

    def test_safernet_present(self) -> None:
        assert "SaferNet" in self.all_sources or "safernet" in self.all_sources

    def test_disque_100_present(self) -> None:
        assert "Disque 100" in self.all_sources


class TestConsentDialog:
    """The consent dialog tells the parent what an informed choice needs
    (ECA Digital art. 7, §1; LGPD art. 9 and 14, §6, through ECA Digital art. 16):
    what is kept, what is not, why, who sees it, where, for how long, that the
    child is told, and how to undo it. The owner approved its wording."""

    @pytest.fixture(autouse=True)
    def _load_source(self) -> None:
        self.source = _read_source(UI_DIR / "compliance.py")

    @pytest.mark.parametrize(
        "fact",
        [
            "how many minutes %(user)s used each program",
            "Never stored:",
            "What it is for:",
            "Who sees it:",
            "only on this computer",
            "deleted automatically after 30 days",
            "%(user)s is told:",
            "You can turn it off at any time",
            "Turned off, you see only the total time of use per day.",
        ],
    )
    def test_consent_states(self, fact: str) -> None:
        assert fact in self.source

    def test_refusal_is_the_default(self) -> None:
        consent = self.source.split("def show_consent_dialog", 1)[1].split("\ndef ", 1)[0]
        assert 'set_default_response("cancel")' in consent
        assert 'set_close_response("cancel")' in consent


class TestPrivacyStatements:
    """Privacy and data handling statements."""

    @pytest.fixture(autouse=True)
    def _load_source(self) -> None:
        detail = _read_source(UI_PAGES_DIR / "user_detail_page.py")
        compliance = _read_source(UI_DIR / "compliance.py")
        self.combined = detail + compliance

    def test_local_only_statement(self) -> None:
        assert "only on this computer" in self.combined

    def test_delete_data_right(self) -> None:
        assert "LGPD Art. 18" in self.combined

    def test_export_data_right(self) -> None:
        assert "GDPR Art. 20" in self.combined


class TestNoExternalTransmission:
    """Verify service code doesn't import HTTP/network libraries."""

    def test_no_requests_import(self) -> None:
        services_dir = SRC_DIR / "big_parental_controls" / "services"
        for py_file in services_dir.glob("*.py"):
            source = _read_source(py_file)
            assert "import requests" not in source, (
                f"HTTP library found in {py_file.name}"
            )
            assert "import urllib.request" not in source, (
                f"HTTP library found in {py_file.name}"
            )
            assert "import httpx" not in source, (
                f"HTTP library found in {py_file.name}"
            )

    def test_no_socket_in_activity(self) -> None:
        activity = _read_source(
            SRC_DIR / "big_parental_controls" / "services" / "activity_service.py"
        )
        assert "import socket" not in activity


class TestIndicatorTransparency:
    """Indicator must inform child about monitoring (Children's Code Std 11)."""

    @pytest.fixture(autouse=True)
    def _load_source(self) -> None:
        self.source = _read_source(CHILD_VIEW_PATH)

    def test_monitoring_info_present(self) -> None:
        assert "What your guardian sees" in self.source

    def test_usage_time_display(self) -> None:
        assert "left today" in self.source
