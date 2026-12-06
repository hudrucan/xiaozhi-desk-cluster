use std::process::Command;

#[test]
fn frames_match_the_python_owner_gate() {
    let status = Command::new("python3")
        .args([
            "-B",
            "tests/arp-golden.py",
            env!("CARGO_BIN_EXE_desk-peer-arp"),
        ])
        .status()
        .unwrap();
    assert!(status.success());
}

#[test]
fn malformed_and_oversized_metadata_are_rejected() {
    use std::io::Write;
    use std::process::Stdio;
    let mut child = Command::new(env!("CARGO_BIN_EXE_desk-peer-arp"))
        .arg("--frames")
        .stdin(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(&[b' '; 16385])
        .unwrap();
    assert_eq!(child.wait().unwrap().code(), Some(1));
}
