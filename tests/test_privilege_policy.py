"""Who the shipped polkit and D-Bus files let act on supervision.

Guards: security refusal: turning tracking on always asks for the
administrator password, a supervised session never gets a prompt for the
app's actions, and the bus lets callers reach only the daemon's named methods,
which decide themselves who is answered."""

import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

SHARE = Path(__file__).resolve().parents[1] / "big-parental-controls" / "usr" / "share"
POLICY = SHARE / "polkit-1" / "actions" / "br.com.biglinux.parental-controls.policy"
RULES = SHARE / "polkit-1" / "rules.d" / "50-big-parental-controls.rules"
BUS_POLICY = SHARE / "dbus-1" / "system.d" / "br.com.biglinux.ParentalDaemon.conf"


def _defaults(action_id: str) -> dict[str, str]:
    for action in ET.parse(POLICY).getroot().iter("action"):
        if action.get("id") == action_id:
            return {child.tag: child.text for child in action.find("defaults")}
    raise AssertionError(f"{action_id} is not in {POLICY.name}")


def test_enable_monitoring_always_asks() -> None:
    assert _defaults("br.com.biglinux.parental-controls.enable-monitoring") == {
        "allow_any": "auth_admin",
        "allow_inactive": "auth_admin",
        "allow_active": "auth_admin",
    }


@pytest.mark.parametrize(
    "action_id",
    [
        "br.com.biglinux.parental-controls.manage-groups",
        "br.com.biglinux.parental-controls.manage-settings",
        "br.com.biglinux.parental-controls.enable-monitoring",
    ],
)
def test_actions_take_an_administrator(action_id: str) -> None:
    assert all(value.startswith("auth_admin") for value in _defaults(action_id).values())


def test_bus_allows_only_named_methods() -> None:
    open_interfaces = {"org.freedesktop.DBus.Properties", "org.freedesktop.DBus.Introspectable"}
    for policy in ET.parse(BUS_POLICY).getroot().iter("policy"):
        for allow in policy.iter("allow"):
            if allow.get("own"):
                assert policy.get("user") == "root"
                continue
            assert allow.get("send_member") or allow.get("send_interface") in open_interfaces


@pytest.mark.parametrize(
    ("action_id", "supervised", "result"),
    [
        ("br.com.biglinux.parental-controls.manage-settings", True, "NO"),
        ("br.com.biglinux.parental-controls.enable-monitoring", True, "NO"),
        ("br.com.biglinux.parental-controls.manage-groups", True, "NO"),
        ("br.com.biglinux.parental-controls.manage-settings", False, None),
        ("br.com.biglinux.parental-controls.manage-groups", False, None),
        ("org.freedesktop.udisks2.filesystem-mount", True, "AUTH_ADMIN"),
        ("org.freedesktop.udisks2.filesystem-mount", False, None),
    ],
)
def test_rule_in_a_supervised_session(action_id: str, supervised: bool, result: str | None) -> None:
    """Runs the shipped rule with node, as polkit runs it."""
    script = f"""
    const results = {{NO: "NO", AUTH_ADMIN: "AUTH_ADMIN"}};
    let rule;
    new Function("polkit", require("fs").readFileSync({json.dumps(str(RULES))}, "utf8"))(
        {{addRule: f => {{ rule = f; }}, Result: results}});
    const subject = {{isInGroup: group => group === "supervised" && {json.dumps(supervised)}}};
    console.log(JSON.stringify(rule({{id: {json.dumps(action_id)}}}, subject) ?? null));
    """
    out = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=True, timeout=30
    )
    assert json.loads(out.stdout) == result
