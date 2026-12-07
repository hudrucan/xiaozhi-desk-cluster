//! Passive LAN capture. The scan worker supplies the node identity and NATS envelope.
use super::{checked, mac, socket, Result};
use serde::{Serialize, Serializer};
use std::{
    collections::HashMap,
    ffi::CString,
    io::{self, Write},
    net::Ipv4Addr,
    os::fd::AsRawFd,
    time::{Duration, Instant},
};

const ALL: u16 = 3;
const MAX_MACS: usize = 512;

#[derive(Debug, PartialEq, Serialize)]
struct Sighting {
    #[serde(serialize_with = "serialize_mac")]
    mac: [u8; 6],
    ip: Option<Ipv4Addr>,
    hostname: Option<String>,
    source: &'static str,
}

fn serialize_mac<S: Serializer>(
    mac: &[u8; 6],
    serializer: S,
) -> std::result::Result<S::Ok, S::Error> {
    serializer.collect_str(&format_args!(
        "{:02x}:{:02x}:{:02x}:{:02x}:{:02x}:{:02x}",
        mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]
    ))
}

fn lan(raw: &[u8]) -> Option<Ipv4Addr> {
    let ip: [u8; 4] = raw.try_into().ok()?;
    (ip[..3] == [192, 168, 1] && !matches!(ip[3], 0 | 101 | 102 | 103 | 186 | 250 | 255))
        .then_some(ip.into())
}

fn dhcp(payload: &[u8], sender: &[u8; 6]) -> Option<(Option<Ipv4Addr>, Option<String>)> {
    if payload.len() < 241
        || payload[..3] != [1, 1, 6]
        || payload[28..34] != *sender
        || payload[236..240] != [99, 130, 83, 99]
    {
        return None;
    }
    let mut options = &payload[240..];
    let mut kind = None;
    let mut name = None;
    while let Some((&code, rest)) = options.split_first() {
        options = rest;
        match code {
            0 => continue,
            255 => {
                // Requested-IP option 50 is not proof of an assigned address.
                return matches!(kind, Some(1 | 3)).then(|| (lan(&payload[12..16]), name));
            }
            _ => {}
        }
        let (&size, rest) = options.split_first()?;
        let value = rest.get(..usize::from(size))?;
        options = &rest[usize::from(size)..];
        if code == 53 {
            if value.len() != 1 || kind.replace(value[0]).is_some() {
                return None;
            }
        }
        if code == 12
            && (1..=63).contains(&value.len())
            && value[0].is_ascii_alphanumeric()
            && value[value.len() - 1].is_ascii_alphanumeric()
            && value
                .iter()
                .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(b))
        {
            name = Some(String::from_utf8_lossy(value).into_owned());
        }
    }
    None
}

fn parse(frame: &[u8], ignored: &[[u8; 6]]) -> Option<Sighting> {
    let sender: [u8; 6] = frame.get(6..12)?.try_into().ok()?;
    if sender[0] & 1 != 0 || sender == [0; 6] || ignored.contains(&sender) {
        return None;
    }
    let (ip, hostname, source) = match frame.get(12..14)? {
        [8, 6] => {
            let arp = frame.get(14..42)?;
            if arp[..7] != [0, 1, 8, 0, 6, 4, 0] || !matches!(arp[7], 1 | 2) || arp[8..14] != sender
            {
                return None;
            }
            (Some(lan(&arp[14..18])?), None, "arp")
        }
        [8, 0] => {
            let ip = &frame[14..];
            let header = usize::from(*ip.first()? & 15) * 4;
            let total = usize::from(u16::from_be_bytes(ip.get(2..4)?.try_into().ok()?));
            if ip[0] >> 4 != 4
                || header < 20
                || ip.get(9) != Some(&17)
                || u16::from_be_bytes(ip.get(6..8)?.try_into().ok()?) & 0x3fff != 0
            {
                return None;
            }
            let udp = ip.get(header..total)?;
            if udp.get(..4)? != [0, 68, 0, 67] {
                return None;
            }
            let length = usize::from(u16::from_be_bytes(udp.get(4..6)?.try_into().ok()?));
            let (address, hostname) = dhcp(udp.get(8..length)?, &sender)?;
            if address.is_none() && hostname.is_none() {
                return None;
            }
            (address, hostname, "dhcp")
        }
        _ => return None,
    };
    Some(Sighting {
        mac: sender,
        ip,
        hostname,
        source,
    })
}

struct Limit {
    seen: HashMap<[u8; 6], (Instant, Option<Ipv4Addr>, bool)>,
    second: Instant,
    count: usize,
}

impl Limit {
    fn allow(&mut self, value: &Sighting, now: Instant) -> bool {
        if self.seen.get(&value.mac).is_some_and(|(at, ip, named)| {
            now.duration_since(*at) < Duration::from_secs(60)
                && (value.ip.is_none() || value.ip == *ip)
                && (value.hostname.is_none() || *named)
        }) {
            return false;
        }
        if now.duration_since(self.second) >= Duration::from_secs(1) {
            self.second = now;
            self.count = 0;
        }
        if self.count >= 32 {
            return false;
        }
        if self.seen.len() >= MAX_MACS {
            self.seen
                .retain(|_, (at, _, _)| now.duration_since(*at) < Duration::from_secs(60));
        }
        if self.seen.len() >= MAX_MACS && !self.seen.contains_key(&value.mac) {
            return false;
        }
        let (_, ip, named) = self
            .seen
            .get(&value.mac)
            .copied()
            .unwrap_or((now, None, false));
        self.seen.insert(
            value.mac,
            (now, value.ip.or(ip), named || value.hostname.is_some()),
        );
        self.count += 1;
        true
    }
}

fn filter(fd: i32) -> io::Result<()> {
    // Ethernet ARP, or IPv4 UDP with client DHCP ports. X = IPv4 header length.
    let mut code: Vec<libc::sock_filter> = [
        (0x28, 0, 0, 12),
        (0x15, 9, 0, 0x0806),
        (0x15, 0, 7, 0x0800),
        (0x30, 0, 0, 23),
        (0x15, 0, 5, 17),
        (0x28, 0, 0, 20),
        (0x45, 3, 0, 0x3fff),
        (0xb1, 0, 0, 14),
        (0x40, 0, 0, 14),
        (0x15, 1, 0, 0x00440043),
        (0x06, 0, 0, 0),
        (0x06, 0, 0, 2048),
    ]
    .into_iter()
    .map(|(code, jt, jf, k)| libc::sock_filter { code, jt, jf, k })
    .collect();
    let program = libc::sock_fprog {
        len: code.len() as u16,
        filter: code.as_mut_ptr(),
    };
    checked(unsafe {
        libc::setsockopt(
            fd,
            libc::SOL_SOCKET,
            libc::SO_ATTACH_FILTER,
            (&program as *const libc::sock_fprog).cast(),
            std::mem::size_of_val(&program) as libc::socklen_t,
        )
    })
    .map(|_| ())
}

pub(super) fn run(ignored: &[String]) -> Result<()> {
    if ignored.len() != 3 {
        return Err("expected the three management MACs".into());
    }
    let mut ignored = ignored.iter().map(|s| mac(s)).collect::<Result<Vec<_>>>()?;
    let interface = CString::new("wlan0")?;
    let index = unsafe { libc::if_nametoindex(interface.as_ptr()) };
    if index == 0 {
        return Err("wlan0 absent".into());
    }
    let own = std::fs::read_to_string("/sys/class/net/wlan0/address")?;
    ignored.push(mac(own.trim())?);
    // Protocol 0 prevents capturing any other interface before bind.
    let fd = socket(libc::AF_PACKET, libc::SOCK_RAW, 0)?;
    filter(fd.as_raw_fd())?;
    let mut link: libc::sockaddr_ll = unsafe { std::mem::zeroed() };
    link.sll_family = libc::AF_PACKET as u16;
    link.sll_protocol = ALL.to_be();
    link.sll_ifindex = index as i32;
    checked(unsafe {
        libc::bind(
            fd.as_raw_fd(),
            (&link as *const libc::sockaddr_ll).cast(),
            std::mem::size_of_val(&link) as libc::socklen_t,
        )
    })?;
    let mut limit = Limit {
        seen: HashMap::new(),
        second: Instant::now(),
        count: 0,
    };
    let mut out = io::stdout().lock();
    writeln!(out, "ready")?;
    out.flush()?;
    let mut bytes = [0u8; 2048];
    loop {
        let mut len = std::mem::size_of_val(&link) as libc::socklen_t;
        let size = unsafe {
            libc::recvfrom(
                fd.as_raw_fd(),
                bytes.as_mut_ptr().cast(),
                bytes.len(),
                0,
                (&mut link as *mut libc::sockaddr_ll).cast(),
                &mut len,
            )
        };
        if size < 0 {
            let error = io::Error::last_os_error();
            if matches!(
                error.kind(),
                io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) && unsafe { libc::if_nametoindex(interface.as_ptr()) } == index
            {
                continue;
            }
            return Err(error.into());
        }
        if link.sll_ifindex == index as i32 && link.sll_pkttype != libc::PACKET_OUTGOING {
            if let Some(value) = parse(&bytes[..size as usize], &ignored) {
                if limit.allow(&value, Instant::now()) {
                    serde_json::to_writer(&mut out, &value)?;
                    writeln!(out)?;
                    out.flush()?;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const HOST: [u8; 6] = [2, 1, 2, 3, 4, 5];

    fn arp(op: u8, ip: [u8; 4]) -> Vec<u8> {
        let mut frame = vec![0; 42];
        frame[6..12].copy_from_slice(&HOST);
        frame[12..22].copy_from_slice(&[8, 6, 0, 1, 8, 0, 6, 4, 0, op]);
        frame[22..28].copy_from_slice(&HOST);
        frame[28..32].copy_from_slice(&ip);
        frame[38..42].copy_from_slice(&ip);
        frame
    }

    fn request(kind: u8, ip: [u8; 4]) -> Vec<u8> {
        let options = [
            53, 1, kind, 50, 4, 192, 168, 1, 99, 12, 3, b'p', b'c', b'1', 255,
        ];
        let mut frame = vec![0; 14 + 20 + 8 + 240];
        frame[6..12].copy_from_slice(&HOST);
        frame[12..14].copy_from_slice(&[8, 0]);
        frame[14] = 0x45;
        frame[23] = 17;
        frame[34..38].copy_from_slice(&[0, 68, 0, 67]);
        frame[42..45].copy_from_slice(&[1, 1, 6]);
        frame[54..58].copy_from_slice(&ip);
        frame[70..76].copy_from_slice(&HOST);
        frame[278..282].copy_from_slice(&[99, 130, 83, 99]);
        frame.extend(options);
        let total = frame.len() as u16 - 14;
        frame[16..18].copy_from_slice(&total.to_be_bytes());
        frame[38..40].copy_from_slice(&(total - 20).to_be_bytes());
        frame
    }

    #[test]
    fn arp_requests_replies_gratuitous_and_rejections() {
        for op in [1, 2] {
            let frame = arp(op, [192, 168, 1, 33]);
            assert_eq!(
                parse(&frame, &[]).unwrap().ip.unwrap(),
                Ipv4Addr::new(192, 168, 1, 33)
            );
            assert!(parse(&frame, &[HOST]).is_none());
            for n in 0..42 {
                assert!(parse(&frame[..n], &[]).is_none());
            }
        }
        for ip in [
            [0; 4],
            [169, 254, 1, 3],
            [192, 168, 1, 186],
            [192, 168, 1, 250],
        ] {
            assert!(parse(&arp(1, ip), &[]).is_none());
        }
        let mut frame = arp(2, [192, 168, 1, 33]);
        frame[6] = 1;
        assert!(parse(&frame, &[]).is_none());
        frame[6] = 4;
        assert!(parse(&frame, &[]).is_none());
    }

    #[test]
    fn dhcp_validates_payload_and_never_asserts_requested_ip() {
        let discover = request(1, [0; 4]);
        let row = parse(&discover, &[]).unwrap();
        assert_eq!(
            serde_json::to_value(&row).unwrap()["mac"],
            "02:01:02:03:04:05"
        );
        assert_eq!(row.ip, None);
        assert_eq!(row.hostname.as_deref(), Some("pc1"));
        let renew = request(3, [192, 168, 1, 33]);
        assert!(parse(&renew, &[]).unwrap().ip.is_some());
        for n in 0..renew.len() {
            assert!(parse(&renew[..n], &[]).is_none());
        }
        for (index, value) in [
            (20, 0x20),
            (37, 68),
            (70, 4),
            (278, 0),
            (283, 255),
            (284, 5),
        ] {
            let mut bad = renew.clone();
            bad[index] = value;
            assert!(parse(&bad, &[]).is_none());
        }
    }

    #[test]
    fn rate_limit_handles_address_change_and_bounds_floods() {
        let at = Instant::now();
        let mut limit = Limit {
            seen: HashMap::new(),
            second: at,
            count: 0,
        };
        let mut row = parse(&arp(2, [192, 168, 1, 33]), &[]).unwrap();
        assert!(limit.allow(&row, at));
        assert!(!limit.allow(&row, at + Duration::from_secs(59)));
        row.ip = Some(Ipv4Addr::new(192, 168, 1, 34));
        assert!(limit.allow(&row, at + Duration::from_secs(59)));
        assert!(limit.allow(&row, at + Duration::from_secs(120)));
        for i in 0..800 {
            row.mac = [2, 0, 0, 0, (i / 256) as u8, i as u8];
            limit.allow(&row, at + Duration::from_secs(120 + i / 40));
        }
        assert_eq!(limit.seen.len(), MAX_MACS);
    }
}
