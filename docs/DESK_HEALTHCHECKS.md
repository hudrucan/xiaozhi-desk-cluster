# Native recurring VIP healthchecks

The optional `desk_healthcheck_native_enabled` inventory flag replaces only the
three recurring Python probes used by the two Keepalived processes. It is enabled
for the existing three deskboxes. It does not alter VIPs, election priorities,
preemption, backend distribution, failover timers, DNS fallback or voice providers.

`/usr/local/libexec/desk-healthcheck` is a static Linux ARM64 executable built on
the controller with Go 1.22 or later, using only the standard library and
`CGO_ENABLED=0`. No compiler, package or additional daemon is installed on nodes.
Its controller artifact is cached outside Git by source hash. Nodes receive the
root-owned executable through Ansible's atomic copy. There is no checkpoint,
network listener or periodic disk writer. Keepalived still invokes the probes;
only interpreter startup and repeated Python imports are removed.

| Command | Readiness condition | Existing cadence |
| --- | --- | --- |
| `ingress` | HAProxy UNIX stats socket; Settings frontend OPEN, exactly the three expected backends present, at least one UP | 2 seconds; timeout 3; fall/rise 2 |
| `dns` | Local numeric management address at port 5353 answers the frontend probe with exactly `127.0.0.1` over UDP and TCP | 5 seconds; timeout 4; fall/rise 2 |
| `prefer` | Read the current deployed Xiaozhi VIP and local interface addresses; return failure when this node owns it | 5 seconds; timeout 4; fall/rise 2; weight -50 |

Socket reads, DNS framing and JSON reads are bounded. Malformed/missing state,
unavailable sockets and invalid DNS responses return failure; no optimistic
cached health is used. The executable reports through exit status only;
Keepalived logs health transitions. It has no credentials or user-query payloads.
DNS frontend liveness still succeeds during emergency resolver mode. Full Python
metadata/filter/backend validation remains in deployment verification.

## Rollout

For the current installed cluster, use:

```bash
ansible-playbook -i inventory.ini playbooks/cluster/healthchecks.yml --check
ansible-playbook -i inventory.ini playbooks/cluster/healthchecks.yml
```

The dedicated playbook installs the helper everywhere, checks live readiness and
compares the old/new VIP preference before editing any VRRP command. It changes
only three script lines in installed configs, validates Keepalived candidates,
and sends SIGHUP serially to active processes. Inactive instances stay inactive.
Per-node guards retain VIP ownership, protected service PIDs and non-VRRP
configuration. A failed candidate/guard restores that attempt's exact original
configs and reloads active instances. Legacy DNS config and ingress module backups
are retained on the nodes. The normal `playbooks/ui/ingress.yml`, `playbooks/dns/dns.yml` and `playbooks/dns/dns-ipv6.yml`
install the helper before rendering native commands when the flag is enabled;
disabling the flag renders the original Python commands in those normal playbooks.

## Offline checks

```sh
GO111MODULE=off go test -ldflags=-linkmode=external roles/desk_healthcheck/files/healthcheck.go roles/desk_healthcheck/files/healthcheck_test.go
python3 -m unittest discover -s roles/desk_healthcheck/tests -p 'test_*.py'
```

## WLAN gateway signal for DNS

On the three mesh DoH nodes, the existing two-second ingress readiness script
also pings the configured gateway via `wlan0`. The ping runs concurrently with
the existing HAProxy readiness check and has a 600 ms process deadline. It
writes the raw observation atomically to `/run/desk-uplink/local` and the
consecutive failure count to `/run/desk-uplink/failures`. A successful ping
resets the count. A missing, malformed or more than five-second-old sample is
unavailable, and the next observation starts a new streak.

The private DNS proxy returns HTTP 503 for the reserved
`health.desk-dns.test.` DoH question when the count is unavailable or two or
more consecutive pings have failed (about four seconds of failed probes).
An isolated miss keeps the backend eligible. dnsdist uses two failed checks
one second apart and three successful checks for readmission. Direct AdGuard
probes, frontend readiness, status metadata and
real-client routing keep their existing paths. A gateway ping measures the
local path to the router. An upstream outage beyond a reachable router is
outside this signal. The configured emergency pool and DNS VIP election retain
their existing roles if every backend is down.

For the initial cutover, use `playbooks/cluster/wifi-uplink-dns.yml` with
`--limit` for each node, placing the DNS VIP owner last. It backs up managed
configuration, checks the live sample and requires the existing DNS probe to
reach all three backends before completion. Verify DNS and the cluster panel
after each node. A temporary gateway ICMP drop during the audit should remove
only that backend from the VIP owner's pool and restore it after three
successful checks. Measure withdrawal time, query results and node CPU on the
same workload before and after rollout.

### Shared WLAN fault for the VIPs

After three consecutive gateway ping failures (about six seconds of failed
probes), the same ingress invocation checks both mesh peers in parallel.
Keepalived passes their `cluster_ip` values from inventory. The probe uses the
pinned DNS backend certificate and the peer-only `/desk-uplink` route on the
existing DoH listener. A peer returns 204 only while its raw gateway sample is
positive and fresh. The HTTP checks have a shared 600 ms deadline. Once a fault
is active, each failed local ping rechecks the peers.

One fresh positive peer makes the local node ineligible for the Xiaozhi
`.186`, DNS `.250` (including its IPv6 address) and VPN `.254` VIPs.
Keepalived tracks the same boot-local file at weight zero in each existing
instance. The Go check clears the fault after three consecutive local
successes, or immediately when there is no longer a positive peer. During a
total router outage or loss of the mesh witness, the existing VRRP rules
decide VIP ownership. The raw DNS backend health check is independent of the
VRRP fallback.

Apply the DNS uplink play on all three nodes with this revision so every
peer can report its sample. Then run `playbooks/cluster/wifi-uplink-vips.yml`
one node at a time, moving current VIP owners last where possible. Use the
DNS and panel checks after each node. The VIP play only reloads the three
Keepalived processes. Its rescue restores the registered configuration
backups. For a manual rollback, restore those files and send HUP to the
Keepalived, desk-dns-vip and desk-vpn-vip units.
