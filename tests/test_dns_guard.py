"""The web filter's nftables rules: the DNS redirect and the guard rules that
refuse the usual ways around it, loaded by the helper's own functions into a
private network namespace."""

import ipaddress
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "big-parental-controls"
HELPER = PKG / "usr/lib/big-parental-controls/group-helper"
DOH_SERVERS = PKG / "usr/share/big-parental-controls/doh-servers.txt"

# Shared CDN ranges: refusing port 443 there would break ordinary websites.
CDN_RANGES = [
    ipaddress.ip_network(n)
    for n in ("104.16.0.0/13", "172.64.0.0/13", "2606:4700::/44", "2a06:98c0::/29")
]
# The Cloudflare resolver addresses sit inside its CDN's IPv6 block.
RESOLVER_EXCEPTIONS = [ipaddress.ip_network("2606:4700:4700::/48")]


def doh_entries() -> list[str]:
    lines = DOH_SERVERS.read_text(encoding="utf-8").splitlines()
    return [line.split("#", 1)[0].strip() for line in lines if line.split("#", 1)[0].strip()]


def test_doh_entries_are_dedicated_resolver_networks() -> None:
    entries = doh_entries()
    assert len(entries) > 20
    for entry in entries:
        network = ipaddress.ip_network(entry)
        if any(network.subnet_of(r) for r in RESOLVER_EXCEPTIONS if r.version == network.version):
            continue
        clash = [r for r in CDN_RANGES if r.version == network.version and network.overlaps(r)]
        assert not clash, f"{entry} is in a shared CDN range {clash}"


def helper_functions() -> str:
    """The helper's web filter functions, from its constants to the next section."""
    text = HELPER.read_text(encoding="utf-8")
    start = text.index("# Per-user web filter:")
    end = text.index("# Supervised accounts get no subordinate id mapping")
    return text[start:end]


def nft_in_namespace(script: str) -> subprocess.CompletedProcess[str]:
    """Run bash with the helper's functions as root of a new user and network
    namespace, where nft changes only that namespace's ruleset."""
    prelude = helper_functions() + f'\nDOH_SERVERS="{DOH_SERVERS}"\nset -e\n'
    return subprocess.run(
        ["unshare", "--user", "--map-root-user", "--net", "bash", "-c", prelude + script],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def can_use_namespace() -> bool:
    if not (shutil.which("unshare") and shutil.which("nft")):
        return False
    return nft_in_namespace("nft list tables").returncode == 0


needs_namespace = pytest.mark.skipif(
    not can_use_namespace(), reason="needs unshare, nft and unprivileged user namespaces"
)


def rules(listing: str, tag: str) -> list[str]:
    return [line.strip() for line in listing.splitlines() if f'comment "{tag}"' in line]


@needs_namespace
def test_filter_rules_replaced_and_removed_per_uid() -> None:
    result = nft_in_namespace(
        """
        set_dns_redirect 1234 185.228.168.168
        set_dns_redirect 12345 185.228.168.168
        set_dns_redirect 1234 1.1.1.3
        nft list table ip big_parental
        echo ---
        nft list table inet big_parental_guard
        echo ===
        set_dns_redirect 1234
        nft list ruleset
        """
    )
    assert result.returncode == 0, result.stderr
    applied, removed = result.stdout.split("===")
    redirect, guard = applied.split("---")

    assert rules(redirect, "bpc-uid-1234") == [
        'meta skuid 1234 udp dport 53 dnat to 1.1.1.3 comment "bpc-uid-1234"',
        'meta skuid 1234 tcp dport 53 dnat to 1.1.1.3 comment "bpc-uid-1234"',
    ]
    guard_rules = rules(guard, "bpc-uid-1234")
    assert len(guard_rules) == 4
    assert any("th dport 853 reject" in rule for rule in guard_rules)
    assert any("ip daddr @doh4" in rule and "th dport != 53 reject" in rule for rule in guard_rules)
    assert any(
        "ip6 daddr @doh6" in rule and "th dport != 53 reject" in rule for rule in guard_rules
    )
    # nft lists the IPv6-only match as the ICMPv6 reject it implies.
    assert any("th dport 53 reject with icmpv6" in rule for rule in guard_rules)
    for address in ("8.8.8.8", "9.9.9.9", "2001:4860:4860::8888", "45.90.28.0/24"):
        assert address in guard, address

    assert not rules(removed, "bpc-uid-1234")
    assert len(rules(removed, "bpc-uid-12345")) == 6


@needs_namespace
def test_removal_without_tables_succeeds() -> None:
    result = nft_in_namespace("set_dns_redirect 1234; nft list ruleset")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


@needs_namespace
def test_every_doh_entry_loaded() -> None:
    checks = "\n".join(
        f"nft get element inet big_parental_guard doh{ipaddress.ip_network(entry).version} "
        f"'{{ {entry} }}' >/dev/null || echo missing {entry}"
        for entry in doh_entries()
    )
    result = nft_in_namespace("guard_setup | nft -f -\nset +e\n" + checks)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    "config",
    [
        '{"provider": "cleanbrowsing", "dns1": "185.228.168.168", "dns2": "185.228.169.168"}',
        '{"dns1":"0.0.0.0"}',
        '{"dns1": "255.255.255.255", "dns2": "8.8.8.8"}',
        '{"dns2": "8.8.8.8", "dns1": "1.1.1.1"}',
        '{"dns1": "256.1.1.1"}',
        '{"dns1": "01.2.3.4"}',
        '{"dns1": "1.2.3"}',
        '{"dns1": "1.2.3.4.5"}',
        '{"dns2": "8.8.8.8"}',
        "not json",
    ],
)
def test_restore_reads_the_address_as_python_does(tmp_path: Path, config: str) -> None:
    """Oracle: ipaddress.IPv4Address, which dns-set validates with."""
    file = tmp_path / "1001.json"
    file.write_text(config, encoding="utf-8")
    prelude = helper_functions()
    fast = subprocess.run(
        ["bash", "-c", prelude + f'\nsaved_dns1 "{file}"'],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    reference = subprocess.run(
        ["bash", "-c", prelude + f'\ndns_address < "{file}"'],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert (fast.returncode == 0) == (reference.returncode == 0)
    assert fast.stdout == reference.stdout


def dns_set(tmp_path: Path, config: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the helper's dns-set as root of a new user and network namespace,
    with its state directories under tmp_path."""
    helper = tmp_path / "helper"
    text = HELPER.read_text(encoding="utf-8")
    for name, value in (
        ("DNS_DIR", tmp_path / "dns"),
        ("LOCK_DIR", tmp_path / "lock"),
        ("DOH_SERVERS", DOH_SERVERS),
    ):
        text = re.sub(rf"^{name}=.*$", f'{name}="{value}"', text, count=1, flags=re.M)
    helper.write_text(text, encoding="utf-8")
    result = subprocess.run(
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            "bash",
            str(helper),
            "dns-set",
            "1001",
            config,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return result, tmp_path / "dns/1001.json"


@needs_namespace
def test_dns_set_saves_what_the_app_sends(tmp_path: Path) -> None:
    config = '{"dns1": "9.9.9.9", "dns2": "149.112.112.112"}'
    result, saved = dns_set(tmp_path, config)
    assert result.returncode == 0, result.stderr
    assert saved.read_text(encoding="utf-8").strip() == config


@needs_namespace
@pytest.mark.parametrize(
    "config",
    [
        '{"dns1": 16843009}',
        '{"x": {"dns1": "9.9.9.9"}, "dns1": "1.1.1.1"}',
        '{"dns1": "9.9.9.9", "dns1": "1.1.1.1"}',
    ],
)
def test_dns_set_refuses_what_boot_would_read_differently(tmp_path: Path, config: str) -> None:
    """Guards: persisted format: a config that restore reads as another address is not saved."""
    result, saved = dns_set(tmp_path, config)
    assert result.returncode == 1
    assert "Invalid DNS config" in result.stderr
    assert not saved.exists()
