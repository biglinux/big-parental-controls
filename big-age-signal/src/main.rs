//! Unified D-Bus system daemon: `br.com.biglinux.ParentalDaemon`
//!
//! Combines two interfaces:
//! - `br.com.biglinux.AgeSignal1`    — age range of the calling user
//! - `br.com.biglinux.ParentalMonitor1` — process monitoring for supervised users
//!
//! Runs on the **system bus** so it can read /proc for any UID.
//! Turning monitoring on asks for the administrator password each time
//! (`ENABLE_MONITORING_ACTION`); turning it off and reading activity take an
//! administrator: root, `wheel`, or a caller polkit authenticated for the app.

// A root service on the system bus: a silent wrap or an out-of-range index is a
// privilege or availability bug, so each one is checked or justified.
#![deny(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::arithmetic_side_effects,
    clippy::indexing_slicing
)]

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;

use chrono::{DateTime, Local, Timelike};
use nix::unistd::{Group, Uid, User};
use serde::{Deserialize, Serialize};
use tokio::sync::Mutex;
use tokio::time::{interval, Duration, MissedTickBehavior};
use zbus::{fdo, interface, message::Header, Connection, Result};

mod allowed_hours;
use allowed_hours::Schedule;

const SUPERVISED_GROUP: &str = "supervised";
const VERSION: &str = "1.0";
const DATA_DIR: &str = "/var/lib/big-parental-controls";
const ACTIVITY_DIR: &str = "/var/lib/big-parental-controls/activity";
const MONITORED_FILE: &str = "/var/lib/big-parental-controls/monitored-users.json";
const TIME_LIMITS_FILE: &str = "/var/lib/big-parental-controls/time-limits.json";
const TIME_USAGE_FILE: &str = "/var/lib/big-parental-controls/time-state.json";
const TIME_CONF_FILE: &str = "/etc/security/time.conf";
const ACL_STATE_FILE: &str = "/var/lib/big-parental-controls/acl-blocks.json";
/// Supervised accounts whose downloaded programs run, one name per line.
const DOWNLOADS_ALLOWED_FILE: &str = "/var/lib/big-parental-controls/downloads-allowed";
const DNS_CONFIG_DIR: &str = "/etc/big-parental-controls/dns";
/// The polkit action of group-helper, which the app's window authenticates
/// for before it shows the settings of other accounts: one password then
/// covers the window, this daemon and the helper.
const HELPER_ACTION: &str = "br.com.biglinux.parental-controls.manage-groups";
/// The action this daemon asks for itself, whose answer pkexec does not take
/// for the helper.
const SETTINGS_ACTION: &str = "br.com.biglinux.parental-controls.manage-settings";
/// The polkit action that turns monitoring on, `auth_admin` without keep.
const ENABLE_MONITORING_ACTION: &str = "br.com.biglinux.parental-controls.enable-monitoring";
/// Longest consent notice version EnableUser stores.
const MAX_NOTICE_VERSION_BYTES: usize = 32;
/// The command line big-supervised-indicator runs, NUL-separated as in
/// /proc/PID/cmdline.
const INDICATOR_COMMAND: &[u8] = b"python3\0-I\0-m\0big_parental_controls.indicator\0";
const POLL_INTERVAL_SECS: u64 = 60;
/// How often, and how many times, the daemon looks at seat0 after ending a
/// session there: a minute in all.
const GREETER_CHECK_INTERVAL: Duration = Duration::from_secs(2);
const GREETER_CHECKS: u32 = 30;
/// Longest history a read method returns; the app asks for 30 days at most.
const MAX_HISTORY_DAYS: u32 = 30;
/// Distinct process names kept per snapshot: the monitored user chooses the
/// names, and every minute rewrites the whole day file. A user running more
/// names than this can keep later ones out of the activity report.
const MAX_PROCESS_NAMES: usize = 256;

/// Processes to ignore (system daemons, not user-facing apps).
const IGNORED_PROCESSES: &[&str] = &[
    "systemd",
    "dbus-broker",
    "dbus-daemon",
    "pipewire",
    "pipewire-pulse",
    "wireplumber",
    "kwin_wayland",
    "ksmserver",
    "plasmashell",
    "kded6",
    "xdg-desktop-portal",
    "xdg-document-portal",
    "xdg-permission-store",
    "gvfsd",
    "gvfsd-fuse",
    "at-spi-bus-launcher",
    "at-spi2-registryd",
    "ssh-agent",
    "gpg-agent",
    "polkitd",
    "Xwayland",
    "fcitx5",
    "kglobalaccel6",
    "kactivitymanagerd",
    "baloo_file",
    "kscreen_backend_launcher",
    "big-parental-daemon",
];

// ── Data types ───────────────────────────────────────────────

#[derive(Debug, Clone, Serialize, Deserialize)]
struct MonitoredUser {
    username: String,
    uid: u32,
    /// When monitoring was turned on, the account that turned it on and the
    /// version of the notice it accepted; empty in files from older versions.
    #[serde(default)]
    since: String,
    #[serde(default)]
    enabled_by: String,
    #[serde(default)]
    notice: String,
}

/// A minute-by-minute sample of an older version, read only to convert it.
#[derive(Debug, Clone, Deserialize)]
struct Snapshot {
    t: String,
    p: Vec<String>,
}

/// One day of a monitored user's activity: the minutes with any program open
/// in each hour, and the minutes each program was open in the whole day.
#[derive(Debug, Default, Serialize, Deserialize)]
struct DayUsage {
    date: String,
    #[serde(default)]
    minutes: [u32; 24],
    #[serde(default)]
    apps: BTreeMap<String, u32>,
    #[serde(default, skip_serializing)]
    snapshots: Vec<Snapshot>,
}

impl DayUsage {
    fn add_minute(&mut self, hour: usize, processes: &[String]) {
        let Some(minutes) = self.minutes.get_mut(hour) else {
            return;
        };
        *minutes = minutes.saturating_add(1);
        for process in processes {
            let app = self.apps.entry(process.clone()).or_default();
            *app = app.saturating_add(1);
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct MonitoredUsersFile {
    monitored: Vec<MonitoredUser>,
}

#[derive(Debug)]
struct MonitorState {
    monitored_users: Vec<MonitoredUser>,
}

impl MonitorState {
    fn new() -> Self {
        let monitored_users = load_monitored_users();
        Self { monitored_users }
    }
}

// ── AgeSignal interface ──────────────────────────────────────

struct AgeSignal {
    connection: Connection,
}

/// Check if a given UID belongs to the `supervised` group.
fn is_uid_supervised(uid: Uid) -> bool {
    uid_in_group(uid, SUPERVISED_GROUP) == Some(true)
}

/// Whether a given UID belongs to `group` (primary or supplementary); None
/// when the account or group database could not be read.
fn uid_in_group(uid: Uid, group: &str) -> Option<bool> {
    match User::from_uid(uid) {
        Ok(Some(user)) => user_in_group(&user, group),
        Ok(None) => Some(false),
        Err(_) => None,
    }
}

/// Whether `user` belongs to `group` (primary or supplementary); None when
/// the group database could not be read.
fn user_in_group(user: &User, group: &str) -> Option<bool> {
    // The group's own member list, not getgrouplist: that answers a failed
    // database read with the primary group alone, as if the user had no other.
    match Group::from_name(group) {
        Ok(Some(g)) => Some(user.gid == g.gid || g.mem.contains(&user.name)),
        Ok(None) => Some(false),
        Err(_) => None,
    }
}

/// Whether a monitored account is still the supervised account it was when
/// tracking was turned on; None when the account databases could not be
/// read, so a passing lookup failure keeps the registration.
fn still_supervised(user: &MonitoredUser) -> Option<bool> {
    match User::from_name(&user.username) {
        Ok(Some(account)) if account.uid.as_raw() == user.uid => {
            user_in_group(&account, SUPERVISED_GROUP)
        }
        Ok(_) => Some(false),
        Err(_) => None,
    }
}

/// Whether supervision of a tracked account has ended for certain: the
/// account exists with its uid and is outside the supervised group. A failed
/// or empty lookup is not certain, so the recorded days stay until they expire.
fn supervision_ended(user: &MonitoredUser) -> bool {
    let Ok(Some(account)) = User::from_name(&user.username) else {
        return false;
    };
    account.uid.as_raw() == user.uid
        && matches!(Group::from_name(SUPERVISED_GROUP),
            Ok(Some(group)) if group.gid != account.gid && !group.mem.contains(&account.name))
}

/// Whether the caller may read or change another account's settings: the
/// window's answer for the helper's action counts without a prompt; otherwise
/// polkit is asked for this daemon's own action, so a password typed for a
/// read never grants the helper.
async fn caller_may_manage(
    conn: &Connection,
    header: &Header<'_>,
    caller: Uid,
    ask: bool,
    user: &str,
) -> bool {
    caller_is_administrator(conn, header, caller, HELPER_ACTION, false, false, user).await
        || caller_is_administrator(conn, header, caller, SETTINGS_ACTION, ask, false, user).await
}

/// Get the UID of the D-Bus caller via GetConnectionUnixUser.
async fn get_caller_uid(conn: &Connection, header: &Header<'_>) -> Option<Uid> {
    let sender = header.sender()?.to_owned();
    let proxy = zbus::fdo::DBusProxy::new(conn).await.ok()?;
    let uid = proxy.get_connection_unix_user(sender.into()).await.ok()?;
    Some(Uid::from_raw(uid))
}

/// Whether polkit authorizes the caller for `action`. Without `ask`, only an
/// answer polkit kept counts: an administrator who is not in `wheel`
/// authenticates in the window, and polkit keeps that for a few minutes. With
/// `ask`, polkit may show its password prompt, so only a person's own action
/// passes it.
async fn caller_is_authorized(
    conn: &Connection,
    header: &Header<'_>,
    action: &str,
    ask: bool,
    user: &str,
) -> bool {
    let Some(sender) = header.sender() else {
        return false;
    };
    let subject = (
        "system-bus-name",
        HashMap::from([("name", zbus::zvariant::Value::from(sender.as_str()))]),
    );
    // The agent shows the details, so the prompt names the account acted on.
    let details: HashMap<&str, &str> = if user.is_empty() {
        HashMap::new()
    } else {
        HashMap::from([("user", user)])
    };
    let reply = conn
        .call_method(
            Some("org.freedesktop.PolicyKit1"),
            "/org/freedesktop/PolicyKit1/Authority",
            Some("org.freedesktop.PolicyKit1.Authority"),
            "CheckAuthorization",
            &(subject, action, details, u32::from(ask), ""),
        )
        .await;
    match reply.and_then(|message| {
        message
            .body()
            .deserialize::<(bool, bool, HashMap<String, String>)>()
    }) {
        Ok((authorized, _, _)) => authorized,
        Err(e) => {
            eprintln!("polkit check failed: {e}");
            false
        }
    }
}

/// How an administrator's action is decided for a caller.
#[derive(Debug, PartialEq)]
enum Gate {
    Allow,
    Deny,
    AskPolkit,
}

/// A supervised account is refused before polkit is asked, so no password
/// prompt ever opens in a child's session; root passes, and `wheel` too unless
/// the action asks every caller for the password.
fn admin_gate(caller: Uid, supervised: bool, wheel: bool, ask_everyone: bool) -> Gate {
    if supervised {
        Gate::Deny
    } else if caller.is_root() || (wheel && !ask_everyone) {
        Gate::Allow
    } else {
        Gate::AskPolkit
    }
}

/// Whether `caller` acts as an administrator for `action`; see [`admin_gate`]
/// and [`caller_is_authorized`].
async fn caller_is_administrator(
    conn: &Connection,
    header: &Header<'_>,
    caller: Uid,
    action: &str,
    ask: bool,
    ask_everyone: bool,
    user: &str,
) -> bool {
    // A supervised account is refused before polkit, so one that cannot be
    // told apart is refused too.
    let Some(supervised) = uid_in_group(caller, SUPERVISED_GROUP) else {
        return false;
    };
    match admin_gate(
        caller,
        supervised,
        uid_in_group(caller, "wheel") == Some(true),
        ask_everyone,
    ) {
        Gate::Allow => true,
        Gate::Deny => false,
        Gate::AskPolkit => caller_is_authorized(conn, header, action, ask, user).await,
    }
}

const USER_PROFILES_FILE: &str = "/var/lib/big-parental-controls/user-profiles.json";

/// The age range stored for `username`, when it is one of the known ranges.
fn stored_age_range(username: &str) -> Option<String> {
    let data = fs::read_to_string(USER_PROFILES_FILE).ok()?;
    let map: serde_json::Value = serde_json::from_str(&data).ok()?;
    let range = map.get(username)?.get("age_range")?.as_str()?;
    matches!(range, "0-12" | "13-15" | "16-17" | "18+").then(|| range.to_string())
}

/// Whether `caller` may learn the age range of `uid`: its own, or any as
/// root or as an administrator.
fn may_read_age(caller: Uid, uid: u32, caller_is_admin: bool) -> bool {
    caller.as_raw() == uid || caller.is_root() || caller_is_admin
}

/// The age range apps receive for an account. A supervised account is a
/// minor's: without a stored minor range it gets the most protective one.
fn effective_age_range(uid: Uid, username: &str) -> String {
    age_range_for(is_uid_supervised(uid), stored_age_range(username))
}

fn age_range_for(supervised: bool, stored: Option<String>) -> String {
    match stored {
        Some(range) if !supervised || range != "18+" => range,
        _ if supervised => "0-12".to_string(),
        _ => "18+".to_string(),
    }
}

/// Method calls started since the daemon began, and those still running: the
/// daemon leaves only while neither moves.
static CALLS_STARTED: AtomicU64 = AtomicU64::new(0);
static CALLS_RUNNING: AtomicUsize = AtomicUsize::new(0);

/// Held for the length of one method call.
struct CallInProgress;

impl CallInProgress {
    fn start() -> Self {
        CALLS_STARTED.fetch_add(1, Ordering::Relaxed);
        CALLS_RUNNING.fetch_add(1, Ordering::Relaxed);
        Self
    }
}

impl Drop for CallInProgress {
    fn drop(&mut self) {
        CALLS_RUNNING.fetch_sub(1, Ordering::Relaxed);
    }
}

#[interface(name = "br.com.biglinux.AgeSignal1")]
impl AgeSignal {
    /// Returns "child" or "adult" based on the calling process user.
    async fn get_age_range(&self, #[zbus(header)] header: Header<'_>) -> String {
        let _call = CallInProgress::start();
        match get_caller_uid(&self.connection, &header).await {
            Some(uid) if is_uid_supervised(uid) => "child".into(),
            _ => "adult".into(),
        }
    }

    /// Returns true if the calling user is supervised (under 18).
    async fn is_minor(&self, #[zbus(header)] header: Header<'_>) -> bool {
        let _call = CallInProgress::start();
        match get_caller_uid(&self.connection, &header).await {
            Some(uid) => is_uid_supervised(uid),
            None => false,
        }
    }

    /// The age range of `uid`: "0-12", "13-15", "16-17" or "18+". Answered
    /// only to that user, to root and to an administrator (`wheel`, or one
    /// polkit authenticated for the app), so no other program learns another
    /// account's.
    async fn get_age_group(
        &self,
        uid: u32,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<String> {
        let _call = CallInProgress::start();
        let Some(caller) = get_caller_uid(&self.connection, &header).await else {
            return Err(fdo::Error::AccessDenied("unknown caller".into()));
        };
        if !may_read_age(caller, uid, false)
            && !caller_may_manage(&self.connection, &header, caller, false, "").await
        {
            return Err(fdo::Error::AccessDenied(
                "only the caller's own age range is available".into(),
            ));
        }
        match User::from_uid(Uid::from_raw(uid)) {
            Ok(Some(user)) => Ok(effective_age_range(user.uid, &user.name)),
            _ => Err(fdo::Error::InvalidArgs("unknown uid".into())),
        }
    }

    #[zbus(property)]
    fn version(&self) -> &str {
        VERSION
    }
}

// ── ParentalMonitor interface ────────────────────────────────

struct ParentalMonitor {
    connection: Connection,
    state: Arc<Mutex<MonitorState>>,
}

impl ParentalMonitor {
    /// Activity of `username` is readable by that user and by an
    /// administrator (polkit asks for the password again once its answer for
    /// the window expired), and only for a monitored user: the name then comes
    /// from EnableUser and is a safe directory name under ACTIVITY_DIR.
    async fn check_activity_reader(&self, header: &Header<'_>, username: &str) -> fdo::Result<()> {
        let monitored = {
            let state = self.state.lock().await;
            state.monitored_users.iter().any(|u| u.username == username)
        };
        if !monitored {
            return Err(fdo::Error::InvalidArgs("user is not monitored".into()));
        }
        let Some(caller) = get_caller_uid(&self.connection, header).await else {
            return Err(fdo::Error::AccessDenied("unknown caller".into()));
        };
        let is_self = matches!(User::from_uid(caller), Ok(Some(user)) if user.name == username);
        if is_self || caller_may_manage(&self.connection, header, caller, true, username).await {
            Ok(())
        } else {
            Err(fdo::Error::AccessDenied(
                "not allowed to read this user's activity".into(),
            ))
        }
    }
}

#[interface(name = "br.com.biglinux.ParentalMonitor1")]
impl ParentalMonitor {
    /// Turn monitoring on for a supervised account. The administrator password
    /// is asked at that moment, whoever the caller is, and the record keeps the
    /// date, the calling account and `notice`, the version of the consent
    /// notice the caller accepted.
    async fn enable_user(
        &self,
        username: String,
        uid: u32,
        notice: String,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<bool> {
        let _call = CallInProgress::start();
        // The name becomes a directory under ACTIVITY_DIR: only an existing
        // supervised account whose uid matches is accepted.
        if !matches!(User::from_name(&username), Ok(Some(user)) if user.uid.as_raw() == uid)
            || !is_uid_supervised(Uid::from_raw(uid))
        {
            return Err(fdo::Error::InvalidArgs(
                "no supervised account matches the given name and uid".into(),
            ));
        }
        if notice.is_empty()
            || notice.len() > MAX_NOTICE_VERSION_BYTES
            || !notice
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-')
        {
            return Err(fdo::Error::InvalidArgs("invalid notice version".into()));
        }
        let Some(caller) = get_caller_uid(&self.connection, &header).await else {
            return Err(fdo::Error::AccessDenied("unknown caller".into()));
        };
        if !caller_is_administrator(
            &self.connection,
            &header,
            caller,
            ENABLE_MONITORING_ACTION,
            true,
            true,
            &username,
        )
        .await
        {
            return Err(fdo::Error::AccessDenied(
                "the administrator password was not given".into(),
            ));
        }
        let enabled_by = match User::from_uid(caller) {
            Ok(Some(user)) => user.name,
            _ => caller.to_string(),
        };
        let mut state = self.state.lock().await;
        if state.monitored_users.iter().any(|u| u.username == username) {
            return Ok(true); // already monitored
        }

        let user_dir = Path::new(ACTIVITY_DIR).join(&username);
        fs::create_dir_all(&user_dir)
            .map_err(|e| fdo::Error::Failed(format!("activity directory: {e}")))?;

        let mut monitored = state.monitored_users.clone();
        monitored.push(MonitoredUser {
            username,
            uid,
            since: Local::now().to_rfc3339(),
            enabled_by,
            notice,
        });
        save_monitored_users(&monitored)
            .map_err(|e| fdo::Error::Failed(format!("monitored users: {e}")))?;
        state.monitored_users = monitored;
        Ok(true)
    }

    /// Turn monitoring off, for an administrator (polkit asks for the password
    /// again once its answer for the window expired).
    async fn disable_user(
        &self,
        username: String,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<bool> {
        let _call = CallInProgress::start();
        let monitored = {
            let state = self.state.lock().await;
            state.monitored_users.iter().any(|u| u.username == username)
        };
        if !monitored {
            return Ok(false);
        }
        let Some(caller) = get_caller_uid(&self.connection, &header).await else {
            return Err(fdo::Error::AccessDenied("unknown caller".into()));
        };
        if !caller_may_manage(&self.connection, &header, caller, true, &username).await {
            return Err(fdo::Error::AccessDenied("not an administrator".into()));
        }
        let mut state = self.state.lock().await;
        let Some(record) = state
            .monitored_users
            .iter()
            .find(|u| u.username == username)
            .cloned()
        else {
            return Ok(false);
        };
        let mut monitored = state.monitored_users.clone();
        monitored.retain(|u| u.username != username);
        save_monitored_users(&monitored)
            .map_err(|e| fdo::Error::Failed(format!("monitored users: {e}")))?;
        state.monitored_users = monitored;
        // Turning tracking off keeps the days until they expire; ending
        // supervision deletes them. The monitor loop never awaits between
        // reading the list and recording, so no minute lands after this.
        if supervision_ended(&record) {
            delete_activity(&username);
        }
        Ok(true)
    }

    /// Get list of currently monitored usernames.
    async fn get_monitored_users(&self) -> Vec<String> {
        let _call = CallInProgress::start();
        let state = self.state.lock().await;
        state
            .monitored_users
            .iter()
            .map(|u| u.username.clone())
            .collect()
    }

    /// Minutes per program over the last `days` days, most used first.
    async fn get_app_usage(
        &self,
        username: &str,
        days: u32,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<String> {
        let _call = CallInProgress::start();
        self.check_activity_reader(&header, username).await?;
        let mut usage: HashMap<String, u32> = HashMap::new();
        for day in load_days(username, days.min(MAX_HISTORY_DAYS)) {
            for (app, minutes) in &day.apps {
                let total = usage.entry(app.clone()).or_default();
                *total = total.saturating_add(*minutes);
            }
        }
        Ok(app_usage_json(usage))
    }

    /// Minutes per program on `date` (YYYY-MM-DD), most used first.
    async fn get_day_app_usage(
        &self,
        username: &str,
        date: &str,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<String> {
        let _call = CallInProgress::start();
        self.check_activity_reader(&header, username).await?;
        let date = chrono::NaiveDate::parse_from_str(date, "%Y-%m-%d")
            .ok()
            .filter(|parsed| parsed.format("%Y-%m-%d").to_string() == date)
            .ok_or_else(|| fdo::Error::InvalidArgs("date must be YYYY-MM-DD".into()))?;
        let mut usage: HashMap<String, u32> = HashMap::new();
        if let Some(day) = load_day(username, date) {
            for (app, minutes) in &day.apps {
                let total = usage.entry(app.clone()).or_default();
                *total = total.saturating_add(*minutes);
            }
        }
        Ok(app_usage_json(usage))
    }

    /// Minutes of use per day. Returns a JSON object keyed by date.
    async fn get_daily_totals(
        &self,
        username: &str,
        days: u32,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<String> {
        let _call = CallInProgress::start();
        self.check_activity_reader(&header, username).await?;
        let totals: HashMap<String, u32> = load_days(username, days.min(MAX_HISTORY_DAYS))
            .into_iter()
            .map(|day| (day.date, day.minutes.iter().sum()))
            .collect();
        Ok(serde_json::to_string(&totals).unwrap_or_else(|_| "{}".into()))
    }

    /// Minutes of use per hour of the day, summed over `days` days.
    async fn get_hourly_distribution(
        &self,
        username: &str,
        days: u32,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<String> {
        let _call = CallInProgress::start();
        self.check_activity_reader(&header, username).await?;
        let mut hours = [0u32; 24];
        for day in load_days(username, days.min(MAX_HISTORY_DAYS)) {
            for (total, minutes) in hours.iter_mut().zip(day.minutes) {
                *total = total.saturating_add(minutes);
            }
        }
        Ok(serde_json::to_string(&hours).unwrap_or_else(|_| "[]".into()))
    }

    /// What applies to the calling user's own account, as JSON, for the
    /// notice in a supervised session; `{"supervised": false}` for others.
    async fn get_supervision_status(
        &self,
        #[zbus(header)] header: Header<'_>,
    ) -> fdo::Result<String> {
        let _call = CallInProgress::start();
        let Some(uid) = get_caller_uid(&self.connection, &header).await else {
            return Err(fdo::Error::AccessDenied("unknown caller".into()));
        };
        let Ok(Some(user)) = User::from_uid(uid) else {
            return Err(fdo::Error::Failed("the caller has no account".into()));
        };
        if !is_uid_supervised(uid) {
            return Ok(serde_json::json!({ "supervised": false }).to_string());
        }
        let monitored = {
            let state = self.state.lock().await;
            state
                .monitored_users
                .iter()
                .any(|u| u.username == user.name)
        };
        supervision_status(uid, &user.name, monitored)
            .map(|status| status.to_string())
            .map_err(fdo::Error::Failed)
    }

    #[zbus(property)]
    fn version(&self) -> &str {
        VERSION
    }
}

// ── Process scanner ──────────────────────────────────────────

fn scan_user_processes(uid: u32) -> Vec<String> {
    let mut apps = Vec::new();
    let Ok(entries) = fs::read_dir("/proc") else {
        return apps;
    };

    for entry in entries.flatten() {
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        if !name_str.chars().all(|c| c.is_ascii_digit()) {
            continue;
        }

        let pid_path = entry.path();
        let status_path = pid_path.join("status");
        let Ok(status) = fs::read_to_string(&status_path) else {
            continue;
        };

        let mut proc_uid = u32::MAX;
        for line in status.lines() {
            if let Some(rest) = line.strip_prefix("Uid:\t") {
                if let Some(first) = rest.split_whitespace().next() {
                    proc_uid = first.parse().unwrap_or(u32::MAX);
                }
                break;
            }
        }
        if proc_uid != uid {
            continue;
        }

        let comm_path = pid_path.join("comm");
        let Ok(comm) = fs::read_to_string(&comm_path) else {
            continue;
        };
        let comm = comm.trim();

        if IGNORED_PROCESSES.contains(&comm) {
            continue;
        }
        if !apps.contains(&comm.to_string()) {
            if apps.len() == MAX_PROCESS_NAMES {
                break;
            }
            apps.push(comm.to_string());
        }
    }
    apps
}

// ── Storage ──────────────────────────────────────────────────

/// The saved monitored list; an empty one when there is no file.
fn read_monitored_users() -> std::result::Result<Vec<MonitoredUser>, String> {
    match fs::read(MONITORED_FILE) {
        Ok(data) => serde_json::from_slice::<MonitoredUsersFile>(&data)
            .map(|file| file.monitored)
            .map_err(|e| e.to_string()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Vec::new()),
        Err(e) => Err(e.to_string()),
    }
}

/// Set while the list on disk was never read and is still in place: the
/// daemon runs with an empty list, which must not replace it.
static MONITORED_FILE_UNREAD: AtomicBool = AtomicBool::new(false);

/// Moves an unreadable monitored list aside, keeping the consent records it
/// may hold for someone to recover. Each list goes to a name of its own, and a
/// link never replaces an existing file, unlike a rename.
fn set_aside_monitored_users(reason: &str) -> std::io::Result<()> {
    let path = Path::new(MONITORED_FILE);
    let stamp = Local::now().format("%Y%m%dT%H%M%S%.9f");
    let aside = path.with_extension(format!("json.damaged-{stamp}"));
    match fs::hard_link(path, &aside) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        result => result?,
    }
    fs::remove_file(path)?;
    eprintln!(
        "{MONITORED_FILE} could not be read ({reason}); kept as {}",
        aside.display()
    );
    Ok(())
}

/// The monitored list. A file that cannot be read is moved aside rather than
/// read as empty, so the next save does not erase its consent records; the
/// accounts in it are no longer tracked until tracking is turned on again.
fn load_monitored_users() -> Vec<MonitoredUser> {
    read_monitored_users().unwrap_or_else(|reason| {
        if let Err(e) = set_aside_monitored_users(&reason) {
            eprintln!("{MONITORED_FILE} could not be read ({reason}) nor moved aside: {e}");
            MONITORED_FILE_UNREAD.store(true, Ordering::Relaxed);
        }
        Vec::new()
    })
}

/// Replaces the monitored list whole and durably, readable by root only: it
/// holds who turned tracking on and when.
fn save_monitored_users(users: &[MonitoredUser]) -> std::io::Result<()> {
    // A list the daemon could not read at start, or cannot read now, is moved
    // aside before the save, never replaced.
    if MONITORED_FILE_UNREAD.load(Ordering::Relaxed) {
        set_aside_monitored_users("not read at start")?;
        MONITORED_FILE_UNREAD.store(false, Ordering::Relaxed);
    } else if let Err(reason) = read_monitored_users() {
        set_aside_monitored_users(&reason)?;
    }
    let file = MonitoredUsersFile {
        monitored: users.to_vec(),
    };
    let json = serde_json::to_string_pretty(&file)?;
    let path = Path::new(MONITORED_FILE);
    fs::create_dir_all(DATA_DIR)?;
    let tmp = path.with_extension("tmp");
    let mut out = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(&tmp)?;
    // A file left by an older writer keeps its mode; narrow it before the data.
    out.set_permissions(fs::Permissions::from_mode(0o600))?;
    out.write_all(json.as_bytes())?;
    out.sync_all()?;
    drop(out);
    fs::rename(&tmp, path)?;
    // The new list is in place: a failed directory sync only delays its
    // durability, so it is reported, not returned as a failed save.
    if let Err(e) = fs::File::open(DATA_DIR).and_then(|dir| dir.sync_all()) {
        eprintln!("{DATA_DIR}: {e}");
    }
    Ok(())
}

fn day_path(username: &str, date: chrono::NaiveDate) -> PathBuf {
    PathBuf::from(ACTIVITY_DIR)
        .join(username)
        .join(format!("{}.json", date.format("%Y-%m-%d")))
}

/// A day of activity; a file from an older version, with one sample per
/// minute, is read into totals.
fn load_day(username: &str, date: chrono::NaiveDate) -> Option<DayUsage> {
    parse_day(&fs::read(day_path(username, date)).ok()?)
}

fn parse_day(data: &[u8]) -> Option<DayUsage> {
    let mut day: DayUsage = serde_json::from_slice(data).ok()?;
    for snapshot in std::mem::take(&mut day.snapshots) {
        if let Some(hour) = snapshot.t.split(':').next().and_then(|h| h.parse().ok()) {
            day.add_minute(hour, &snapshot.p);
        }
    }
    Some(day)
}

fn load_days(username: &str, days: u32) -> Vec<DayUsage> {
    let today = Local::now().date_naive();
    (0..days)
        .filter_map(|ago| {
            today
                .checked_sub_days(chrono::Days::new(u64::from(ago)))
                .and_then(|date| load_day(username, date))
        })
        .collect()
}

fn record_minute(username: &str, processes: &[String]) {
    let now = Local::now();
    let date = now.date_naive();
    let _ = fs::create_dir_all(PathBuf::from(ACTIVITY_DIR).join(username));
    let mut day = load_day(username, date).unwrap_or_else(|| DayUsage {
        date: date.format("%Y-%m-%d").to_string(),
        ..DayUsage::default()
    });
    day.add_minute(now.hour() as usize, processes);
    if let Ok(json) = serde_json::to_string(&day) {
        atomic_write(&day_path(username, date), json.as_bytes());
    }
}

/// Delete the folder of days recorded for `username`.
fn delete_activity(username: &str) {
    if !is_plain_name(username) {
        return;
    }
    match fs::remove_dir_all(Path::new(ACTIVITY_DIR).join(username)) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => eprintln!("activity of {username}: {e}"),
    }
}

/// Whether `name` joined to a folder names a child of it: not empty, `.`,
/// `..`, absolute or nested.
fn is_plain_name(name: &str) -> bool {
    let mut parts = Path::new(name).components();
    matches!(
        (parts.next(), parts.next()),
        (Some(Component::Normal(_)), None)
    )
}

/// Delete activity days older than MAX_HISTORY_DAYS, for every account: the
/// consent dialog promises the records are gone after 30 days.
fn purge_old_activity() {
    let keep = chrono::Days::new(u64::from(MAX_HISTORY_DAYS - 1));
    let Some(oldest) = Local::now().date_naive().checked_sub_days(keep) else {
        return;
    };
    let Ok(users) = fs::read_dir(ACTIVITY_DIR) else {
        return;
    };
    for user in users.flatten() {
        let Ok(days) = fs::read_dir(user.path()) else {
            continue;
        };
        for day in days.flatten() {
            let path = day.path();
            let date = path
                .file_stem()
                .and_then(|stem| stem.to_str())
                .and_then(|stem| chrono::NaiveDate::parse_from_str(stem, "%Y-%m-%d").ok());
            let Some(date) = date else {
                continue;
            };
            if date < oldest {
                if let Err(e) = fs::remove_file(&path) {
                    eprintln!("Cannot delete {}: {e}", path.display());
                }
                continue;
            }
            // A day of the per-minute format keeps no minute times once read.
            if let Ok(data) = fs::read(&path) {
                if data.windows(11).any(|w| w == b"\"snapshots\"") {
                    if let Some(day) = parse_day(&data) {
                        if let Ok(json) = serde_json::to_string(&day) {
                            atomic_write(&path, json.as_bytes());
                        }
                    }
                }
            }
        }
        // An account's folder goes with its last day, so an empty activity
        // folder means nothing is kept; recording creates it again.
        let _ = fs::remove_dir(user.path());
    }
}

/// Whether the daemon has nothing left to do: no account supervised, no daily
/// limit set (an account supervised through its primary group is not in the
/// member list) and no recorded activity waiting to expire. A lookup that
/// fails says no.
fn nothing_to_watch() -> bool {
    match Group::from_name(SUPERVISED_GROUP) {
        Ok(Some(group)) if group.mem.is_empty() => {}
        Ok(None) => {}
        _ => return false,
    }
    match fs::read_to_string(TIME_LIMITS_FILE) {
        Ok(data) => {
            let limits: HashMap<String, serde_json::Value> =
                serde_json::from_str(&data).unwrap_or_default();
            if limits.values().any(|cfg| {
                cfg.get("daily_minutes")
                    .and_then(serde_json::Value::as_u64)
                    .is_some_and(|minutes| minutes > 0)
            }) {
                return false;
            }
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(_) => return false,
    }
    // An account folder left empty (tracking turned on and off before a
    // sample) goes now rather than at the next daily purge.
    match fs::read_dir(ACTIVITY_DIR) {
        Ok(mut users) => {
            users.all(|user| user.is_ok_and(|user| fs::remove_dir(user.path()).is_ok()))
        }
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
    }
}

fn app_usage_json(usage: HashMap<String, u32>) -> String {
    let mut apps: Vec<serde_json::Value> = usage
        .into_iter()
        .map(|(app, minutes)| {
            serde_json::json!({
                "app": app,
                "display_name": prettify_app_name(&app),
                "minutes": minutes,
            })
        })
        .collect();
    apps.sort_by_key(|app| std::cmp::Reverse(app["minutes"].as_u64().unwrap_or(0)));
    serde_json::to_string(&apps).unwrap_or_else(|_| "[]".into())
}

/// Write atomically: temp file → rename.
fn atomic_write(path: &Path, content: &[u8]) {
    let tmp = path.with_extension("tmp");
    if fs::write(&tmp, content).is_ok() {
        let _ = fs::rename(&tmp, path);
    }
}

fn prettify_app_name(comm: &str) -> String {
    // Capitalize first letter, common substitutions
    let mut name = comm.replace(['-', '_'], " ");
    if let Some(first) = name.get_mut(..1) {
        first.make_ascii_uppercase();
    }
    name
}

// ── Supervision status ───────────────────────────────────────

/// The rules of a supervised account and today's use. `rules_id` changes
/// whenever a rule the session shows does, so the notice can tell the child;
/// a rule file that cannot be read fails the call instead of reading as no rule.
fn supervision_status(
    uid: Uid,
    username: &str,
    monitored: bool,
) -> std::result::Result<serde_json::Value, String> {
    let now = Local::now();
    let limits: HashMap<String, serde_json::Value> = parse_rules(Path::new(TIME_LIMITS_FILE))?;
    let daily_limit = limits
        .get(username)
        .and_then(|cfg| cfg.get("daily_minutes"))
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    let (state_date, usage) = load_time_state();
    let used_today = if state_date == now.format("%Y-%m-%d").to_string() {
        usage.get(username).copied().unwrap_or(0)
    } else {
        0
    };
    let time_conf = read_rules(Path::new(TIME_CONF_FILE))?;
    let allowed_today = allowed_hours::allowed_ranges(&time_conf, username, now.date_naive());
    let allowed_ends_in = allowed_hours::minutes_until_end(&time_conf, username, now);
    let mut blocks: HashMap<String, Vec<String>> = parse_rules(Path::new(ACL_STATE_FILE))?;
    let mut blocked_apps = blocks.remove(username).unwrap_or_default();
    // The helper keeps the order it wrote, which a no-op change may sort.
    blocked_apps.sort_unstable();
    let dns_config = read_rules(&Path::new(DNS_CONFIG_DIR).join(format!("{uid}.json")))?;
    let web_filter = web_filter_provider(&dns_config)?;
    let age_range = effective_age_range(uid, username);
    let downloads_allowed = read_rules(Path::new(DOWNLOADS_ALLOWED_FILE))?;
    let downloads_blocked = !downloads_allowed
        .split(|&byte| byte == b'\n')
        .any(|name| name == username.as_bytes());

    let shown = serde_json::json!({
        "age_range": age_range,
        "daily_limit": daily_limit,
        "schedule": allowed_hours::user_time_fields(&time_conf, username),
        "blocked_apps": blocked_apps,
        "web_filter": web_filter.as_deref().map(|provider| provider == "custom"),
        "downloads_blocked": downloads_blocked,
        "monitored": monitored,
    });
    Ok(serde_json::json!({
        "supervised": true,
        "age_range": age_range,
        "daily_limit": daily_limit,
        "used_today": used_today,
        "allowed_today": allowed_today,
        "allowed_ends_in": allowed_ends_in,
        "blocked_apps": blocked_apps,
        "web_filter": web_filter,
        "downloads_blocked": downloads_blocked,
        "monitored": monitored,
        "rules_id": format!("{:016x}", fnv1a(shown.to_string().as_bytes())),
    }))
}

/// FNV-1a, a hash that stays the same across builds, unlike `DefaultHasher`.
fn fnv1a(bytes: &[u8]) -> u64 {
    bytes.iter().fold(0xcbf2_9ce4_8422_2325, |hash, &byte| {
        (hash ^ u64::from(byte)).wrapping_mul(0x0100_0000_01b3)
    })
}

/// The bytes of a rule file; a missing file holds no rule.
fn read_rules(path: &Path) -> std::result::Result<Vec<u8>, String> {
    match fs::read(path) {
        Ok(data) => Ok(data),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Vec::new()),
        Err(e) => Err(format!("{}: {e}", path.display())),
    }
}

/// A JSON rule file; a missing or empty one holds no rule.
fn parse_rules<T: serde::de::DeserializeOwned + Default>(
    path: &Path,
) -> std::result::Result<T, String> {
    let data = read_rules(path)?;
    if data.is_empty() {
        return Ok(T::default());
    }
    serde_json::from_slice(&data).map_err(|e| format!("{}: {e}", path.display()))
}

/// The DNS provider named in a web filter configuration; an empty one means
/// the filter is off.
fn web_filter_provider(config: &[u8]) -> std::result::Result<Option<String>, String> {
    if config.is_empty() {
        return Ok(None);
    }
    let config: serde_json::Value =
        serde_json::from_slice(config).map_err(|e| format!("web filter: {e}"))?;
    Ok(config
        .get("provider")
        .and_then(|v| v.as_str())
        .map(str::to_string))
}

/// Whether `uid` runs the tray notice of a supervised session: a process of
/// that user whose whole command line is the launcher's.
fn indicator_running(uid: Uid) -> bool {
    let Ok(entries) = fs::read_dir("/proc") else {
        return false;
    };
    entries.flatten().any(|entry| {
        let path = entry.path();
        let owned = fs::metadata(&path)
            .is_ok_and(|meta| std::os::unix::fs::MetadataExt::uid(&meta) == uid.as_raw());
        owned && fs::read(path.join("cmdline")).is_ok_and(|cmdline| cmdline == INDICATOR_COMMAND)
    })
}

/// Start the tray notice in the user's session when it is not running: a
/// session that became supervised after login has none, and the child can
/// stop it or turn off its autostart entry.
fn ensure_indicator(username: &str, uid: Uid) {
    if indicator_running(uid) {
        return;
    }
    let machine = format!("{username}@.host");
    let result = Command::new("systemd-run")
        .args(["--machine", &machine, "--user", "--quiet", "--collect"])
        .arg("big-supervised-indicator")
        .status();
    match result {
        Ok(status) if status.success() => {}
        Ok(status) => eprintln!("Failed to start the notice for {username}: {status}"),
        Err(e) => eprintln!("Failed to start the notice for {username}: {e}"),
    }
}

// ── Time enforcement ─────────────────────────────────────────

fn get_supervised_users() -> Vec<String> {
    match Group::from_name(SUPERVISED_GROUP) {
        Ok(Some(g)) => g.mem,
        _ => Vec::new(),
    }
}

fn get_active_graphical_session(username: &str) -> Option<String> {
    let state_out = Command::new("loginctl")
        .args(["show-user", username, "--property=State", "--value"])
        .output()
        .ok()?;
    if state_out.stdout.trim_ascii() != b"active" {
        return None;
    }
    let sessions_out = Command::new("loginctl")
        .args(["show-user", username, "--property=Sessions", "--value"])
        .output()
        .ok()?;
    let sessions = String::from_utf8_lossy(&sessions_out.stdout);
    for sid in sessions.split_whitespace() {
        let typ_out = Command::new("loginctl")
            .args(["show-session", sid, "--property=Type", "--value"])
            .output()
            .ok()?;
        let typ = typ_out.stdout.trim_ascii();
        if typ == b"x11" || typ == b"wayland" || typ == b"mir" {
            return Some(sid.to_string());
        }
    }
    None
}

/// Ends the session; true when it ended on seat0, whose login screen may then
/// have to be asked for (see [`show_greeter_when_seat_idle`]).
fn terminate_session(username: &str, session_id: &str, reason: &str) -> bool {
    eprintln!("Terminating {username} session {session_id}: {reason}");
    // An unknown seat is watched like seat0: the watch does nothing while
    // another session is active there.
    let on_seat0 = Command::new("loginctl")
        .args(["show-session", session_id, "--property=Seat", "--value"])
        .output()
        .ok()
        .filter(|out| out.status.success())
        .is_none_or(|out| out.stdout.trim_ascii() == b"seat0");
    // SIGTERM to the leader closes the session the way the display manager's
    // logout does; logind signals it through its pidfd. logind refuses that
    // for a leader that is a unit's main process, and such a session ends whole.
    // Ending an SDDM session whole leaves its seat on a black screen.
    let signaled = Command::new("loginctl")
        .args([
            "kill-session",
            "--kill-whom=leader",
            "--signal=SIGTERM",
            session_id,
        ])
        .status();
    match signaled {
        Ok(status) if status.success() => return on_seat0,
        Ok(status) => {
            eprintln!("logind did not signal the leader of session {session_id}: {status}")
        }
        Err(e) => eprintln!("Failed to signal the leader of session {session_id}: {e}"),
    }
    match Command::new("loginctl")
        .args(["terminate-session", session_id])
        .status()
    {
        Ok(status) if status.success() => on_seat0,
        Ok(status) => {
            eprintln!("Failed to terminate session {session_id}: {status}");
            false
        }
        Err(e) => {
            eprintln!("Failed to terminate session {session_id}: {e}");
            false
        }
    }
}

/// The session active on seat0, None when none is; Err when logind did not answer.
fn seat0_active_session() -> std::result::Result<Option<String>, ()> {
    let out = Command::new("loginctl")
        .args(["show-seat", "seat0", "--property=ActiveSession", "--value"])
        .output()
        .ok()
        .filter(|out| out.status.success())
        .ok_or(())?;
    let session = String::from_utf8_lossy(out.stdout.trim_ascii()).into_owned();
    Ok((!session.is_empty()).then_some(session))
}

/// Whether seat0 holds a user session other than `ended`.
fn seat0_has_other_user_session(ended: &str) -> bool {
    let Ok(out) = Command::new("loginctl")
        .args(["show-seat", "seat0", "--property=Sessions", "--value"])
        .output()
    else {
        return false;
    };
    String::from_utf8_lossy(&out.stdout)
        .split_whitespace()
        .filter(|session| *session != ended)
        .any(|session| {
            Command::new("loginctl")
                .args(["show-session", session, "--property=Class", "--value"])
                .output()
                .is_ok_and(|out| out.stdout.trim_ascii() == b"user")
        })
}

/// While another account stays signed in, SDDM shows no login screen after a
/// session it ran ended: seat0 keeps the ended session's last frame. Once the
/// ended session left seat0 and no other became active for two checks in a
/// row, the display manager is asked for one; with nobody else signed in on
/// seat0, SDDM starts its own.
async fn show_greeter_when_seat_idle(ended: String) {
    let mut was_idle = false;
    for _ in 0..GREETER_CHECKS {
        tokio::time::sleep(GREETER_CHECK_INTERVAL).await;
        match seat0_active_session() {
            Ok(Some(active)) if active == ended => was_idle = false,
            Ok(Some(_)) => return,
            // Only answers count as an idle seat.
            Err(()) => was_idle = false,
            Ok(None) if was_idle => {
                if seat0_has_other_user_session(&ended) {
                    request_greeter();
                }
                return;
            }
            Ok(None) => was_idle = true,
        }
    }
}

fn request_greeter() {
    let status = Command::new("busctl")
        .args([
            "call",
            "--system",
            "--timeout=5",
            "org.freedesktop.DisplayManager",
            "/org/freedesktop/DisplayManager/Seat0",
            "org.freedesktop.DisplayManager.Seat",
            "SwitchToGreeter",
        ])
        .status();
    match status {
        Ok(status) if status.success() => {}
        Ok(status) => eprintln!("The display manager did not show the login screen: {status}"),
        Err(e) => eprintln!("Failed to ask for the login screen: {e}"),
    }
}

fn load_time_limits() -> HashMap<String, serde_json::Value> {
    let Ok(data) = fs::read_to_string(TIME_LIMITS_FILE) else {
        return HashMap::new();
    };
    serde_json::from_str(&data).unwrap_or_default()
}

fn load_time_state() -> (String, HashMap<String, u32>) {
    let Ok(data) = fs::read_to_string(TIME_USAGE_FILE) else {
        return (String::new(), HashMap::new());
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&data) else {
        return (String::new(), HashMap::new());
    };
    let date = val
        .get("_date")
        .and_then(serde_json::Value::as_str)
        .unwrap_or("")
        .to_string();
    let mut usage = HashMap::new();
    if let Some(obj) = val.as_object() {
        for (k, v) in obj {
            if k != "_date" {
                if let Some(n) = v.as_u64() {
                    // A count past u32 reads as spent, never as a fresh day.
                    usage.insert(k.clone(), u32::try_from(n).unwrap_or(u32::MAX));
                }
            }
        }
    }
    (date, usage)
}

fn save_time_state(today: &str, usage: &HashMap<String, u32>) {
    let mut obj = serde_json::Map::new();
    obj.insert(
        "_date".to_string(),
        serde_json::Value::String(today.to_string()),
    );
    for (k, v) in usage {
        obj.insert(k.clone(), serde_json::Value::Number((*v).into()));
    }
    let Ok(json) = serde_json::to_string_pretty(&serde_json::Value::Object(obj)) else {
        return;
    };
    atomic_write(Path::new(TIME_USAGE_FILE), json.as_bytes());
}

/// The minutes used after one more minute of a session under a limit of
/// `limit` minutes, and whether the limit is reached: the minute that makes
/// `limit` ends the session. A session that outlives it still counts, so the
/// parent sees the real use.
fn count_minute(prev: u32, limit: u32) -> (u32, bool) {
    let total = prev.saturating_add(1);
    (total, total >= limit)
}

/// `now` is the time the tick fired: ticks are a minute apart, so each
/// whole-minute schedule warning is reached in exactly one tick, however long
/// the work before and during it takes.
/// Returns a session it ended on seat0.
fn enforce_time_limits(
    now: DateTime<Local>,
    active_sessions: &mut HashSet<String>,
) -> Option<String> {
    let mut ended_on_seat0 = None;
    let today = now.format("%Y-%m-%d").to_string();
    let limits = load_time_limits();
    let (state_date, mut usage) = load_time_state();
    if state_date != today {
        usage = HashMap::new();
    }
    let mut changed = false;

    // Daily minute limit
    for (username, cfg) in &limits {
        let daily_minutes = cfg
            .get("daily_minutes")
            .and_then(|v| v.as_u64())
            .map_or(0, |minutes| u32::try_from(minutes).unwrap_or(u32::MAX));
        if daily_minutes == 0 {
            continue;
        }
        let Some(session_id) = get_active_graphical_session(username) else {
            continue;
        };
        let prev = usage.get(username).copied().unwrap_or(0);
        let (total, reached) = count_minute(prev, daily_minutes);
        usage.insert(username.clone(), total);
        changed = true;

        // The session's notice warns the child first.
        if reached
            && terminate_session(
                username,
                &session_id,
                &format!("daily limit {total}/{daily_minutes} min"),
            )
        {
            ended_on_seat0 = Some(session_id);
        }
    }

    // Schedule enforcement; the session's notice warns the child before the end.
    let mut seen_sessions = HashSet::new();
    for username in get_supervised_users() {
        let session = get_active_graphical_session(&username);
        if let Some(session_id) = &session {
            // A session seen one tick ago has its display in the user
            // manager, and its autostart entry had a minute to start the notice.
            if active_sessions.contains(session_id) {
                if let Ok(Some(user)) = User::from_name(&username) {
                    ensure_indicator(&username, user.uid);
                }
            }
            seen_sessions.insert(session_id.clone());
        }
        // Read as bytes, as pam_time reads it: one invalid byte in a comment
        // must not drop every rule. Read for each user, after the session
        // lookup, so hours widened meanwhile already count.
        let time_conf = fs::read(TIME_CONF_FILE).unwrap_or_default();
        match allowed_hours::schedule_at(&time_conf, &username, now) {
            Schedule::Outside => {
                if let Some(session_id) = &session {
                    if terminate_session(&username, session_id, "outside allowed schedule") {
                        ended_on_seat0 = Some(session_id.clone());
                    }
                }
            }
            Schedule::Unrestricted | Schedule::Inside { .. } => {}
        }
    }

    *active_sessions = seen_sessions;

    if changed {
        save_time_state(&today, &usage);
    }
    ended_on_seat0
}

// ── Monitor loop ─────────────────────────────────────────────

async fn monitor_loop(state: Arc<Mutex<MonitorState>>) {
    let mut tick = interval(Duration::from_secs(POLL_INTERVAL_SECS));
    // A tick late behind slow work is not made up in a burst, which would
    // count extra minutes of use and repeat the schedule warnings.
    tick.set_missed_tick_behavior(MissedTickBehavior::Skip);
    let mut active_sessions = HashSet::new();
    let mut purged_on = None;
    let mut idle_since: Option<(u64, std::time::Instant)> = None;

    loop {
        tick.tick().await;
        let now = Local::now();
        let today = now.date_naive();
        if purged_on != Some(today) {
            purge_old_activity();
            purged_on = Some(today);
        }

        let monitored = {
            let mut state = state.lock().await;
            // An account deleted or no longer supervised is no longer tracked,
            // also when a new account takes its uid; the days recorded for an
            // account whose supervision ended go with it.
            let before = state.monitored_users.len();
            state.monitored_users.retain(|user| {
                if supervision_ended(user) {
                    delete_activity(&user.username);
                }
                still_supervised(user) != Some(false)
            });
            // A failed save is repeated by this pruning at the next start.
            if state.monitored_users.len() != before {
                if let Err(e) = save_monitored_users(&state.monitored_users) {
                    eprintln!("monitored users: {e}");
                }
            }
            state.monitored_users.clone()
        };

        for user in &monitored {
            let processes = scan_user_processes(user.uid);
            if !processes.is_empty() {
                record_minute(&user.username, &processes);
            }
        }

        // The wait for the seat runs beside the loop, which keeps its minute.
        if let Some(ended) = enforce_time_limits(now, &mut active_sessions) {
            tokio::spawn(show_greeter_when_seat_idle(ended));
        }

        // With nothing to do, the daemon leaves after a minute without calls,
        // and the next call starts it again through D-Bus activation.
        let calls = CALLS_STARTED.load(Ordering::Relaxed);
        let idle = monitored.is_empty()
            && nothing_to_watch()
            && CALLS_RUNNING.load(Ordering::Relaxed) == 0;
        idle_since = match idle_since {
            Some((since_calls, since)) if idle && since_calls == calls => {
                if since.elapsed() >= Duration::from_secs(POLL_INTERVAL_SECS) {
                    return;
                }
                Some((since_calls, since))
            }
            _ => idle.then(|| (calls, std::time::Instant::now())),
        };
    }
}

// ── Main ─────────────────────────────────────────────────────

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    // Ensure data directories exist
    let _ = fs::create_dir_all(DATA_DIR);
    let _ = fs::create_dir_all(ACTIVITY_DIR);

    let connection = Connection::system().await?;

    let state = Arc::new(Mutex::new(MonitorState::new()));

    // Register AgeSignal interface
    let age_signal = AgeSignal {
        connection: connection.clone(),
    };
    connection
        .object_server()
        .at("/br/com/biglinux/ParentalDaemon", age_signal)
        .await?;

    // Register ParentalMonitor interface
    let monitor = ParentalMonitor {
        connection: connection.clone(),
        state: state.clone(),
    };
    connection
        .object_server()
        .at("/br/com/biglinux/ParentalDaemon", monitor)
        .await?;

    // Request bus name
    connection
        .request_name("br.com.biglinux.ParentalDaemon")
        .await?;

    // D-Bus calls are served in the background until the loop finds nothing
    // left to watch.
    monitor_loop(state).await;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Guards: regression: a 15-minute limit ended the session at 16.
    #[test]
    fn limit_ends_at_its_last_minute() {
        // (minutes used before the tick, limit, used after it, session ends)
        let cases = [
            (0, 15, 1, false),
            (13, 15, 14, false),
            (14, 15, 15, true),
            (15, 15, 16, true),
            (40, 15, 41, true),
            (0, 1, 1, true),
        ];
        for (prev, limit, total, reached) in cases {
            assert_eq!(
                count_minute(prev, limit),
                (total, reached),
                "{prev} of {limit}"
            );
        }
    }

    /// Guards: regression: a recursive delete reaches only one account's
    /// folder, never the activity folder or a path outside it.
    #[test]
    fn activity_folder_names() {
        for (name, plain) in [
            ("kid", true),
            ("kid-2", true),
            ("", false),
            (".", false),
            ("..", false),
            ("/", false),
            ("/var", false),
            ("kid/..", false),
            ("a/b", false),
        ] {
            assert_eq!(is_plain_name(name), plain, "{name:?}");
        }
    }

    /// Guards: regression: apps never get an adult range for a supervised
    /// account, stored or not.
    #[test]
    fn supervised_ranges_are_minor() {
        let range = |r: &str| Some(r.to_string());
        let cases = [
            (true, None, "0-12"),
            (true, range("18+"), "0-12"),
            (true, range("13-15"), "13-15"),
            (false, None, "18+"),
            (false, range("16-17"), "16-17"),
        ];
        for (supervised, stored, expected) in cases {
            assert_eq!(
                age_range_for(supervised, stored.clone()),
                expected,
                "{supervised} {stored:?}"
            );
        }
    }

    /// Guards: persisted format: a day saved by the minute-by-minute format
    /// reads as the same totals, and a day in the current format reads back.
    #[test]
    fn activity_day_formats() {
        let old = br#"{"date":"2026-12-01","snapshots":[
            {"t":"09:00","p":["firefox","kate"]},{"t":"09:01","p":["firefox"]},{"t":"13:30","p":[]}]}"#;
        let day = parse_day(old).expect("old format");
        assert_eq!(day.minutes[9], 2);
        assert_eq!(day.minutes[13], 1);
        assert_eq!(day.apps.get("firefox"), Some(&2));
        assert_eq!(day.apps.get("kate"), Some(&1));

        let saved = serde_json::to_vec(&day).expect("serialize");
        let again = parse_day(&saved).expect("new format");
        assert_eq!(again.minutes, day.minutes);
        assert_eq!(again.apps, day.apps);
        assert!(!String::from_utf8_lossy(&saved).contains("snapshots"));
    }

    /// Guards: security refusal: a supervised account is refused before polkit
    /// can prompt in its session, even when it is also in wheel.
    #[test]
    fn administrator_gate() {
        let parent = Uid::from_raw(1003);
        let cases = [
            (Uid::from_raw(1002), true, false, false, Gate::Deny),
            (Uid::from_raw(1002), true, true, false, Gate::Deny),
            (Uid::from_raw(1002), true, false, true, Gate::Deny),
            (parent, false, false, false, Gate::AskPolkit),
            (parent, false, false, true, Gate::AskPolkit),
            (Uid::from_raw(1000), false, true, false, Gate::Allow),
            (Uid::from_raw(1000), false, true, true, Gate::AskPolkit),
            (Uid::from_raw(0), false, false, true, Gate::Allow),
        ];
        for (caller, supervised, wheel, ask_everyone, gate) in cases {
            assert_eq!(
                admin_gate(caller, supervised, wheel, ask_everyone),
                gate,
                "caller {caller} supervised {supervised} wheel {wheel} ask {ask_everyone}"
            );
        }
    }

    /// Guards: security refusal: an account learns only its own age range.
    #[test]
    fn age_range_readers() {
        let kid = 1002;
        let cases = [
            (Uid::from_raw(kid), false, true),
            (Uid::from_raw(1001), false, false),
            (Uid::from_raw(1000), true, true),
            (Uid::from_raw(0), false, true),
        ];
        for (caller, admin, allowed) in cases {
            assert_eq!(may_read_age(caller, kid, admin), allowed, "caller {caller}");
        }
    }
}
