//! Wi-Fi observer with explicitly enabled, peer-coordinated recovery.
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::{
        fd::AsRawFd,
        unix::fs::{OpenOptionsExt, PermissionsExt},
    },
    path::Path,
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[derive(Deserialize)]
struct Config {
    management_peers: Vec<String>,
    mesh_peers: Vec<String>,
    #[serde(default)]
    recovery: bool,
}

#[derive(Default, Deserialize, Serialize)]
struct RecoveryObservation {
    path_down_since: Option<f64>,
    queue_crash: bool,
    timeout: bool,
    reset_flow: bool,
}

impl RecoveryObservation {
    fn kernel(&mut self, log: &str) {
        let log = log.to_ascii_lowercase();
        self.queue_crash |= log.contains("cmd queue crashed");
        self.timeout |= log.contains("cmd timed-out");
        self.reset_flow |= log.contains("wlan error reset flow");
    }
}

#[derive(Deserialize, Serialize)]
struct Sample {
    version: u32,
    boot: String,
    mono: f64,
    wall: f64,
    emitted: f64,
    start: f64,
    kernel_wall: f64,
    fails: u8,
    stall: u8,
    outage: bool,
    #[serde(rename = "class")]
    class_name: String,
    rx: Option<u64>,
    assoc_no_data: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    recovery: Option<RecoveryObservation>,
}

fn read(path: &Path) -> String {
    let mut bytes = Vec::new();
    File::open(path)
        .and_then(|f| f.take(32768).read_to_end(&mut bytes))
        .map(|_| String::from_utf8_lossy(&bytes).trim().to_string())
        .unwrap_or_default()
}

fn gateway(routes: &str) -> Option<String> {
    routes
        .lines()
        .skip(1)
        .filter_map(|line| {
            let fields: Vec<_> = line.split_whitespace().collect();
            if fields.len() < 8
                || fields[0] != "wlan0"
                || fields[1] != "00000000"
                || fields[7] != "00000000"
                || u32::from_str_radix(fields[3], 16).ok()? & 3 != 3
                || fields[2].len() != 8
            {
                return None;
            }
            let bytes = u32::from_str_radix(fields[2], 16).ok()?.to_le_bytes();
            if bytes == [0; 4] {
                return None;
            }
            Some((
                fields[6].parse::<i64>().ok()?,
                std::net::Ipv4Addr::from(bytes).to_string(),
            ))
        })
        .min()
        .map(|(_, ip)| ip)
}

fn finish(child: &mut Child, deadline: Instant) -> bool {
    loop {
        match child.try_wait() {
            Ok(Some(exit)) => return exit.success(),
            Ok(None) if Instant::now() < deadline => thread::sleep(
                Duration::from_millis(5).min(deadline.saturating_duration_since(Instant::now())),
            ),
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return false;
            }
        }
    }
}

trait Commands {
    fn run(&self, argv: &[&str], seconds: f64) -> Option<String>;
    fn pings(&self, targets: &[(&str, &str)]) -> Vec<bool>;
}

struct SystemCommands(Instant);

impl Commands for SystemCommands {
    fn run(&self, argv: &[&str], seconds: f64) -> Option<String> {
        let until = self
            .0
            .min(Instant::now() + Duration::from_secs_f64(seconds));
        if Instant::now() >= until {
            return None;
        }
        // A temporary anonymous file avoids pipe backpressure and reader threads.
        let output = File::from({
            let fd =
                unsafe { libc::memfd_create(c"wifi-watch-output".as_ptr(), libc::MFD_CLOEXEC) };
            if fd < 0 {
                return None;
            }
            use std::os::fd::FromRawFd;
            unsafe { std::os::fd::OwnedFd::from_raw_fd(fd) }
        });
        let mut child = Command::new(argv[0])
            .args(&argv[1..])
            .env("LC_ALL", "C")
            .stdout(output.try_clone().ok()?)
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        if !finish(&mut child, until) {
            return None;
        }
        use std::os::unix::fs::FileExt;
        let mut bytes = [0; 32768];
        let n = output.read_at(&mut bytes, 0).ok()?;
        // subprocess text mode normalizes CRLF and CR.
        Some(
            std::str::from_utf8(&bytes[..n])
                .ok()?
                .replace("\r\n", "\n")
                .replace('\r', "\n"),
        )
    }

    fn pings(&self, targets: &[(&str, &str)]) -> Vec<bool> {
        let until = self.0.min(Instant::now() + Duration::from_millis(1500));
        let mut children: Vec<_> = targets
            .iter()
            .map(|(iface, ip)| {
                (Instant::now() < until)
                    .then(|| {
                        Command::new("ping")
                            .args(["-I", iface, "-c1", "-W1", ip])
                            .stdout(Stdio::null())
                            .stderr(Stdio::null())
                            .spawn()
                            .ok()
                    })
                    .flatten()
            })
            .collect();
        children
            .iter_mut()
            .map(|child| child.as_mut().is_some_and(|p| finish(p, until)))
            .collect()
    }
}

fn tail(value: &str, count: usize) -> &str {
    value
        .char_indices()
        .rev()
        .nth(count)
        .map_or(value, |(i, c)| &value[i + c.len_utf8()..])
}
fn head(value: &str, count: usize) -> &str {
    value
        .char_indices()
        .nth(count)
        .map_or(value, |(i, _)| &value[..i])
}

fn diagnostics(
    commands: &impl Commands,
    config: &Config,
    address: Option<&str>,
    since: f64,
    recovery: Option<&mut RecoveryObservation>,
) -> (bool, &'static str, Vec<(&'static str, Value)>) {
    let mut targets = Vec::new();
    targets.extend(address.map(|ip| ("wlan0", ip)));
    targets.extend(
        config
            .management_peers
            .iter()
            .map(|ip| ("wlan0", ip.as_str())),
    );
    targets.extend(config.mesh_peers.iter().map(|ip| ("end0", ip.as_str())));
    let replies = commands.pings(&targets);
    let offset = usize::from(address.is_some());
    let retry = address.is_some() && replies[0];
    let class = if retry {
        "ok"
    } else if replies[offset..offset + 2].contains(&true) {
        "router_or_icmp"
    } else if replies[offset + 2..offset + 4].contains(&true) {
        "wlan_path_down"
    } else {
        "isolated"
    };
    let route = commands
        .run(&["ip", "route", "show", "default", "dev", "wlan0"], 0.6)
        .unwrap_or_default();
    let neighbor = address
        .and_then(|ip| commands.run(&["ip", "neigh", "show", ip], 0.6))
        .unwrap_or_default();
    let nm = commands
        .run(
            &[
                "nmcli",
                "-t",
                "-f",
                "GENERAL.STATE,GENERAL.CONNECTION",
                "device",
                "show",
                "wlan0",
            ],
            0.8,
        )
        .unwrap_or_default();
    let wifi = commands
        .run(
            &[
                "nmcli",
                "-t",
                "-f",
                "IN-USE,BSSID,SIGNAL",
                "dev",
                "wifi",
                "list",
                "ifname",
                "wlan0",
                "--rescan",
                "no",
            ],
            0.8,
        )
        .unwrap_or_default();
    let kernel = commands
        .run(
            &[
                "journalctl",
                "-k",
                "-b",
                "--since",
                &format!("@{since:.6}"),
                "--no-pager",
                "-n",
                "80",
                "-o",
                "cat",
            ],
            1.0,
        )
        .unwrap_or_default();
    if let Some(recovery) = recovery {
        recovery.kernel(&kernel);
    }
    let active = wifi
        .lines()
        .find(|line| line.starts_with("*:"))
        .unwrap_or("");
    let expression =
        Regex::new(r"^\*:((?:[0-9A-Fa-f]{2}\\:){5}[0-9A-Fa-f]{2}):([0-9]{1,3})$").unwrap();
    let caps = expression.captures(active);
    let relevant = Regex::new(r"(?i)aic|sdio|deauth|disassoc|firmware|wlan0").unwrap();
    let secret =
        Regex::new(r"(?i)(?:psk|password|passphrase|wep-key\d*|key_material)\s*[:=]").unwrap();
    let mut lines: Vec<_> = kernel
        .lines()
        .filter(|line| relevant.is_match(line) && !secret.is_match(line))
        .rev()
        .take(20)
        .map(|line| head(line, 256))
        .collect();
    lines.reverse();
    let connected = Regex::new(r"(?m)^GENERAL.STATE:100\b")
        .unwrap()
        .is_match(&nm);
    (
        retry,
        class,
        vec![
            ("connected", json!(connected)),
            (
                "bssid",
                json!(caps.as_ref().map(|m| m[1].replace("\\:", ":"))),
            ),
            ("signal", json!(caps.and_then(|m| m[2].parse::<u32>().ok()))),
            ("route", json!(head(&route, 512))),
            ("neighbor", json!(head(&neighbor, 512))),
            ("kernel", json!(lines)),
        ],
    )
}

fn load(path: &Path) -> Option<Sample> {
    let state: Sample = serde_json::from_str(&read(path)).ok()?;
    (state.version == 1
        && !state.boot.is_empty()
        && state.fails <= 3
        && state.stall <= 3
        && matches!(
            state.class_name.as_str(),
            "ok" | "router_or_icmp" | "wlan_path_down" | "isolated"
        )
        && [
            state.mono,
            state.wall,
            state.emitted,
            state.start,
            state.kernel_wall,
        ]
        .iter()
        .all(|n| (0. ..1e14).contains(n)))
    .then_some(state)
}

fn atomic(path: &Path, state: &impl Serialize, durable: bool) -> io::Result<()> {
    let tmp = path.with_extension("json.tmp");
    let result = (|| {
        let mut file = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(&tmp)?;
        file.set_permissions(fs::Permissions::from_mode(0o600))?;
        serde_json::to_writer(&mut file, state)?;
        file.write_all(b"\n")?;
        if durable {
            file.sync_all()?;
        }
        fs::rename(&tmp, path)?;
        if durable {
            File::open(path.parent().unwrap())?.sync_all()?;
        }
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}

fn ascii_json(value: &Value) -> String {
    let mut result = String::new();
    for c in value.to_string().chars() {
        if c.is_ascii() && c != '\u{7f}' {
            result.push(c);
        } else {
            use std::fmt::Write;
            for part in c.encode_utf16(&mut [0; 2]) {
                write!(result, "\\u{part:04x}").unwrap();
            }
        }
    }
    result
}

fn observe(
    config: &Config,
    commands: &impl Commands,
    root: &Path,
    runtime: &Path,
    persistent: &Path,
    now: f64,
    wall: f64,
    uptime: f64,
    emit: impl FnOnce(String),
) -> io::Result<Sample> {
    let boot = read(&root.join("proc/sys/kernel/random/boot_id"));
    let path = runtime.join("sample.json");
    let old = load(&path);
    let old_failed = old.as_ref().is_some_and(|s| s.fails > 0);
    let reset = old
        .as_ref()
        .is_none_or(|s| s.boot != boot || now < s.mono || s.fails > 0 && now - s.mono > 120.);
    let fresh = || Sample {
        version: 1,
        boot: boot.clone(),
        mono: now,
        wall,
        emitted: now,
        start: now,
        kernel_wall: wall - 90.,
        fails: 0,
        stall: 0,
        outage: false,
        class_name: "ok".into(),
        rx: None,
        assoc_no_data: false,
        recovery: None,
    };
    let mut state = if reset { fresh() } else { old.unwrap() };
    if config.recovery {
        state
            .recovery
            .get_or_insert_with(RecoveryObservation::default);
    } else {
        state.recovery = None;
    }
    let counter = |key| {
        read(&root.join("sys/class/net/wlan0/statistics").join(key))
            .parse::<u64>()
            .ok()
    };
    let rx = counter("rx_bytes");
    let tx = counter("tx_bytes");
    let wireless = read(&root.join("proc/net/wireless"));
    let address = gateway(&read(&root.join("proc/net/route")));
    let mut healthy = address.as_deref().is_some_and(|ip| {
        commands
            .run(&["ping", "-I", "wlan0", "-c1", "-W1", ip], 1.3)
            .is_some()
    });
    let (mut class, mut details) = ("ok", vec![]);
    if !healthy {
        let since = if wall >= state.kernel_wall {
            state.kernel_wall.max(wall - 120.)
        } else {
            wall - 90.
        };
        (healthy, class, details) = diagnostics(
            commands,
            config,
            address.as_deref(),
            since,
            state.recovery.as_mut(),
        );
        state.kernel_wall = wall;
    }
    if let Some(recovery) = state.recovery.as_mut() {
        if !healthy
            && state.fails == 2
            && !recovery.queue_crash
            && !(recovery.timeout && recovery.reset_flow)
        {
            if let Some(kernel) = commands.run(
                &[
                    "journalctl",
                    "-k",
                    "-b",
                    "--no-pager",
                    "--grep",
                    "(?i)cmd queue crashed|cmd timed-out|wlan error reset flow",
                    "-n",
                    "40",
                    "-o",
                    "cat",
                ],
                1.0,
            ) {
                recovery.kernel(&kernel);
            }
        }
        if healthy {
            *recovery = RecoveryObservation::default();
        } else if class == "wlan_path_down" {
            recovery.path_down_since.get_or_insert(now);
        } else {
            recovery.path_down_since = None;
        }
    }
    let mut event = reset.then_some("observation_reset");
    let mut duration = None;
    if healthy {
        if state.outage {
            event = Some("outage_end");
            duration = Some((now - state.start).max(0.));
        }
        state.fails = 0;
        state.stall = 0;
        state.outage = false;
        state.assoc_no_data = false;
        state.class_name = "ok".into();
    } else {
        if state.fails == 0 {
            state.start = now;
        }
        state.fails = (state.fails + 1).min(3);
        state.stall = if rx.is_some() && rx == state.rx {
            (state.stall + 1).min(3)
        } else {
            1
        };
        let associated = details[0].1 == true && state.stall >= 3 && rx.is_some();
        if state.fails >= 3 {
            if !state.outage {
                event = Some("outage_start");
            } else if state.class_name != class || state.assoc_no_data != associated {
                event = Some("outage_change");
            }
            state.outage = true;
            state.assoc_no_data = associated;
            state.class_name = class.into();
        }
    }
    if event.is_none() && now - state.emitted >= 600. {
        event = Some("heartbeat");
    }
    if let Some(event) = event {
        state.emitted = now;
        let mut message = vec![
            ("event", json!(event)),
            ("classification", json!(class)),
            ("confirmed_outage", json!(state.outage)),
            ("failures", json!(state.fails)),
            ("boot", json!(boot)),
            ("wall", json!(wall)),
            ("monotonic", json!(now)),
            ("uptime", json!(uptime)),
            ("gateway", json!(address)),
            ("assoc_no_data", json!(state.assoc_no_data)),
            ("rx_bytes", json!(rx)),
            ("tx_bytes", json!(tx)),
            ("wireless", json!(tail(&wireless, 1024))),
        ];
        if let Some(duration) = duration {
            message.push(("duration", json!(duration)));
        }
        message.extend(details);
        emit(
            message
                .iter()
                .map(|(key, value)| format!("{key}={}", ascii_json(value)))
                .collect::<Vec<_>>()
                .join(" "),
        );
    }
    if !healthy || reset || event.is_some() || old_failed {
        state.mono = now;
        state.wall = wall;
        state.rx = rx;
        atomic(&path, &state, false)?;
    }
    if event.is_some() {
        atomic(&persistent.join("state.json"), &state, false)?;
    }
    Ok(state)
}

fn clock(id: libc::clockid_t) -> io::Result<f64> {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    if unsafe { libc::clock_gettime(id, &mut ts) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(ts.tv_sec as f64 + ts.tv_nsec as f64 / 1e9)
}

#[derive(Deserialize, PartialEq, Serialize)]
enum RecoveryPhase {
    Preparing,
    RebootRequested,
    Complete,
}

#[derive(Deserialize, Serialize)]
struct RecoveryAttempt {
    boot: String,
    id: String,
    wall: f64,
    phase: RecoveryPhase,
}

const REBOOT_COOLDOWN: f64 = 3600.;
const REBOOT_WINDOW: f64 = 24. * 3600.;
const REBOOT_LIMIT: usize = 3;

#[derive(Deserialize, Serialize)]
struct RebootRecord {
    boot: String,
    wall: f64,
}

impl From<&RecoveryAttempt> for RebootRecord {
    fn from(attempt: &RecoveryAttempt) -> Self {
        Self {
            boot: attempt.boot.clone(),
            wall: attempt.wall,
        }
    }
}

#[derive(Default, Deserialize, Serialize)]
struct RecoveryLedger {
    attempt: Option<RecoveryAttempt>,
    reboot_history: Vec<RebootRecord>,
    limit_notice_attempted: bool,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum SavedRecovery {
    Ledger(RecoveryLedger),
    Legacy(RecoveryAttempt),
}

impl RecoveryLedger {
    fn load(path: &Path) -> io::Result<Self> {
        let raw = match fs::read(path) {
            Ok(raw) => raw,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(Self::default()),
            Err(error) => return Err(error),
        };
        Ok(match serde_json::from_slice(&raw)? {
            SavedRecovery::Ledger(ledger) => ledger,
            SavedRecovery::Legacy(attempt) => {
                let reboot_history = if attempt.phase == RecoveryPhase::Preparing {
                    Vec::new()
                } else {
                    vec![RebootRecord::from(&attempt)]
                };
                Self {
                    attempt: Some(attempt),
                    reboot_history,
                    limit_notice_attempted: false,
                }
            }
        })
    }
}

fn recovery_reason(sample: &Sample, uptime: f64) -> Option<&'static str> {
    let evidence = sample.recovery.as_ref()?;
    if uptime <= 600. || !sample.outage {
        return None;
    }
    if evidence.queue_crash || evidence.timeout && evidence.reset_flow {
        return Some("driver_crash");
    }
    if sample.class_name == "wlan_path_down"
        && evidence
            .path_down_since
            .is_some_and(|since| since >= sample.start && sample.mono - since > 300.)
    {
        return Some("wlan_path_down");
    }
    None
}

fn uplink_is_down(root: &Path) -> bool {
    let uptime = read(&root.join("proc/uptime"));
    let now = uptime
        .split_whitespace()
        .next()
        .and_then(|s| s.parse::<f64>().ok());
    let sample = read(&root.join("run/desk-uplink/local"));
    let mut fields = sample.split_whitespace();
    fields.next() == Some("down")
        && now
            .zip(fields.next().and_then(|s| s.parse::<f64>().ok()))
            .is_some_and(|(now, sampled)| (0. ..=5.).contains(&(now - sampled)))
        && fields.next().is_none()
}

fn peer_recovery(
    commands: &impl Commands,
    action: &str,
    attempt: &RecoveryAttempt,
    reason: &str,
) -> bool {
    commands
        .run(
            &[
                "/usr/bin/python3",
                "/usr/local/libexec/desk-node-control/node-control.py",
                "/etc/desk-node-control/config.json",
                "wifi-recovery",
                action,
                &attempt.boot,
                &attempt.id,
                reason,
            ],
            9.,
        )
        .is_some_and(|reply| reply.trim() == "ok")
}

fn recover(
    commands: &impl Commands,
    root: &Path,
    ledger: &Path,
    sample: &Sample,
    wall: f64,
    uptime: f64,
    emit: impl Fn(&str),
) -> io::Result<()> {
    if sample.boot.len() != 36 {
        return Ok(());
    }
    let mut saved = RecoveryLedger::load(ledger)?;
    if let Some(previous) = saved.attempt.as_mut() {
        match previous.phase {
            RecoveryPhase::Preparing => {
                let action = if previous.boot == sample.boot {
                    "cancel"
                } else {
                    "complete"
                };
                if peer_recovery(commands, action, previous, "") {
                    saved.attempt = None;
                    atomic(ledger, &saved, true)?;
                }
                return Ok(());
            }
            RecoveryPhase::RebootRequested => {
                if previous.boot != sample.boot && peer_recovery(commands, "complete", previous, "")
                {
                    previous.phase = RecoveryPhase::Complete;
                    atomic(ledger, &saved, true)?;
                    emit("event=wifi_recovery_rejoined");
                }
                return Ok(());
            }
            RecoveryPhase::Complete => (),
        }
    }
    if saved.reboot_history.last().is_some_and(|last| {
        wall - last.wall < REBOOT_COOLDOWN || (last.boot != sample.boot && uptime < REBOOT_COOLDOWN)
    }) {
        return Ok(());
    }
    let Some(reason) = recovery_reason(sample, uptime) else {
        return Ok(());
    };
    if !uplink_is_down(root) {
        return Ok(());
    }
    saved
        .reboot_history
        .retain(|reboot| wall - reboot.wall < REBOOT_WINDOW);
    let capped = saved.reboot_history.len() >= REBOOT_LIMIT;
    if capped && saved.limit_notice_attempted {
        return Ok(());
    }
    let id = read(&root.join("proc/sys/kernel/random/uuid"));
    if id.len() != 36 {
        return Ok(());
    }
    let attempt = RecoveryAttempt {
        boot: sample.boot.clone(),
        id,
        wall,
        phase: RecoveryPhase::Preparing,
    };
    if capped {
        // A lost acknowledgement must not lead to another ntfy publish.
        saved.limit_notice_attempted = true;
        atomic(ledger, &saved, true)?;
        emit("event=wifi_recovery_limit_reached");
        if !peer_recovery(commands, "notify-limit", &attempt, "") {
            emit("event=wifi_recovery_limit_notification_unconfirmed");
        }
        return Ok(());
    }
    saved.limit_notice_attempted = false;
    saved.attempt = Some(attempt);
    atomic(ledger, &saved, true)?;
    let attempt = saved.attempt.as_mut().unwrap();
    if !peer_recovery(commands, "reserve", attempt, reason) || !uplink_is_down(root) {
        if peer_recovery(commands, "cancel", attempt, "") {
            saved.attempt = None;
            atomic(ledger, &saved, true)?;
        }
        return Ok(());
    }
    attempt.phase = RecoveryPhase::RebootRequested;
    saved.reboot_history.push(RebootRecord::from(&*attempt));
    atomic(ledger, &saved, true)?;
    emit(&format!("event=wifi_recovery_reboot reason={reason}"));
    if commands
        .run(&["/usr/bin/systemctl", "reboot", "--no-block"], 2.)
        .is_none()
    {
        emit("event=wifi_recovery_reboot_unconfirmed");
    }
    Ok(())
}

fn run() -> Result<(), &'static str> {
    let started = Instant::now();
    unsafe {
        libc::umask(0o077);
    }
    let path = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "/etc/desk-wifi-watch.json".into());
    let file = File::open(path).map_err(|_| "OSError")?;
    let config: Config = serde_json::from_reader(file.take(32768)).map_err(|_| "ValueError")?;
    for (peers, allowed) in [
        (
            &config.management_peers,
            ["192.168.1.101", "192.168.1.102", "192.168.1.103"],
        ),
        (
            &config.mesh_peers,
            ["10.10.10.11", "10.10.10.12", "10.10.10.13"],
        ),
    ] {
        if peers.len() != 2
            || peers[0] == peers[1]
            || !peers.iter().all(|ip| allowed.contains(&ip.as_str()))
        {
            return Err("ValueError");
        }
    }
    let lock = OpenOptions::new()
        .append(true)
        .create(true)
        .mode(0o600)
        .open("/run/desk-wifi-watch/lock")
        .map_err(|_| "OSError")?;
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        if io::Error::last_os_error().kind() == io::ErrorKind::WouldBlock {
            return Ok(());
        }
        return Err("OSError");
    }
    let commands = SystemCommands(started + Duration::from_secs(8));
    let uptime = clock(libc::CLOCK_BOOTTIME).map_err(|_| "OSError")?;
    let now = clock(libc::CLOCK_MONOTONIC).map_err(|_| "OSError")?;
    let wall = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "OSError")?
        .as_secs_f64();
    let persistent = Path::new("/var/lib/desk-wifi-watch");
    let sample = observe(
        &config,
        &commands,
        Path::new("/"),
        Path::new("/run/desk-wifi-watch"),
        persistent,
        now,
        wall,
        uptime,
        |event| println!("{event}"),
    )
    .map_err(|_| "OSError")?;
    if config.recovery {
        let commands = SystemCommands(started + Duration::from_secs(18));
        recover(
            &commands,
            Path::new("/"),
            &persistent.join("recovery.json"),
            &sample,
            wall,
            uptime,
            |event| println!("{event}"),
        )
        .map_err(|_| "RecoveryStateError")?;
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("event=observer_error category={error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    const BOOT: &str = "12345678-1234-1234-1234-123456789abc";
    const NEW_BOOT: &str = "22345678-1234-1234-1234-123456789abc";

    fn failed_sample() -> Sample {
        serde_json::from_value(json!({
            "version": 1, "boot": BOOT, "mono": 905, "wall": 12000,
            "emitted": 800, "start": 604, "kernel_wall": 12000,
            "fails": 3, "stall": 3, "outage": true, "class": "wlan_path_down",
            "rx": null, "assoc_no_data": false
        }))
        .unwrap()
    }

    #[test]
    fn recovery_requires_a_confirmed_failure_and_current_boot_evidence() {
        let mut sample = failed_sample();
        assert_eq!(recovery_reason(&sample, 905.), None);
        let mut evidence = RecoveryObservation::default();
        evidence.kernel("AICWFDBG cmd timed-out");
        sample.recovery = Some(evidence);
        assert_eq!(recovery_reason(&sample, 905.), None);
        sample
            .recovery
            .as_mut()
            .unwrap()
            .kernel("wlan error reset flow.");
        assert_eq!(recovery_reason(&sample, 600.), None);
        assert_eq!(recovery_reason(&sample, 905.), Some("driver_crash"));
        sample.outage = false;
        assert_eq!(recovery_reason(&sample, 905.), None);
        sample.outage = true;
        let mut evidence = RecoveryObservation::default();
        evidence.kernel("AICWFDBG(LOGERROR) CMD QUEUE CRASHED");
        sample.recovery = Some(evidence);
        assert_eq!(recovery_reason(&sample, 905.), Some("driver_crash"));
    }

    #[test]
    fn recovery_requires_more_than_five_continuous_minutes_in_path_down() {
        let mut sample = failed_sample();
        sample.recovery = Some(RecoveryObservation {
            path_down_since: Some(605.),
            ..Default::default()
        });
        assert_eq!(recovery_reason(&sample, 905.), None);
        sample.mono += 1.;
        assert_eq!(recovery_reason(&sample, 906.), Some("wlan_path_down"));
        sample.class_name = "isolated".into();
        assert_eq!(recovery_reason(&sample, 906.), None);
        sample.class_name = "wlan_path_down".into();
        sample.recovery.as_mut().unwrap().path_down_since = Some(400.);
        assert_eq!(recovery_reason(&sample, 906.), None);
    }

    struct RecoveryCommands<'a> {
        ledger: &'a Path,
        reserved: bool,
        steps: &'a RefCell<Vec<String>>,
    }

    impl Commands for RecoveryCommands<'_> {
        fn run(&self, args: &[&str], _: f64) -> Option<String> {
            if args[0] == "/usr/bin/python3" {
                let action = args[4];
                self.steps.borrow_mut().push(action.into());
                if action == "reserve" && !self.reserved {
                    return None;
                }
                return Some("ok".into());
            }
            assert_eq!(args, ["/usr/bin/systemctl", "reboot", "--no-block"]);
            let saved = RecoveryLedger::load(self.ledger).unwrap();
            let attempt = saved.attempt.unwrap();
            assert!(attempt.phase == RecoveryPhase::RebootRequested);
            assert_eq!(saved.reboot_history.last().unwrap().wall, attempt.wall);
            self.steps.borrow_mut().push("reboot".into());
            Some(String::new())
        }

        fn pings(&self, _: &[(&str, &str)]) -> Vec<bool> {
            panic!("recovery must reuse the published gateway sample")
        }
    }

    #[test]
    fn recovery_orders_votes_cooldown_journal_and_reboot() {
        let root = std::env::temp_dir().join(format!("desk-recovery-{}", std::process::id()));
        fs::create_dir_all(root.join("proc/sys/kernel/random")).unwrap();
        fs::create_dir_all(root.join("run/desk-uplink")).unwrap();
        fs::write(root.join("proc/uptime"), "905 0").unwrap();
        fs::write(root.join("proc/sys/kernel/random/uuid"), NEW_BOOT).unwrap();
        let path = root.join("run/desk-uplink/local");
        let ledger = root.join("recovery.json");
        let steps = RefCell::new(Vec::new());
        let mut commands = RecoveryCommands {
            ledger: &ledger,
            reserved: false,
            steps: &steps,
        };
        let mut sample = failed_sample();
        sample.recovery = Some(RecoveryObservation {
            queue_crash: true,
            ..Default::default()
        });
        let check = |commands: &RecoveryCommands, sample: &Sample, wall, uptime| {
            recover(commands, &root, &ledger, sample, wall, uptime, |event| {
                steps.borrow_mut().push(event.into())
            })
            .unwrap();
        };

        fs::write(&path, "down 899.9").unwrap();
        check(&commands, &sample, 12000., 905.);
        assert!(steps.borrow().is_empty());
        fs::write(&path, "down 900").unwrap();
        check(&commands, &sample, 12000., 905.);
        assert_eq!(*steps.borrow(), ["reserve", "cancel"]);
        let saved = RecoveryLedger::load(&ledger).unwrap();
        assert!(saved.attempt.is_none());
        assert!(saved.reboot_history.is_empty());
        steps.borrow_mut().clear();

        commands.reserved = true;
        check(&commands, &sample, 12000., 905.);
        check(&commands, &sample, 12030., 935.);
        assert_eq!(
            *steps.borrow(),
            [
                "reserve",
                "event=wifi_recovery_reboot reason=driver_crash",
                "reboot"
            ]
        );
        sample.boot = NEW_BOOT.into();
        check(&commands, &sample, 12060., 20.);
        assert!(steps
            .borrow()
            .ends_with(&["complete".into(), "event=wifi_recovery_rejoined".into()]));
        steps.borrow_mut().clear();
        check(&commands, &sample, 15599., 3600.);
        check(&commands, &sample, 15600., 3599.);
        assert!(steps.borrow().is_empty());
        check(&commands, &sample, 15600., 3600.);
        assert_eq!(steps.borrow().last().map(String::as_str), Some("reboot"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn recovery_blocks_a_fourth_reboot_until_the_rolling_window_expires() {
        let root = std::env::temp_dir().join(format!("desk-recovery-limit-{}", std::process::id()));
        fs::create_dir_all(root.join("proc/sys/kernel/random")).unwrap();
        fs::create_dir_all(root.join("run/desk-uplink")).unwrap();
        fs::write(root.join("proc/uptime"), "3600 0").unwrap();
        fs::write(root.join("proc/sys/kernel/random/uuid"), NEW_BOOT).unwrap();
        fs::write(root.join("run/desk-uplink/local"), "down 3600").unwrap();
        let ledger = root.join("recovery.json");
        let steps = RefCell::new(Vec::new());
        let mut commands = RecoveryCommands {
            ledger: &ledger,
            reserved: true,
            steps: &steps,
        };
        let mut sample = failed_sample();
        sample.recovery = Some(RecoveryObservation {
            queue_crash: true,
            ..Default::default()
        });
        let check = |commands: &RecoveryCommands, sample: &Sample, wall| {
            recover(commands, &root, &ledger, sample, wall, 3600., |event| {
                steps.borrow_mut().push(event.into())
            })
            .unwrap();
        };
        let count = |step| steps.borrow().iter().filter(|value| *value == step).count();

        // Seed the first reboot in the pre-upgrade ledger format.
        atomic(
            &ledger,
            &RecoveryAttempt {
                boot: BOOT.into(),
                id: NEW_BOOT.into(),
                wall: 12000.,
                phase: RecoveryPhase::Complete,
            },
            true,
        )
        .unwrap();
        sample.boot = NEW_BOOT.into();
        check(&commands, &sample, 15600.);
        sample.boot = "32345678-1234-1234-1234-123456789abc".into();
        check(&commands, &sample, 15660.); // Rejoin after the second reboot.

        commands.reserved = false;
        check(&commands, &sample, 19200.);
        assert_eq!(
            RecoveryLedger::load(&ledger).unwrap().reboot_history.len(),
            2
        );
        commands.reserved = true;
        check(&commands, &sample, 19230.);
        sample.boot = "42345678-1234-1234-1234-123456789abc".into();
        check(&commands, &sample, 19290.); // Rejoin after the third reboot.
        assert_eq!(count("reboot"), 2);

        steps.borrow_mut().clear();
        check(&commands, &sample, 22830.);
        check(&commands, &sample, 22860.);
        check(&commands, &sample, 12000. + REBOOT_WINDOW - 1.);
        assert_eq!(
            *steps.borrow(),
            ["event=wifi_recovery_limit_reached", "notify-limit"]
        );
        let saved = RecoveryLedger::load(&ledger).unwrap();
        assert!(saved.limit_notice_attempted);
        assert_eq!(saved.reboot_history.len(), 3);

        check(&commands, &sample, 12000. + REBOOT_WINDOW);
        assert_eq!(count("reboot"), 1);
        assert_eq!(count("notify-limit"), 1);
        let saved = RecoveryLedger::load(&ledger).unwrap();
        assert!(!saved.limit_notice_attempted);
        assert_eq!(saved.reboot_history.len(), 3);
        fs::remove_dir_all(root).unwrap();
    }

    struct FixtureCommands(bool, Vec<bool>);
    impl Commands for FixtureCommands {
        fn run(&self, argv: &[&str], _: f64) -> Option<String> {
            match argv[0] {
                "ping" => self.0.then(String::new),
                "ip" => Some("diagnostic text\n".into()),
                "nmcli" if argv[3].starts_with("GENERAL") => {
                    Some("GENERAL.STATE:100 (connected)".into())
                }
                "nmcli" => Some(r"*:02\:00\:00\:00\:00\:01:62".into()),
                "journalctl" => {
                    Some("wlan0 firmware loaded\nwlan0 password=hidden\nunrelated".into())
                }
                _ => panic!("unexpected command"),
            }
        }
        fn pings(&self, targets: &[(&str, &str)]) -> Vec<bool> {
            assert_eq!(targets.len(), self.1.len());
            self.1.clone()
        }
    }

    #[test]
    fn python_golden_events_and_files() {
        let root = std::env::temp_dir().join(format!("desk-wifi-golden-{}", std::process::id()));
        let python = Command::new("python3")
            .args(["-B", "tests/wifi-golden.py"])
            .arg(&root)
            .output()
            .unwrap();
        assert!(
            python.status.success(),
            "{}",
            String::from_utf8_lossy(&python.stderr)
        );
        let fixture: Value = serde_json::from_slice(&python.stdout).unwrap();
        let config = serde_json::from_value(fixture["config"].clone()).unwrap();
        let run = root.join("rust-run");
        let state = root.join("rust-state");
        fs::create_dir(&run).unwrap();
        fs::create_dir(&state).unwrap();
        for row in fixture["rows"].as_array().unwrap() {
            let commands = FixtureCommands(
                row["healthy"].as_bool().unwrap(),
                serde_json::from_value(row["replies"].clone()).unwrap(),
            );
            let now = row["now"].as_f64().unwrap();
            let mut events = Vec::new();
            observe(
                &config,
                &commands,
                &root,
                &run,
                &state,
                now,
                row["wall"].as_f64().unwrap(),
                now,
                |event| events.push(event),
            )
            .unwrap();
            assert_eq!(json!(events), row["events"], "now={now}");
            for (path, key) in [
                (run.join("sample.json"), "runtime"),
                (state.join("state.json"), "persistent"),
            ] {
                let found: Value = serde_json::from_str(&read(&path)).unwrap();
                for (key, reference) in row[key].as_object().unwrap() {
                    if let Some(expected) = reference.as_f64() {
                        assert_eq!(found[key].as_f64(), Some(expected));
                    } else {
                        assert_eq!(&found[key], reference);
                    }
                }
                assert_eq!(
                    fs::metadata(&path).unwrap().permissions().mode() & 0o777,
                    0o600
                );
            }
        }
        fs::remove_dir_all(&root).unwrap();
    }
}
