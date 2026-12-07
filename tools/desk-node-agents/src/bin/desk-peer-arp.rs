//! Refresh the two existing VIP ARP mappings without invoking ip or Python.
use serde::Deserialize;
use std::{
    fs::File,
    io::{self, Read},
    net::Ipv4Addr,
    os::fd::{AsRawFd, FromRawFd, OwnedFd},
    path::Path,
    thread,
    time::{Duration, Instant},
};

#[path = "../lan_observe.rs"]
mod lan_observe;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Deserialize)]
struct Config {
    interface: String,
    local_ip: Ipv4Addr,
    peers: Vec<Peer>,
}
#[derive(Deserialize)]
struct Peer {
    ip: Ipv4Addr,
    mac: String,
}
#[derive(Deserialize)]
struct Snapshot {
    vip: Ipv4Addr,
}
#[derive(Deserialize)]
struct Link {
    ifname: String,
    address: String,
    flags: Vec<String>,
    addr_info: Vec<Address>,
}
#[derive(Deserialize)]
struct Address {
    family: String,
    local: String,
    prefixlen: u8,
}

fn read<T: serde::de::DeserializeOwned>(path: &str) -> Result<T> {
    parse(File::open(path)?)
}

fn parse<T: serde::de::DeserializeOwned>(source: impl Read) -> Result<T> {
    let mut bytes = Vec::new();
    source.take(16385).read_to_end(&mut bytes)?;
    if bytes.len() > 16384 {
        return Err("oversize metadata".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

fn valid_interface(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 15
        && name != "lo"
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
}

fn mac(value: &str) -> Result<[u8; 6]> {
    let parts: Vec<_> = value.split(':').collect();
    if parts.len() != 6
        || parts
            .iter()
            .any(|s| s.len() != 2 || !s.bytes().all(|b| b.is_ascii_hexdigit()))
    {
        return Err("invalid MAC".into());
    }
    let mut result = [0; 6];
    for (byte, part) in result.iter_mut().zip(parts) {
        *byte = u8::from_str_radix(part, 16)?;
    }
    if result == [0; 6] || result[0] & 1 != 0 {
        return Err("MAC must be unicast".into());
    }
    Ok(result)
}

fn frames(config: &Config, snapshot: &Snapshot, links: &[Link]) -> Result<Vec<[u8; 60]>> {
    if !valid_interface(&config.interface) {
        return Err("invalid interface".into());
    }
    let [first, second] = config.peers.as_slice() else {
        return Err("require two peers".into());
    };
    let targets = [(first.ip, mac(&first.mac)?), (second.ip, mac(&second.mac)?)];
    let mut addresses = [config.local_ip, snapshot.vip, first.ip, second.ip];
    addresses.sort();
    if addresses.windows(2).any(|pair| pair[0] == pair[1]) || targets[0].1 == targets[1].1 {
        return Err("addresses must be distinct".into());
    }
    let mut links = links.iter().filter(|link| link.ifname == config.interface);
    let link = links.next().ok_or("missing interface")?;
    if links.next().is_some() {
        return Err("duplicate interface".into());
    }
    let ips = link.addr_info.iter().filter(|a| a.family == "inet");
    let mut management = ips
        .clone()
        .filter(|a| a.local == config.local_ip.to_string());
    let prefix = management
        .next()
        .ok_or("missing management address")?
        .prefixlen;
    if management.next().is_some() || prefix > 32 {
        return Err("invalid management address".into());
    }
    let mask = if prefix == 0 {
        0
    } else {
        u32::MAX << (32 - prefix)
    };
    let network = u32::from(config.local_ip) & mask;
    for ip in [snapshot.vip, first.ip, second.ip].map(u32::from) {
        if ip & mask != network || ip == network || ip == network | !mask {
            return Err("invalid management subnet".into());
        }
    }
    let source = mac(&link.address)?;
    if targets.iter().any(|(_, target)| *target == source) {
        return Err("duplicate source MAC".into());
    }
    if !link.flags.iter().any(|flag| flag == "UP")
        || !ips.clone().any(|a| a.local == snapshot.vip.to_string())
    {
        return Ok(vec![]);
    }
    Ok(targets
        .into_iter()
        .map(|(ip, target)| {
            let mut frame = [0; 60];
            frame[..6].copy_from_slice(&target);
            frame[6..12].copy_from_slice(&source);
            frame[12..22].copy_from_slice(&[8, 6, 0, 1, 8, 0, 6, 4, 0, 2]);
            frame[22..28].copy_from_slice(&source);
            frame[28..32].copy_from_slice(&snapshot.vip.octets());
            frame[32..38].copy_from_slice(&target);
            frame[38..42].copy_from_slice(&ip.octets());
            frame
        })
        .collect())
}

fn checked(value: libc::c_int) -> io::Result<libc::c_int> {
    if value < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(value)
    }
}

fn socket(domain: i32, kind: i32, protocol: i32) -> io::Result<OwnedFd> {
    let fd = checked(unsafe { libc::socket(domain, kind | libc::SOCK_CLOEXEC, protocol) })?;
    let fd = unsafe { OwnedFd::from_raw_fd(fd) };
    let timeout = libc::timeval {
        tv_sec: 1,
        tv_usec: 0,
    };
    for option in [libc::SO_RCVTIMEO, libc::SO_SNDTIMEO] {
        checked(unsafe {
            libc::setsockopt(
                fd.as_raw_fd(),
                libc::SOL_SOCKET,
                option,
                (&timeout as *const libc::timeval).cast(),
                std::mem::size_of_val(&timeout) as _,
            )
        })?;
    }
    Ok(fd)
}

fn u16_at(bytes: &[u8], at: usize) -> u16 {
    u16::from_ne_bytes(bytes[at..at + 2].try_into().unwrap())
}

fn u32_at(bytes: &[u8], at: usize) -> u32 {
    u32::from_ne_bytes(bytes[at..at + 4].try_into().unwrap())
}

fn records(
    mut bytes: &[u8],
    header: usize,
    mut visit: impl FnMut(&[u8]) -> Result<()>,
) -> Result<()> {
    while !bytes.is_empty() {
        if bytes.len() < header {
            return Err("short netlink header".into());
        }
        let size = if header == 4 {
            u16_at(bytes, 0) as usize
        } else {
            u32_at(bytes, 0) as usize
        };
        if size < header || (size + 3) & !3 > bytes.len() {
            return Err("invalid netlink length".into());
        }
        visit(&bytes[..size])?;
        bytes = &bytes[(size + 3) & !3..];
    }
    Ok(())
}

fn dump(kind: u16, payload: &[u8], mut visit: impl FnMut(u16, &[u8]) -> Result<()>) -> Result<()> {
    let fd = socket(libc::AF_NETLINK, libc::SOCK_RAW, libc::NETLINK_ROUTE)?;
    let mut kernel: libc::sockaddr_nl = unsafe { std::mem::zeroed() };
    kernel.nl_family = libc::AF_NETLINK as _;
    let mut request = vec![0; 16];
    request[..4].copy_from_slice(&((16 + payload.len()) as u32).to_ne_bytes());
    request[4..6].copy_from_slice(&kind.to_ne_bytes());
    request[6..8].copy_from_slice(&((libc::NLM_F_REQUEST | libc::NLM_F_DUMP) as u16).to_ne_bytes());
    request[8..12].copy_from_slice(&1u32.to_ne_bytes());
    request.extend(payload);
    let sent = unsafe {
        libc::sendto(
            fd.as_raw_fd(),
            request.as_ptr().cast(),
            request.len(),
            0,
            (&kernel as *const libc::sockaddr_nl).cast(),
            std::mem::size_of_val(&kernel) as _,
        )
    };
    if sent != request.len() as isize {
        return Err(io::Error::last_os_error().into());
    }
    let mut bytes = [0u8; 32768];
    for _ in 0..32 {
        let mut from: libc::sockaddr_nl = unsafe { std::mem::zeroed() };
        let mut len = std::mem::size_of_val(&from) as libc::socklen_t;
        let n = unsafe {
            libc::recvfrom(
                fd.as_raw_fd(),
                bytes.as_mut_ptr().cast(),
                bytes.len(),
                libc::MSG_TRUNC,
                (&mut from as *mut libc::sockaddr_nl).cast(),
                &mut len,
            )
        };
        if n <= 0 || n as usize > bytes.len() || from.nl_pid != 0 {
            return Err("netlink response unavailable".into());
        }
        let mut done = false;
        records(&bytes[..n as usize], 16, |msg| {
            let typ = u16_at(msg, 4);
            if u32_at(msg, 8) != 1
                || u16_at(msg, 6) & libc::NLM_F_DUMP_INTR as u16 != 0
                || typ == libc::NLMSG_ERROR as u16
            {
                return Err("netlink dump failed".into());
            }
            if typ == libc::NLMSG_DONE as u16 {
                if msg.len() >= 20 && u32_at(msg, 16) != 0 {
                    return Err("netlink dump failed".into());
                }
                done = true;
            } else {
                visit(typ, &msg[16..])?;
            }
            Ok(())
        })?;
        if done {
            return Ok(());
        }
    }
    Err("netlink dump exceeded bound".into())
}

fn link(name: &str) -> Result<(i32, Link)> {
    let mut result = None;
    dump(libc::RTM_GETLINK, &[0; 16], |typ, msg| {
        if typ != libc::RTM_NEWLINK || msg.len() < 16 {
            return Err("invalid link response".into());
        }
        let (mut interface, mut address) = (None, None);
        records(&msg[16..], 4, |attr| {
            match u16_at(attr, 2) {
                libc::IFLA_IFNAME => {
                    interface = std::str::from_utf8(&attr[4..])
                        .ok()
                        .map(|s| s.trim_end_matches('\0').to_owned())
                }
                libc::IFLA_ADDRESS if attr.len() == 10 => {
                    address = Some(
                        attr[4..]
                            .iter()
                            .map(|b| format!("{b:02x}"))
                            .collect::<Vec<_>>()
                            .join(":"),
                    )
                }
                _ => {}
            }
            Ok(())
        })?;
        if interface.as_deref() == Some(name) {
            result = Some((
                u32_at(msg, 4) as i32,
                Link {
                    ifname: name.into(),
                    address: address.ok_or("missing MAC")?,
                    flags: if u32_at(msg, 8) & libc::IFF_UP as u32 != 0 {
                        vec!["UP".into()]
                    } else {
                        vec![]
                    },
                    addr_info: vec![],
                },
            ));
        }
        Ok(())
    })?;
    let (index, mut result) = result.ok_or("missing interface")?;
    dump(
        libc::RTM_GETADDR,
        &[libc::AF_INET as u8, 0, 0, 0, 0, 0, 0, 0],
        |typ, msg| {
            if typ != libc::RTM_NEWADDR || msg.len() < 8 {
                return Err("invalid address response".into());
            }
            if msg[0] == libc::AF_INET as u8 && u32_at(msg, 4) == index as u32 {
                records(&msg[8..], 4, |attr| {
                    if u16_at(attr, 2) == libc::IFA_LOCAL && attr.len() == 8 {
                        result.addr_info.push(Address {
                            family: "inet".into(),
                            local: Ipv4Addr::new(attr[4], attr[5], attr[6], attr[7]).to_string(),
                            prefixlen: msg[1],
                        });
                    }
                    Ok(())
                })?;
            }
            Ok(())
        },
    )?;
    Ok((index, result))
}

fn announce(config_path: &str, snapshot_path: &str) -> Result<()> {
    let config: Config = read(config_path)?;
    let snapshot = read(snapshot_path)?;
    if !valid_interface(&config.interface) {
        return Err("invalid interface".into());
    }
    let (index, current) = link(&config.interface)?;
    if frames(&config, &snapshot, &[current])?.is_empty() {
        return Ok(());
    }
    let fd = socket(libc::AF_PACKET, libc::SOCK_RAW, 0x0806u16.to_be() as i32)?;
    let mut address: libc::sockaddr_ll = unsafe { std::mem::zeroed() };
    address.sll_family = libc::AF_PACKET as _;
    address.sll_ifindex = index;
    checked(unsafe {
        libc::bind(
            fd.as_raw_fd(),
            (&address as *const libc::sockaddr_ll).cast(),
            std::mem::size_of_val(&address) as _,
        )
    })?;
    let (fresh_index, current) = link(&config.interface)?;
    if fresh_index != index {
        return Err("interface replaced".into());
    }
    for frame in frames(&config, &read(snapshot_path)?, &[current])? {
        let n = unsafe { libc::send(fd.as_raw_fd(), frame.as_ptr().cast(), frame.len(), 0) };
        if n != frame.len() as isize {
            return Err(io::Error::last_os_error().into());
        }
    }
    Ok(())
}

fn run() -> Result<()> {
    let mut args: Vec<_> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|arg| arg == "--observe-lan") {
        return lan_observe::run(&args[1..]);
    }
    if args == ["--self-test"] {
        // Read-only probe of the real kernel route socket; never open AF_PACKET.
        return link("lo").map(|_| ());
    }
    if args == ["--frames"] {
        #[derive(Deserialize)]
        struct Fixture {
            config: Config,
            snapshot: Snapshot,
            links: Vec<Link>,
        }
        let fixture: Fixture = parse(io::stdin().lock())?;
        let rows: Vec<String> = frames(&fixture.config, &fixture.snapshot, &fixture.links)?
            .iter()
            .map(|f| f.iter().map(|b| format!("{b:02x}")).collect())
            .collect();
        println!("{}", serde_json::to_string(&rows)?);
        return Ok(());
    }
    let validate = args.first().is_some_and(|arg| arg == "--check-config");
    if validate {
        args.remove(0);
    }
    if args.is_empty() || args.len() > 6 || args.len() % 3 != 0 {
        return Err("expected CONFIG SNAPSHOT PERIOD triples".into());
    }
    let mut sources = Vec::new();
    for group in args.chunks_exact(3) {
        let period: u64 = group[2].parse()?;
        if !(2..=60).contains(&period)
            || !Path::new(&group[0]).is_absolute()
            || !Path::new(&group[1]).is_absolute()
        {
            return Err("invalid ARP source".into());
        }
        sources.push((&group[0], &group[1], Duration::from_secs(period)));
    }
    if validate {
        for (config, snapshot, _) in sources {
            let config: Config = read(config)?;
            let snapshot = read(snapshot)?;
            let (_, current) = link(&config.interface)?;
            frames(&config, &snapshot, &[current])?;
        }
        return Ok(());
    }
    // A slow kernel response for one VIP must not delay the other VIP's refresh.
    thread::scope(|scope| {
        for (config, snapshot, period) in sources {
            scope.spawn(move || {
                let mut failed = false;
                loop {
                    let next = Instant::now() + period;
                    let error = announce(config, snapshot).is_err();
                    if error && !failed {
                        eprintln!("Ingress peer ARP announcement unavailable ({config})");
                    }
                    failed = error;
                    thread::sleep(next.saturating_duration_since(Instant::now()));
                }
            });
        }
    });
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("desk-peer-arp: {error}");
        std::process::exit(1);
    }
}
