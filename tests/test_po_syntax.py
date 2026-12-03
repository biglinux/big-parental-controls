"""Every catalog compiles, and the shipped .mo files are built from it.

msgfmt is the authority on gettext syntax: a catalog it rejects never
reaches users, and a stale .mo shows translations the .po no longer has.
"""

import gettext
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
LOCALE = REPO / "big-parental-controls" / "locale"
MO_BASE = REPO / "big-parental-controls" / "usr" / "share" / "locale"
DOMAIN = "big-parental-controls"
PO_FILES = sorted(LOCALE.glob("*.po"))

needs_gettext = pytest.mark.skipif(
    not (shutil.which("msgfmt") and shutil.which("msgunfmt")),
    reason="gettext tools not installed",
)


def _messages(mo: Path) -> str:
    """The catalog's messages without its header entry, which comes first."""
    text = subprocess.run(
        ["msgunfmt", "--sort-output", str(mo)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    return text.split("\n\n", 1)[1] if "\n\n" in text else ""


def test_po_files_found() -> None:
    assert PO_FILES


@needs_gettext
@pytest.mark.parametrize("po", PO_FILES, ids=lambda p: p.stem)
def test_catalog_compiles_and_matches_shipped_mo(po: Path, tmp_path: Path) -> None:
    built = tmp_path / f"{DOMAIN}.mo"
    result = subprocess.run(
        ["msgfmt", "--check", "-o", str(built), str(po)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    shipped = MO_BASE / po.stem / "LC_MESSAGES" / f"{DOMAIN}.mo"
    assert shipped.is_file(), f"{shipped} missing: run update_translations.sh"
    assert _messages(shipped) == _messages(built), f"{shipped} is stale"
    # The app loads it with Python's gettext, which reads the charset header.
    with shipped.open("rb") as mo:
        gettext.GNUTranslations(mo)


def test_no_mo_without_catalog() -> None:
    """A .mo left from a renamed or dropped catalog keeps shipping old text."""
    shipped = {mo.parent.parent.name for mo in MO_BASE.glob(f"*/LC_MESSAGES/{DOMAIN}.mo")}
    assert shipped == {po.stem for po in PO_FILES}
