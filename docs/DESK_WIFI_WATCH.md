# Wi-Fi observation and recovery

The observer records connectivity evidence for the AIC8800 Wi-Fi path.
`desk_wifi_watch_recovery` defaults to `false`. With recovery enabled, the
native observer can coordinate a reboot through the existing Node Control
service. It uses the same timer and does not reload the driver.

Run the separate playbook `ansible-playbook -i inventory.ini
playbooks/node/wifi-watch.yml`. It processes inventory order, one node at a time,
requires an active timer and waits for one successful observer execution before
advancing. A successful execution means the observation completed, including when
network probes fail. It is not a connectivity gate. It is not imported by
`site.yml`. The explicit deployment trial can run before the timer's boot grace.

The oneshot runs every 30 seconds after a two-minute boot grace, with five-second
timer accuracy. Healthy samples read the current lowest-metric IPv4 default from
`/proc/net/route` for wlan0, wireless statistics and byte counters directly; they
spawn just `ping -I wlan0 -c1 -W1 <gateway>`. Reading the kernel route table instead
of spawning `ip` on this path was explicitly approved. No gateway is hard-coded.
On failure, the observer retries the router alongside four concurrent probes to
the two physical peers over wlan0 and end0. It also reads `ip route show default
dev wlan0`, the gateway neighbor, two bounded nmcli snapshots (without rescan),
and a recent kernel window (at most 80 entries inspected, 20 matching lines kept).
The window is bounded to two minutes and starts after the last failure snapshot;
wall-clock corrections use a fresh 90-second window. Busy kernel logs can omit
older evidence. No credentials are requested or recorded.

Read `journalctl -t desk-wifi-watch`. `LogLevelMax=notice` filters routine systemd lifecycle messages while `SyslogLevel=notice` keeps all observer stdout/stderr events, including heartbeats, outages and errors, at priority 5. Each event is one line of `key=JSON-value`
fields, including wall time, monotonic time, uptime and rx/tx bytes. Router replies
mean `ok`; only wlan0 peers replying means `router_or_icmp`; only end0 peers
replying means `wlan_path_down`; neither means `isolated`. These are observations,
not proof of a driver fault. Three consecutive failed samples confirm an outage
(roughly 60–90 seconds after the last good sample); a successful retry clears a
failure. Connected with unchanged RX across three failed samples adds
`assoc_no_data`. `outage_start` includes BSSID/signal and filtered kernel evidence;
`outage_end` uses monotonic duration from the first failed sample. Classification
or association-flag changes during an outage produce `outage_change`.

Boot changes, backwards monotonic time, invalid/missing transient state, or a gap
above 120 seconds during failed sampling reset observation without inventing an
outage duration. `/run/desk-wifi-watch/sample.json` holds transient failure counts
on tmpfs. Stable healthy samples write nothing and log nothing. A transition,
initial reset, or ten-minute heartbeat atomically writes
`/var/lib/desk-wifi-watch/state.json` (0600 in a root-owned 0700 directory) and emits
one journal line; the persistent file is a checkpoint, not the source of live
counts after boot. Failed cycles update only the tmpfs sample until an event.

An internal nonblocking flock prevents overlap. The root service bounds its
capabilities to CAP_NET_RAW for ping, with NoNewPrivileges, private tmp and a
read-only system tree except its two state directories. Root also permits local
NetworkManager D-Bus queries and kernel journal reads without granting network
administration capabilities. Every child has a timeout; concurrent pings share
1.5 seconds, other queries use 0.6–1 seconds, and an eight-second command budget
leaves room for cleanup below ten seconds in normal execution. systemd provides
an independent 20-second timeout, Nice=19, idle I/O, CPUQuota=30%, MemoryMax=32M
and TasksMax=32. Debian 12 ARM64 capability/NetworkManager/journal access and
resource limits still require a hardware canary; CPU contention or stuck kernel
I/O can defeat a userspace wall-time expectation. No node validation is implied
by the offline fixtures.

## Recovery review and rollout

Require explicit approval before enabling recovery. First roll out the two
uplink playbooks in [DESK_HEALTHCHECKS.md](DESK_HEALTHCHECKS.md), and stage the
updated Node Control and observer with the default disabled. Review local and
peer uplink samples, DNS backend eligibility and VIP handoff on a canary.

The watch service requires all of these conditions before requesting a reboot.

- Three consecutive failed observations and a fresh negative gateway sample
  from the existing Go healthcheck. The gateway sample expires after five seconds.
- A `cmd queue crashed` entry, or both `cmd timed-out` and
  `wlan error reset flow` in the current boot's kernel journal, or a confirmed
  `wlan_path_down` classification that has run continuously for more than five
  minutes. An outage sample gap over 120 seconds resets the observation.
- Local uptime above ten minutes and a 60-minute cooldown for the last automatic
  reboot, recorded in `/var/lib/desk-wifi-watch/recovery.json`.
- Fewer than three automatic reboot requests in the preceding 24 hours on this
  node. The same ledger stores the request times across boots. If another
  eligible failure hits the cap, the observer records the block and makes one
  attempt to publish a manual-intervention notice through a survivor. Check
  `wifi_recovery_limit_notification_unconfirmed` in the journal if delivery
  could not be confirmed. Recovery can resume when the oldest request reaches
  24 hours.
- Signed replies from both `end0` peers, at least one with a fresh positive
  gateway sample, and exclusive, durable votes from all three controllers. A
  conflicting Node Control operation can block recovery.
- A successful publish to `desk-events` through a survivor with a fresh
  positive sample. The survivor uses its local, mesh-only ntfy ingress. The
  observer then checks its own sample again, persists the attempt, emits
  `wifi_recovery_reboot` to the journal and requests `systemctl reboot --no-block`.

If the router or mesh is down, or a reservation or publish fails, the observer
does not request a reboot. The exclusive votes remain after service restart and
are released after a changed boot ID and a fresh positive gateway sample on the
rejoined node. An interrupted preparation is cancelled on the next run. An
unconfirmed reboot on the same boot retains the votes and ledger for inspection.
The enabled observer reserves up to 18 seconds of its existing 20-second
oneshot timeout and raises `MemoryMax` to 64M for the short-lived peer client.

After approval, provision a dedicated write-only `desk-events` publisher for
`desk-wifi-recovery` and store its token under `wifi_recovery` in the existing
ignored publishers file. Stage `playbooks/dashboard/node-control.yml` with
`--skip-tags xiaozhi_power_boot_gate` and the approved boolean variable on all
three nodes. Then stage `playbooks/node/wifi-watch.yml` with the same setting
and verify the journal and cooldown on the canary. Keep the setting consistent
for subsequent controller and observer runs.

To disable recovery, let an active attempt finish and release its votes, then
apply the observer with `desk_wifi_watch_recovery: false` before disabling it
in Node Control. If an attempt is stuck, stop the timer on the affected node and
inspect its boot ID, fresh uplink sample, ledger and the three controllers'
votes before clearing any state. Keep the ledger so a retry observes cooldown.
For full observer removal, run `playbooks/node/wifi-watch.yml` with
`-e desk_wifi_watch_state=absent`. This stops the observer before removal and
retains an existing recovery ledger and journal evidence.

Offline checks: `python3 -m unittest discover -s roles/desk_wifi_watch/tests -v`,
`python3 -m unittest discover -s roles/desk_node_control/tests -v`,
`cargo test --locked --manifest-path tools/desk-node-agents/Cargo.toml` and the
playbook syntax checks. The serial fixtures remap paths into temporary
directories and replace systemd with local stubs. The Rust tests use a fake
reboot command, and the Python tests use in-process peers.
