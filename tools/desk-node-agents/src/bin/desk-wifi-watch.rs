//! Read-only Wi-Fi observer. Keep the existing timer and on-disk sample format.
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

fn atomic(path: &Path, state: &Sample) -> io::Result<()> {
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
        fs::rename(&tmp, path)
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
) -> io::Result<()> {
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
    };
    let mut state = if reset { fresh() } else { old.unwrap() };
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
        (healthy, class, details) = diagnostics(commands, config, address.as_deref(), since);
        state.kernel_wall = wall;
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
        atomic(&path, &state)?;
    }
    if event.is_some() {
        atomic(&persistent.join("state.json"), &state)?;
    }
    Ok(())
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

fn run() -> Result<(), &'static str> {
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
    let commands = SystemCommands(Instant::now() + Duration::from_secs(8));
    let uptime = clock(libc::CLOCK_BOOTTIME).map_err(|_| "OSError")?;
    let now = clock(libc::CLOCK_MONOTONIC).map_err(|_| "OSError")?;
    let wall = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "OSError")?
        .as_secs_f64();
    observe(
        &config,
        &commands,
        Path::new("/"),
        Path::new("/run/desk-wifi-watch"),
        Path::new("/var/lib/desk-wifi-watch"),
        now,
        wall,
        uptime,
        |event| println!("{event}"),
    )
    .map_err(|_| "OSError")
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
