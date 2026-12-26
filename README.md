<div align="center">

# BigLinux Parental Controls

A native Linux parental controls suite for supervised accounts, safer browsing, screen time limits, and local-first child protection on BigLinux.

<p>
  <img alt="Platform" src="https://img.shields.io/badge/platform-Linux-2d6cdf">
  <img alt="UI" src="https://img.shields.io/badge/UI-GTK4%20%2B%20libadwaita-4a86cf">
  <img alt="App" src="https://img.shields.io/badge/app-Python-3776AB">
  <img alt="Service" src="https://img.shields.io/badge/service-Rust-000000">
  <img alt="License" src="https://img.shields.io/badge/license-GPL--3.0-2ea043">
</p>

</div>

## Overview

BigLinux Parental Controls is a desktop application that helps parents and guardians create safer Linux accounts for children and teenagers without moving data to the cloud.

The project combines a GTK4 + libadwaita control panel, privileged system helpers, a Rust D-Bus service for ECA Digital age-range signaling, and system integrations such as ACLs, AccountsService, malcontent, PAM time rules, nftables DNS redirection, and polkit authentication.

All enforcement happens locally. No remote account or cloud sync is required.

## ECA Digital Compliance — Who Is Responsible for What

> **⚠ Developer's interpretation, not legal advice.**
> This section reflects a technical position taken by the developer of this free software project.
> It represents a good-faith reading of Lei 15.211/2025 (ECA Digital) and explains why the measures
> implemented in BigLinux Parental Controls are believed to be sufficient for a community Linux distribution
> to comply with the law. The full reasoning is described below and in the author's note at the end of this file.

The following diagram describes how BigLinux Parental Controls maps to the responsibility chain required by Brazil's ECA Digital (Lei 15.211/2025):

```
WHO DOWNLOADS THE ISO AND INSTALLS THE SYSTEM
│
│  → This person is technically proficient.
│  → They choose to install BigLinux on a machine that will be used by a child.
│  → Just as they could have installed any of hundreds of other distros, a BSD variant,
│    a Windows version, or any other operating system,
│  → The live environment is for testing and installation — it is not a child's desktop.
│
▼
┌──────────────────────────────────────────────────────────────┐
│  THE ADULT WHO CONFIGURES THE COMPUTER                       │
│                                                              │
│  • Buys or assembles the computer for the child             │
│  • Sets BIOS password and disables USB boot                  │
│  • Performs first boot and system configuration              │
│  • Installs drivers and performs initial setup               │
│                                                              │
│  The adult is the responsible party — not the OS vendor.     │
└──────────────────────────────────────────────────────────────┘
         │
         │  BigLinux Welcome screen prompts:
         │  "Would you like to create a supervised account?"
         ▼
┌──────────────────────────────────────────────────────────────┐
│  BIGLINUX PARENTAL CONTROLS — What the adult does here       │
│                                                              │
│  ① Authenticates as administrator (pkexec / polkit)         │
│  ② Creates a supervised account for the child               │
│  ③ Declares the child's age group (ECA Digital Range):      │
│                                                              │
│     0–12 │ 13–15 │ 16–17                                   │
│                                                              │
│     ← This is NOT self-declaration by the child.            │
│       The adult responsible for the computer                 │
│       declares the age of the minor who will use it.         │
│       This satisfies Art. 12 (age verification) without      │
│       requiring biometrics, CPF validation, or remote APIs. │
│                                                              │
│  ④ Optionally enables:                                      │
│     • App restrictions (ACL) — block package managers, SSH  │
│     • Web filter (nftables DNS) — block adult/gambling sites │
│     • Screen time limits (PAM) — daily quota + allowed hours │
│     • Activity monitoring — local only, never leaves device  │
└──────────────────────────────────────────────────────────────┘
         │
         ▼
┌──────────────────────────────────────────────────────────────┐
│  WHAT THE CHILD OR TEENAGER SEES                             │
│                                                              │
│  • Their own limited account — normal desktop experience     │
│  • Cannot install software or access restricted apps         │
│  • Web filter active — DNS blocks adult/dangerous content    │
│  • Session time enforced — PAM rules log out when exceeded   │
│  • System tray indicator shows monitoring is active (ECA     │
│    Art. 17 — information obligation to the minor)            │
└──────────────────────────────────────────────────────────────┘
         │
         ▼
┌──────────────────────────────────────────────────────────────┐
│  DATA AND PRIVACY (LGPD Art. 14, 18 / GDPR Art. 8, 17, 20) │
│                                                              │
│  • All data stays on the device — no cloud, no telemetry    │
│  • Parent can view activity, export data, or delete it all  │
│  • Activity records deleted after 30 days, and at once when │
│    supervision is removed                                   │
│  • D-Bus age signal available for other apps on this device  │
│    (br.com.biglinux.AgeSignal1.GetAgeGroup) — local only    │
└──────────────────────────────────────────────────────────────┘
```

> **Legal note:** Compliance with ECA Digital requires a responsible adult to perform the initial configuration.
> The software provides the tools; the legal obligation belongs to the person who sets up the computer for a child.
> This is the same model used by dedicated hardware devices (parental routers, smart TVs, set-top boxes) —
> the manufacturer supplies the controls; the adult is responsible for activating them.
>
> **This interpretation was written by a systems developer who maintains a free software project and believes
> that the measures implemented here should be sufficient for a community Linux distribution to comply with
> the law.** The reasoning is laid out in the diagram above and in the author's note at the end of this file.
> This is not legal advice — it is a technical position taken in good faith by a developer who does not want
> BigLinux to become illegal simply because it runs on a computer that a child might someday touch.

## What It Does

| Area | What users get |
| --- | --- |
| Supervised accounts | Create a child account or add supervision to an existing account |
| Age profile | Classify supervised users by ECA Digital age range (0–12, 13–15, 16–17) |
| App restrictions | Allow or block access to selected applications via filesystem ACLs |
| Screen time | Define daily usage limits and allowed time ranges |
| Web filter | Apply family-safe DNS providers at a chosen filtering level (`dns-providers.json`), or custom DNS servers, per user via nftables, and refuse the usual bypasses (DNS over TLS or QUIC, DNS over HTTPS to public resolvers by their address, DNS over IPv6) |
| Activity history | View weekly screen time charts, hourly usage patterns, and login sessions |
| Privacy controls | Delete or export collected activity data (LGPD Art. 18 / GDPR Art. 20) |

## Key Principles

- Local-first: all configuration stays on the machine.
- Native desktop UX: GTK4 + libadwaita, keyboard-friendly, accessible widgets.
- Single `pkexec` per privileged operation: no repeated password prompts.
- Practical enforcement using standard Linux mechanisms (ACL, PAM, nftables).
- ECA Digital age ranges as the classification baseline.

## Architecture

The project has four main parts:

1. **`src/big_parental_controls/`** — Main GTK4 application (Python).
2. **`big-parental-controls/usr/lib/big-parental-controls/group-helper`** — Privileged bash helper run through `pkexec`. All operations that touch protected paths go through this script.
3. **`big-age-signal/`** — Rust D-Bus service (`br.com.biglinux.ParentalDaemon`) that exposes age-range information on the system bus. An app on the same device asks `GetAgeGroup(uid)` with its own UID to get the user's ECA Digital range.
4. **`big-parental-controls/usr/bin/big-supervised-indicator`** — Tray icon of a supervised session; it opens the window that shows the child the rules in force, what the guardian sees and where to find help.

### D-Bus Interface

The Rust daemon exposes two interfaces on `br.com.biglinux.ParentalDaemon`:

- `br.com.biglinux.AgeSignal1.GetAgeGroup(uid: u32) → String` — The ECA Digital range (`"0-12"`, `"13-15"`, `"16-17"`, `"18+"`) of `uid`, answered only when `uid` is the caller's own, or to root, `wheel` and a process that holds the app's polkit authorization (`br.com.biglinux.parental-controls.manage-groups`, the helper's action, kept for a few minutes after the window authenticates; or a kept answer for `br.com.biglinux.parental-controls.manage-settings`); others get `AccessDenied`, an unknown UID `InvalidArgs`. A supervised account is always given a minor's range: `"0-12"` when none is stored.
- `br.com.biglinux.ParentalMonitor1` — Screen time and session tracking; `GetSupervisionStatus()` returns, as JSON, the rules of the caller's own account. `EnableUser(username, uid, notice)` turns activity tracking on for a supervised account after polkit asks for the administrator password at that moment (`br.com.biglinux.parental-controls.enable-monitoring`), and records the date, the calling account and the version of the consent notice; `DisableUser(username)` and the activity reads take root, `wheel` or the app's polkit authorization, asked again once polkit's answer expired. A supervised account is refused before polkit is asked, and the shipped polkit rule never prompts for these actions in a supervised session.

### Privileged Operations (group-helper)

All system-level changes go through a single `pkexec group-helper <command>` call:

| Command | Effect |
| --- | --- |
| `create-user USERNAME` | Create supervised account with safe ACL defaults |
| `delete-user USERNAME` | Delete account, home directory, and all data |
| `remove-full USERNAME` | End supervision: lift blocks, limits, web filter and age group, delete the recorded activity, then leave the supervised group |
| `set-age-profile USERNAME RANGE` | Persist ECA Digital age range to `/var/lib/big-parental-controls/user-profiles.json` |
| `app-store-filter UID child\|preteen\|teen\|clear\|show` | Set, clear or read the app-store filter malcontent keeps for UID, as root |
| `session-schedule UID START END` | Set the daily hours malcontent reports for UID (seconds since midnight) |
| `age-defaults-save RANGE JSON` | Save a parent's recommended settings for an age group to `/etc/big-parental-controls/age-defaults.json` |
| `dns-set UID JSON` | Write DNS config and apply nftables redirect rules |
| `dns-remove UID` | Remove DNS config and nftables rules |
| `dns-restore` | Restore the web filter rules of supervised accounts from saved configs (at boot and after `nftables.service` loads its ruleset) |
| `acl-batch USERNAME BLOCK CSV UNBLOCK CSV` | Apply/remove ACL entries in a single call |
| `time-limit-save JSON` | Write screen time quota config |
| `time-schedule-set/remove USERNAME` | Apply/remove PAM time rules |

### Systemd Services

| Service | Purpose |
| --- | --- |
| `big-parental-daemon.service` | Rust D-Bus daemon: time limits, activity tracking, age signal. Started by D-Bus when a program calls it; stops when no account is supervised or tracked, no daily limit is set, no recorded activity waits to expire, and a minute passed without calls |
| `big-parental-daemon-boot.service` | Starts the daemon at boot while the `supervised` group has members, a daily limit is set, or recorded activity waits to expire |
| `big-parental-dns-restore.service` | Restore nftables DNS rules at boot, and again after `nftables.service` loads a ruleset (drop-in) |

## User Detail Page Layout

When a parent opens a supervised user, the page shows (in order):

1. **Account summary** — username and account info
2. **Profile** — ECA Digital age group, delete/export data buttons
3. **Web Filter** — link to DNS provider selection
4. **Screen Time** — link to time limits editor
5. **Activity** — weekly chart, hourly chart, login sessions
6. **Account Actions** — remove supervision / delete user

## Default App Blocks

When a supervised account is created, the following binaries are blocked via ACL:

`pacman`, `pamac-manager`, `pamac-installer`, `pamac`, `pamac-session`, `yay`, `paru`, `flatpak`, `snap`, `ssh`, `rustdesk`

The parent can adjust this list from the app's filter page.

## Privacy and Security

- No remote account required; no telemetry.
- Age-range data is stored locally in `/var/lib/big-parental-controls/user-profiles.json`, readable and written only by root.
- Any local user may call `GetAgeGroup`, and the daemon answers each account only about itself (root, `wheel` and the authenticated Parental Controls window about any).

## Dependencies

Runtime:

- Python 3.14+, PyGObject, GTK4, libadwaita
- malcontent, AccountsService, polkit
- nftables, ACL tools (`setfacl`/`getfacl`)
- gettext

Build:

- Rust, Cargo

See `pkgbuild/PKGBUILD` for the full list.

### systemd is required

The project targets systemd distributions (BigLinux, Manjaro, Arch). Without systemd and logind, most enforcement does not work:

| Feature | Needs |
| --- | --- |
| Screen time (daily limit, warnings, ending the session) | `big-parental-daemon.service`, logind |
| Allowed hours | PAM `pam_time` (works without systemd); ending an open session needs logind |
| Age signal over D-Bus | `big-parental-daemon.service`, started by D-Bus activation |
| Activity (program use, sign-in times) | `big-parental-daemon.service`; sign-in times from `wtmp` |
| Web filter | nftables; restored at boot by `big-parental-dns-restore.service` |
| App blocking (ACL) | no systemd dependency |
| Creating or supervising users | systemd: the helper adds a mount drop-in that keeps `/tmp` noexec, then reloads systemd |
| Blocking downloaded programs | `big-parental-downloads-restore.service` mounts each child's home without execution at boot; a `user-runtime-dir@.service` drop-in does the same for the child's session folder; `/dev/shm` runs no program while a child is blocked. Scripts still run through their interpreter, and the folders where browsers keep Widevine and OpenH264 run programs, so streaming with DRM and video calls keep working. It needs Linux 6.8 or later, which lists the mounts it makes |

Non-systemd init systems (OpenRC, runit, s6…) are not supported or tested.

## Build and Install

### Package Build (recommended)

```bash
cd pkgbuild
makepkg -si
```

Several features depend on installed paths, polkit policies, systemd services, and helper scripts — running from source alone is not enough for full functionality.

### Rust Service

```bash
cd big-age-signal
cargo build --release
```

## Testing

```bash
pytest tests
```

The polkit rule tests run the shipped rule with Node.js, so `node` must be installed.

`systemd-exposure.json` pins the `systemd-analyze security --offline=yes`
exposure of each system service; a change may not raise it.

The test suite covers:

- i18n configuration and locale sync
- package structure
- DNS service behavior
- age signal D-Bus behavior
- polkit policy presence
- resilience for corrupted configs and subprocess failures

## Localization

The project uses gettext. Editable sources are in `locale/`, compiled catalogs in `big-parental-controls/usr/share/locale/`.

```bash
./update_translations.sh
```

This script extracts strings, updates `.po` files, mirrors catalogs, and rebuilds `.mo` files.

## Compliance Direction

This project references:

- **ECA Digital** (Brazil) — age ranges used for content classification
- **LGPD Art. 18** — data deletion right surfaced in the UI
- **GDPR Art. 20** — data portability surfaced in the UI
- UK Children's Code, EU Digital Services Act

This repository is a technical implementation project, not legal advice.

## Contributing

Contributions are welcome in these areas:

- GTK4/libadwaita UX improvements
- accessibility and Orca review
- new translations
- safer system integration patterns
- tests for real-world Linux edge cases
- distro packaging and deployment polish

Prefer minimal patches, explicit error handling, and native Linux solutions.

## License

GPL-3.0-or-later.

## Maintainer

Bruno Goncalves and the BigLinux team.

---

*This is the hardest program I have ever built — not for technical reasons, but because I realized that the country where I live, and many others, are heading in a direction where I could not have become who I am. I published my first website at 12 and released the BigLinux distribution at 17.*

*Once again, in exchange for an alleged attempt at protection, freedom is being surrendered — and this time it is the freedom to be a true nerd: someone who can study how hardware works, replace the operating system, write their own programs, and compile the kernel with whatever adjustments they see fit. I hope these laws are reformed and that lawmakers come to understand that alongside a genuine attempt to do good, they are harming one of the most peaceful and, at the same time, most important groups for technological development: the nerd. Someone who just wants to live in peace, studying day and night, building technologies that will benefit thousands or even millions of people.*

*I will not be directly affected — it has been a long time since I was a teenager. But from the age of 10, most of my waking hours were spent in front of a computer with internet access, just like thousands of other nerds who are never remembered when laws are written. After all, proportionally to the number of voters, we are an almost insignificant figure. Yet people keep demanding better software, better automation, more comfort in their lives — without having dedicated even one percent of the effort we have spent learning how technology, computers, and the internet actually work. But they are the majority, and the majority decides the laws we are all required to follow.*

*Today is a sad day for humanity. Just because you have no interest in compiling kernels, editing source code, running Docker or Podman containers, spinning up virtual machines, benchmarking DNS to shave a few milliseconds off response times, building your own VPNs, or simply taking apart how things work for the pure joy of learning — that does not mean you should support laws that deny children and teenagers the freedom to do exactly those things. I say this without hypocrisy: I did most of them before I turned 18. So I will say it again — from where I stand, today is a sad day for humanity.*

*And I am publishing this program in an attempt to keep BigLinux alive and out of legal trouble — one of the longest-running free software projects in Brazil, maintained by nerds, voluntarily, and completely free of charge to anyone who wants to use it or learn from it, driven only by our attachment to shared knowledge and our desire to understand how things work.*

— Bruno Goncalves

## Screenshots

<img width="1000" height="1156" alt="parental-controls" src="https://github.com/user-attachments/assets/ec0e892d-8238-4d2d-9088-18a7b74e0b13" />
<img width="1000" height="1156" alt="parental-controls2" src="https://github.com/user-attachments/assets/4de491c9-ed18-4909-9ea9-d08cebcddb1f" />
<img width="1000" height="1156" alt="parental-controls3" src="https://github.com/user-attachments/assets/b7991f4f-ac95-43f1-9a99-11e35062e11c" />
<img width="1000" height="842" alt="parental-controls4" src="https://github.com/user-attachments/assets/4b0c50e1-9d2e-4ddb-9cfa-98587a672530" />
<img width="1000" height="842" alt="parental-controls5" src="https://github.com/user-attachments/assets/edb28087-f209-4416-b50c-dc26b5e69a0d" />
