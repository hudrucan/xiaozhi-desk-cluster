# Cluster dashboard

Open `http://192.168.1.186/` for cluster status, `/aquarium` for smart devices and logs,
and `/cameras` for live video. Xiaozhi, DNS and Monitoring retain `/xiaozhi/`,
`/dns/` and `/monitor/`. Display clients can read bounded topology JSON at
`/api/cluster/status`.

For display clients, use the bounded, versioned
[Front-panel API](CLUSTER_PANEL_API.md) at `/api/cluster/panel`.

The page includes rack favicons, an opaque Apple touch icon and a standalone
manifest for iPhone Safari's **Add to Home Screen**. Public assets live beside
the page in `/etc/desk-ui`; the collector serves explicit icon/manifest paths
with one-day icon and five-minute manifest caches. No service worker or offline
cache is installed. The viewport retains its existing layout without
`viewport-fit=cover`. The LAN HTTP and cluster HTTPS routes forward the seven exact icon/manifest
paths to the dashboard alongside `/` and the two read APIs. Existing installations also need the updated
collector; a page-only refresh installs assets but cannot add collector routes.
For existing installations, run `dashboard-helpers.yml` → `dashboard-ui.yml` → `dashboard-routes.yml` under `playbooks/dashboard/` with `--step`, in inventory order deskb1x → deskb2x → deskb3x; the last play updates only HAProxy routes and requires the existing local cluster Unix socket.
For routing-only rollback, restore that node’s saved composer and main config from `/var/tmp/desk-dashboard-routes-*`, validate HTTP+MQTT and gracefully reload, after checking for unrelated config drift; retain collector/assets and avoid role-wide rollback.

## Data and ownership

Three identical `desk-dashboard` services bind only to their existing private IPs
on port 8010. Only configured private peers may read their HTTP endpoints. The
management proxy exposes the read-only status and panel APIs alongside the
features below. `/local` stays private. All upstream addresses come from
installed configuration.

Each collector samples every five seconds. Browser requests return cached data,
and browser polling pauses when the page is hidden. CPU comes from host `/proc/stat`
deltas (guest time is not counted twice, I/O wait is excluded from busy time), RAM
uses MemAvailable, and temperature uses existing thermal sysfs. CPU has no value
until the second sample. VIP ownership is checked against actual local interfaces
and the existing applied VIP metadata, never Cloud desired ownership.

MQTT/Core counts come from the existing local status endpoints. Worker activity
and DNS query rates reuse existing `/run` metadata, checked against node identity,
boot and freshness. Unknown/stale sources are shown as unknown, with no retained
ownership or busy indicators. Native AdGuard HTTP health is labelled responding;
it is not a claim that every external lookup succeeds or that fallback is inactive.

Cloud configuration, runtime apply readiness, DNS policy and Monitoring sync are
read every 30 seconds. Runtime revision uses the existing live runtime status API,
not a newly written bundle on disk. No models are loaded or hashed by this service.
The UI's Config summary means current desired Xiaozhi config is synced and both
worker/core runtime revisions match. Per-service configuration is in node details.

The current worker activity groups LLM and Vision under one compute counter;
the dashboard honestly labels it **LLM / VLM**. No segment number, RTF or token
latency is invented. Those fields need separate telemetry before being shown.

## Aquarium

Open `/aquarium` for Today, Devices, Feeding, Water and Schedules. The dashboard reads node
`/status` snapshots from Smart Devices on mesh port 20227 and uses fresh owner
observations. See [Smart devices](DESK_SMART_DEVICES.md) for deployment,
credentials and device authority.

| Path | Method and purpose |
| --- | --- |
| `/api/cluster/aquarium` | GET full snapshot, or pass `view=today`, `view=devices` or `view=schedules` for a filtered view |
| `/api/cluster/aquarium/toggle` | POST JSON power request, submitted via `/run/desk-smart-devices/aquarium.sock` with owner read-back |
| `/api/cluster/aquarium/feeder` | GET/PUT feeder settings |
| `/api/cluster/aquarium/water` | GET water-test list or POST a new test |
| `/api/cluster/aquarium/water/<id>` | PUT/DELETE one water test by its 32-character lowercase hexadecimal ID |

The in-memory snapshot expires after 2 s and overlapping reads share a probe.
A confirmed, mismatched or uncertain toggle invalidates cached reads locally
and asks mesh peers to invalidate through `POST /internal/aquarium/invalidate`.
This endpoint stays private. After confirmation, a five-second expectation
limits read caching to 300 ms while a fresh owner observation catches up.

Writes require a single matching Origin, `http://192.168.1.186` or
`https://cluster.huynm.dev`. HTTPS requires trusted proxy forwarding.
If `Sec-Fetch-Site` is present, it must be `same-origin`. Aquarium writes use
bounded JSON bodies where applicable. Feeder and water edits use a replicated
journal. A feeder entry records a schedule without sending a device command.

`/aquarium-view.js` and `/cameras-view.js` use `Cache-Control: no-cache` with
conditional requests, distinct SHA-256 ETags for gzip and identity responses,
and `Vary: Accept-Encoding`.

## Cameras

Open `/cameras` for live views and the camera wall. GET `/cameras/api/status`
reports stream status. `/cameras/api/ws` and `/cameras/api/frame.jpeg` proxy
configured HD/SD go2rtc streams and frames while keeping relay credentials
on the server. WebSocket upgrades require the same Origin check as Aquarium
writes. The live page never accepts a browser-supplied upstream URL.

POST JSON to `/cameras/api/ptz` for supported directional moves. The dashboard
checks Origin and forwards the request through `/run/desk-camera/bridge.sock`
to the camera-owner command path. See [Camera media](CAMERA_MEDIA.md) for
ownership, admission and native HA recording/playback.

In landscape with a viewport and camera content area each at least 1600 CSS px
wide, Overview displays four 16:9 cells in a 2×2 grid, including the info cell.
The grid fits the available height above a 32 px bottom inset.

## Live topology

The root page shows two endpoints above the existing node cards. Solid lines
identify the currently observed Xiaozhi and DNS VIP owners; dashed green lines
show other eligible DNS backends according to fresh DNS-owner telemetry. Duplicate
owners are labelled conflicting and their ownership line is withheld. Missing,
stale or offline nodes lose ownership, eligibility and activity highlights.
Fallback is labelled explicitly and no AdGuard eligibility is retained.

Active ASR/LLM-VLM/TTS counters highlight the worker card. These counters do not
correlate requests, so the page does not invent a conversation route between
workers or infer per-query routing from pool eligibility. Brief jobs between
five-second samples may not appear. DNS probe details are a native disclosure
that retains its open state across polling. Node details, confirmation dialogs,
service links and recent events retain their existing behavior.

The map uses the existing status response and polling interval; no collector,
probe, daemon, runtime permission or server load is added. Wire positions are
measured from the actual cards on render/resize, and use a left gutter on mobile.
Only active worker icons animate, respecting reduced motion and pausing when
hidden. This is browser rendering, not a change to voice or DNS scheduling.

## Events

Observed node reachability, reboot, local VIP acquisition/release, service health
and configuration transitions are retained in bounded RAM rings. Peers exchange
these cached rings; aggregate snapshots deduplicate IDs and nearby duplicate node
reachability observations. At most 64 events from the last six hours are returned.
This is an observed event feed, not a complete durable audit log. Whole-cluster
restarts clear it; changes faster than the sample interval may not be observed.
Per-turn voice events stay in Xiaozhi voice logs. The root page shows the three
latest observation groups, with View all and Collapse/Expand controls. Groups
are native disclosures; expanded steps show timestamp, affected nodes, observed
before/after values and source. The timeline scrolls inside a bounded 340 px
region (320 px on mobile). Polling preserves open groups, focus and scroll;
View all/Show latest resets the internal scroll to the top.

Grouping is local to the browser: VIP changes within 90 seconds, and changes
for the same node or same service/revision within five minutes, form a group.
Matching peer observations within 15 seconds share a step with the observed
node list. A group is not proof of a shared root cause, and a recovery icon
reflects the last observation, not current health. Older event records without
structured context remain readable; no previous state is invented for them.

New event records add bounded optional `subject`, `from` and `to` fields. Same-
revision pending must persist for 30 seconds before it is logged; an actual new
revision or explicit failure is immediate. Native service unavailability must
persist for 15 seconds; brief dips and their recoveries stay quiet. Dashboard
health remains immediate; only event emission is delayed. Node telemetry loss
must persist for 30 seconds before a timeline event is emitted. Recovery is
emitted only after a confirmed loss; initial discovery and brief failed reads
stay quiet. The debounce uses observer time, not the stale node timestamp.
Optional `collector_started_at` metadata identifies a new collector instance:
peers emit a separate neutral collector restart event, including across a brief
unavailable sample. A changed boot identity takes precedence over collector
restart; initial discovery alone does not establish a restart. Legacy peers
without collector metadata remain supported. Boot identity is kept
in a three-node RAM map so a reboot can be recognized across an unavailable
sample, without publishing boot IDs. No new probes, log scraping, disk history
or daemon are introduced. The compact panel v1 projection stays compatible.

### HA operation timelines

The existing Cluster timeline also shows confirmed maintenance/reboot operations
from `/api/cluster/operations`. One disclosure contains the observed milestones,
request-to-completion duration, and Drain/Handoff/Reboot/Ready/Sync/Rejoin stages.
Maintenance-only actions use Maintenance/Resume instead of reboot stages. An
active operation is placed first. Fresh readiness metadata identifies the service,
configuration or routing dependency still pending. Cached progress is explicitly
unconfirmed; missing stages remain unmarked. Generic reboot/telemetry rows are
folded only when the same node's operation has the corresponding observed phase
in its time window. Raw collector events remain available in the status API.

VIP history shows an old-owner/new-owner pair and both management IPs only when
a release and subsequent acquisition are observed. Partial or conflicting
acquisitions do not establish a handover. The displayed interval is between
observations, not a measurement of DNS downtime or the failover trigger.

Node controllers retain at most four operations from the last six hours, each
with one first observation for each whitelisted milestone. Existing signed peer
state exchanges carry this bounded display history; no new daemon, JetStream,
probe, endpoint or polling loop is added. Lifecycle milestones share existing
state writes; newly observed recovery milestones cause at most one additional
write per status transition. Repeated/idle reads do not write. History write
failure cannot fail a status read. This metadata never authorizes an action.
History from reachable peers is merged by operation ID/node/start time; it is a
bounded observation history, not a complete audit log or consensus store.

The private state file has an additive `history` field. Legacy state migrates
without changing lease/execution/maintenance records. `playbooks/dashboard/ha-timeline.yml` updates
only the existing controller when no operation is active, checks bounded history
and protects Voice/DNS/VIP services and policy. On rollback it restores the old
source and removes only the additive history field for legacy-reader compatibility.
Apply `playbooks/dashboard/dashboard-ui.yml` afterward to update the page. Normal role provisioning
also installs the new controller and page. Authentication, confirmation,
exclusive leases, drain deadlines and reboot execution remain unchanged.

## Deployment and isolation

```sh
ANSIBLE_LOCAL_TEMP="${DESK_BUILD_ROOT:-/private/tmp}/desk-ui-ansible" ANSIBLE_PIPELINING=1 \
  ansible-playbook -i inventory.ini -u ops playbooks/dashboard/desk-dashboard.yml
```

For page-only updates after the dashboard is installed, use
`ansible-playbook -i inventory.ini playbooks/dashboard/dashboard-ui.yml`. It uses the installed
public membership, retains each prior page, validates the existing proxy routes,
and checks protected runtime/policy before and after each node. It does not
build or restart the collector, node controller, DNS or voice services.

The dependency-free ARM64 binary is compiled on the controller, not the TV boxes.
On Linux, pass `-e desk_build_root=/tmp/desk-build` (or another writable directory) when building the collector. Run the shared build-root checks with `python3 -m unittest discover -s tests -p test_build_root.py`.
The dashboard uses a single Go processor, a 15% service CPU ceiling and 48 MB
maximum memory. CPU weight 1 and nice 10 prioritize DNS and TTS when they
compete with the dashboard for CPU. The service cannot write the root filesystem.
Its only capability is CAP_DAC_READ_SEARCH, explicitly authorized to read worker-owned 0600 activity
metadata without changing the existing writer or restarting it. Credentials/config
bundle paths, /var/lib, /opt and home directories are inaccessible in its service
mount namespace. It reads fixed safe metadata paths and cached APIs; no credential
files are read.

Deployment starts the collectors and gracefully reloads HAProxy with both
HTTP and MQTT configurations validated together. Existing voice, DNS, monitoring,
VIP configuration, processes and policy are guarded against changes. Prior root
pages are retained for per-node rollback on failure. Existing UI/ingress playbooks
retain dashboard routes on subsequent deployments.

## Validation

```sh
GO111MODULE=off go test ./roles/desk_dashboard/files
python -m unittest discover -s roles/desk_dashboard/tests -p 'test_*.py'
python -m unittest discover -s roles/desk_ui/tests -p 'test_*.py'
```

On older Go/Darwin linker combinations, use `go test -ldflags=-linkmode=external`.
Check the public overview, each node's details, `/api/cluster/status`, and the
three unchanged service links. Compare `desk-dashboard` CPUUsageNSec over a
sample interval and MemoryCurrent on each node before claiming any overhead.

## Firmware Web Control link

The optional Xiaozhi Client card probes the configured private IPv4 HTTP endpoint
`/api/status/system` every 15 seconds while healthy. After three consecutive
failures (including invalid device identity/JSON), retries fall to once per hour;
a successful probe restores the 15-second cadence. Backoff lives only in collector
memory, so restarting a collector starts a fresh probe sequence. Browser polling
continues to read the cache and cannot multiply device probes.

A rise in any node's fresh `active_mqtt_connections`, reused from existing gateway
and peer telemetry, wakes a probe on the next collector pass (normally within one
or two 5-second cycles). A sustained nonzero count does not keep waking it. This
is an aggregate hint, not proof that this robot connected: another device can wake
it, and an unobserved disconnect/reconnect or equal-count device swap can be missed.
The pinned gateway exposes no per-device connect signal. For exact wakeups, add a
bounded per-device connection generation to its existing `/status` contract and
forward that hint through peer telemetry; no extra endpoint or MQTT subscription
is needed. Until then the hourly retry is the fallback.

The firmware probe verifies version, device IP and uptime, and retains no SSID or other robot status
fields. Offline or stale health renders a disabled native button. It links directly
to the device only when healthy; no firmware action or camera capture is triggered.


## Confirmed node reboot

`desk_node_control_enabled` explicitly enables a separate `desk-node-control`
service on the private interface (8011). The collector remains GET-only and cannot
read `/etc/desk-node-control`. The new agent holds only a dedicated peer action
key, and implements one fixed action: `/usr/bin/systemctl reboot --no-block`.
There is no SSH or arbitrary command API. The service is root to ask PID1 to run
its ordinary orderly reboot sequence; it has no Linux capabilities.

The dashboard exposes Reboot node in Node details. Prepare and Confirm are
separate same-origin JSON POSTs. Confirm uses a signed 60-second challenge bound
to node identity and current boot ID. Two non-target nodes must durably hold the
same exclusive 10-minute operation lease. The target rechecks both surviving
nodes and persists the executed request ID before scheduling a reboot. Lost
acknowledgements do not trigger retries. Peer traffic uses HMAC, a timestamp and
one-use nonce on the private addresses; public HAProxy routes only the three exact
operation paths, never `/peer/`.

Fresh collector identity/boot, MQTT/core/worker readiness, all shared revisions,
NATS routes and an actual DNS backend health answer are required on all three
nodes before confirmation. Recovery reports accepted/offline/starting/rejoined,
with needs-attention after five minutes if boot/services are not confirmed. It
requires a new boot ID and all service/config checks. Successful recovery releases
the survivor leases and retains a small completed result for one hour on the
peers, so a second tab cannot consume the only recovery notification. Expired leases do not permit another reboot unless all three
nodes are healthy again and the user confirms a new operation. Small operation
state files are written only for explicit actions; no JetStream or metrics history.

The shared peer key is generated once in ignored `secret/desk-node-control.key`.
Never print or commit it. A reboot is never part of rollout verification. Offline
unit fixtures replace the reboot command. A user can test HA by confirming one
node, observing VIP migration, then waiting for Rejoined before another test.
Xiaozhi sessions on the rebooted core are interrupted and must reconnect; they
are not replayed or migrated. Power loss or a node that cannot boot needs manual
intervention. Xiaozhi VIP does not preempt on return; DNS follows its separate
health/priority policy.


The dashboard role and scoped panel/helper refresh playbooks import
`roles/desk_dashboard/tasks/build.yml` for the same source-addressed ARM64 build
cache. Their installation, readiness, isolation guards and rollback paths remain
separate; importing the build tasks does not deploy or restart a service.

Dashboard and node-control health checks use 10-second intervals, 5-second
transition checks and 10-second down checks (fall/rise 2/2). Initial failure or
recovery observation can take 5 seconds longer. Control-plane/VIP health gates
and request retry rules retain their existing settings.

## Xiaozhi power

The Xiaozhi card on the root dashboard can pause the voice runtime across the
three nodes. Turn off requires typing `OFF` within 60 seconds. Turn on is a
manual action. Speakers disconnect while paused. The estimated saving is
580 MB of RAM per node, based on the pre-change measurement. The independent
node controller CPU ceiling is 10% of one core in either power state.

The power action only operates on `xiaozhi-worker`, `xiaozhi-core`,
`xiaozhi-mqtt-gateway` and `xiaozhi-runtime-apply`. The control plane, NATS,
HAProxy and Keepalived continue running. The journal under
`/var/lib/desk-node-control/xiaozhi-power.json` records intent certified by two
of three voters. Off removes startup permission, stops the units and runtime
masks them. On unsets the runtime masks and opens startup permission. A
systemd drop-in requires that permission on every boot, including for units
installed in `/etc/systemd/system` where a runtime mask alone may be shadowed.
A rebooted node needs a reachable quorum before admitting On. A known local
Off can be applied without a quorum. A node that is already running and
partitioned may keep running until it learns the new revision.

The card reports Done only after read-back of all four units on all three
nodes. Partial or Unconfirmed means some work may have taken effect. Read the
status before taking further action. The controller reconciles on commit
and every 15 seconds, and the UI checks after an uncertain write. Local
readiness shows Paused only after all four units are inactive. DNS, NATS
routing, configuration sync and the control-plane ingress check still apply.
Voice deployment roles refuse to run while a power change is pending or any
of the three nodes lacks On admission.

The cluster enables Power through `desk_xiaozhi_power_enabled: true` in
`group_vars/deskboxes.yml`. The dashboard and node controller use this same
setting. The panels show observed runtime state.
Add the dedicated `desk-xiaozhi-power` write-only **desk-events** publisher to
ignored `secret/ntfy/publishers.json` under `xiaozhi_power`. Verify it with
`ntfy-integrations.yml --tags ntfy_publishers` before staging controllers.
An interactive change sends one notification through the applied management VIP
on a best-effort basis without retries. An interrupted coordinator or
unreachable publisher can result in no notification.
Beszel's current `xiaozhi*` systemd monitoring does not see this intent.
Before first Off, review alerts for these four exact units and suppress only
their expected down notifications during the pause. Keep monitoring the
control plane and restore normal voice alerts after On.

For rollout, start with all three voice stacks On and healthy, no maintenance or
Settings apply in progress, and no existing external runtime masks on the four
units. Retain backups of the root page, both HAProxy configs, and controller
unit, config and helpers. Run `playbooks/dashboard/node-control.yml` with
`--step --skip-tags xiaozhi_power_boot_gate`. After all three controllers report
On and Done, run the same playbook with `--step --tags xiaozhi_power_boot_gate`.
Verify the loaded drop-ins and unchanged voice and VIP state after each node.
Run `dashboard-helpers.yml` and `dashboard-routes.yml` with `--step`, then use
`dashboard-ui.yml --step` to expose
the control once the routes have passed validation. The settings
and packet forwarding paths should keep responding throughout. Apply VPN UI
and Network scan quotas through their separate guarded rollouts. On the first
approved Off, check all four unit states on each node and confirm the VIP and
other apps remain reachable. Verify persistence on one planned reboot before
relying on it. Then turn On and confirm speaker reconnection.

For rollback while the controllers still agree, request On and require all
three nodes to report Done. Hide the card and withdraw only its API routes.
Remove the four owned `desk-power.conf` drop-ins on each node and reload
systemd before disabling the controller feature or restoring its old unit and
helpers. Verify the voice units remain active, and retain the certified journal
for review. If On cannot be certified, stop the rollback and reconcile the
nodes first. Removing the gates during a partial Off could start voice services
against the last certified intent.
