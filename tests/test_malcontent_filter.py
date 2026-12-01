"""with_oars: new OARS ratings on an existing malcontent app filter.

Needs the Malcontent GIR (libmalcontent): skipped where it is missing.
"""

import pytest

gi = pytest.importorskip("gi")
try:
    gi.require_version("Malcontent", "0")
    from gi.repository import Malcontent
except (ValueError, ImportError):
    pytest.skip("libmalcontent GIR not installed", allow_module_level=True)

from big_parental_controls.services.malcontent_service import with_oars  # noqa: E402

_V = Malcontent.AppFilterOarsValue


def _filter_with_blocklist() -> Malcontent.AppFilter:
    builder = Malcontent.AppFilterBuilder.new()
    builder.blocklist_path("/usr/bin/blocked-game")
    builder.blocklist_flatpak_ref("app/org.example.Game/x86_64/stable")
    builder.set_allow_user_installation(True)
    builder.set_oars_value("social-chat", _V.MILD)
    return builder.end()


def test_ratings_change_and_the_rest_is_kept() -> None:
    old = _filter_with_blocklist()
    new = Malcontent.AppFilter.deserialize(
        with_oars(old.serialize(), {"social-chat": _V.INTENSE, "violence-cartoon": _V.NONE}),
        1001,
    )
    assert new.get_oars_value("social-chat") == _V.INTENSE
    assert new.get_oars_value("violence-cartoon") == _V.NONE
    assert not new.is_path_allowed("/usr/bin/blocked-game")
    assert not new.is_flatpak_ref_allowed("app/org.example.Game/x86_64/stable")
    assert new.is_user_installation_allowed()
    assert not new.is_system_installation_allowed()


def test_no_ratings_lifts_every_content_limit() -> None:
    new = Malcontent.AppFilter.deserialize(
        with_oars(_filter_with_blocklist().serialize(), {}), 1001
    )
    assert new.get_oars_sections() == []
    assert not new.is_path_allowed("/usr/bin/blocked-game")
