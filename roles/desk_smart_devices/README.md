# Smart devices — owner service and HA power controls

Step 1 has a service, scoped NATS transport, per-device majority controller,
metadata HTTP endpoint and opt-in Ansible playbook. It has not been deployed.
HA, camera and base NATS roles are unchanged. No Home Assistant custom component
is installed in this step. The dashboard must eventually consume HA entities;
it must not access device protocols or this service directly.

## Contract and authority

Each node runs one service and one persisted `Lease` per stable device ID.
`controller.py` intentionally copies the minimal majority election/renewal block
from `roles/desk_camera/files/controller.py:163–180`. Camera reachability and
playback remain omitted. Task 25 restores its placement policy for smart devices:
node pressure plus 100 per locally owned smart devices device. It reuses HA
`lease.py`, `protocol.py`, `config_journal.py` **unchanged**, installed into the
new service directory. The installer does not change their original copies.
A future shared extraction should review both controller copies together.

Three voters, 2/3 fresh grants, 15s grant TTL, 17s startup quarantine, 10s owner
permit from request-start BOOTTIME, owner loop 2s and standby loop 5s remain.
Definitions must match; live owners are sticky. A persisted higher term and
restart quarantine prevent a rebooted voter from immediately contradicting a
lost RAM grant. All three nodes are eligible by default and have equal authority.
`/var/lib/desk-smart-devices/<device>/drain` prevents that node owning that device;
voting remains available. Never delete `vote.json` to accelerate takeover.

Only a currently permitted owner polls every 5s. No standby discovery,
heartbeat, hello or device read occurs. Reads use the existing per-device
nonqueueing worker lane, a 3s BOOTTIME budget and a 1s permit margin; ownership
and generation are checked before each send/retry and after receive. The loop
stays responsive while the bounded driver runs in a thread. SIGTERM first
revokes IO admission, drains real threads and then closes transport/listener.
An in-flight UDP packet cannot be recalled or fenced by the plug itself.
A future non-idempotent operation requires additional device-side safeguards.

Power writes require the explicit `desk_smart_devices_write_enabled: true` flag,
a separate signing key and separate HA broker users. The default remains false
for a matched rollout. Only boolean `power`/`channel_1`..`channel_4` are accepted;
light services expose on/off only. No schedule/timer/inching/pulse/startup,
countdown, colour, brightness or arbitrary configuration write exists. Firmware
inching configured by the vendor app remains active: ON may auto-switch OFF.

## Transport and status

One nats-py connection/node. Requests use
`desk.ha.smart_devices.control.<node>`; responses use
`desk.ha.smart_devices.reply.<requester>.<envelope-id>`. The existing signed envelope
requires node sender/recipient, 32-hex ID and wall timestamp within 10s.
The receiver additionally checks exact subject/reply, bounded replay cache
(20s/1024 IDs), recipient and signature. Pending requests are capped at 32 with
1.5s timeout; grants are never cached. `status`/`get` return cached state and
voter metadata; `lease` is the internal majority control operation. User `get`
does not initiate additional device IO. Voter/control RPC and the old prototype continue to reject `set`. Power uses a
separate HA-only subject/credential, described below.

`GET http://10.10.10.1x:20227/status` has no mutation endpoint or secrets. It
returns the configured `write_enabled` flag and a device list: stable ID, owner, generation,
`available`, `state: available|unknown`, `observed_at`, observed capabilities.
The timestamp is the last successful device read, not HTTP response time.
Lease/generation loss or observation TTL expires availability; missing/failed
reads mean unknown, never off. Remote owner metadata is conservative and bounded
by received owner remaining time and observation freshness. An HTTP snapshot
producer stalled for over 1s returns unknown with no owner/state claim.

The port appeared only in smart devices docs/code in the repository search. Live
port availability has not been inspected. Bind is strictly each node's mesh IP;
there is no TLS or application authentication on this metadata-only endpoint.
Review existing mesh firewall/access before deployment. Tokens, device IPs,
broker URLs and credentials are absent from HTTP. HTTP uses one bounded lane
and a 2s accepted-socket timeout.

## Drivers and configuration

`driver.py` retains typed capabilities and the driver factory. Only
`cuco.plug.cp1`, single boolean power `get_properties` (`did=x,siid=2,piid=1`)
is reviewed. Device declarations in `config.example.json` are public:
Aquarium UV `.9`/DID460526654 and Biotope LEDs `.4`/DID482619622. Their firmware
was reported as `2.0.1_0011`; service tests use synthetic tokens and loopback.
Batch queries, legacy `get_prop power`, metering and arbitrary RPC are excluded.
The low-level client verifies DID, message ID, length, checksum, property shape,
PKCS7 and boolean result. Existing Xiaomi schedules remain untouched.

New driver protocols (Tuya/Surplife, eWeLink/Kamoer, Jebao/ESP32) are future work.
Adding a driver can preserve this worker/controller/transport for existing
capability schemas; adding a platform or any control beyond power needs contract review.
Port 6668 alone does not identify a usable Tuya protocol. No cloud login or
private token export is part of this role.

Required Vault variables (values supplied privately by Huy, not generated here):

- `vault_desk_smart_devices_device_secrets`: mapping stable device ID to `{token: ...}`.
- `vault_desk_smart_devices_rpc_key`: smart devices-specific string, at least 32 characters;
  never use the HA/media key.
- `vault_desk_smart_devices_nats_users`: exactly deskb1x/b2x/b3x, each `{user, password}`
  with three distinct smart devices-specific usernames.

`/etc/desk-smart-devices` is root-owned 0700, config/secrets 0600. Service startup
rejects nonregular, symlink, non-root-owned or non-0600 private files. It uses
only stable-ID secrets; `secret_ref` is descriptive, not a secret-file path.
The private venv is `/opt/desk-smart-devices`; code lives under
`/usr/local/libexec/desk-smart-devices` and state under `/var/lib/desk-smart-devices`.
The hardened root service has no capabilities, a read-only system filesystem,
private tmp, 40% CPU quota and 96M memory cap. Python 3.11 with venv/pip support
must already be provisioned; this role does not install system packages.

## Offline wheelhouse prerequisite

`requirements.lock` is a comments-only placeholder, intentionally not installable.
There are no invented hashes. Set `desk_smart_devices_wheelhouse` and
`desk_smart_devices_requirements_lock` to reviewed builder artifacts. Preflight fails
before any node tasks if absent/placeholder. Installation uses `--no-index
--require-hashes --only-binary=:all:`; it cannot fetch from a package index.

On an approved builder, choose exact compatible versions first. Package set is
`cryptography`, `nats-py`, plus resolved transitive dependencies (normally `cffi`
and `pycparser` for Python 3.11; use actual wheel METADATA). Example commands,
**not executed by this task**, with deliberately unset version variables:

```sh
: "${CRYPTOGRAPHY_VERSION:?Choose reviewed version}"
: "${NATS_PY_VERSION:?Choose reviewed version}"
python3 -m pip download --only-binary=:all: --platform manylinux2014_aarch64 \
  --python-version 3.11 --implementation cp --abi cp311 --abi abi3 --abi none \
  --dest wheelhouse-arm64 "cryptography==$CRYPTOGRAPHY_VERSION" "nats-py==$NATS_PY_VERSION"
python3 -m pip hash wheelhouse-arm64/*.whl
```

Use versions actually offering a manylinux2014 ARM64 wheel; otherwise stop and
review the target's compatible glibc tags rather than accepting source builds.
Create one pinned `package==version --hash=sha256:<actual-wheel-hash>` entry for
**every** resolved dependency, without placeholders. Check wheel architectures,
Requires-Python and dependency markers against node Python/glibc. Validate a
network-disabled `pip install --no-index --find-links=wheelhouse-arm64
--require-hashes --only-binary=:all: -r requirements.lock` on an approved ARM64
Python 3.11 environment, then archive/hash the wheelhouse and lock together.
No download, package installation or dependency cache mutation occurred here.

## NATS lifecycle and rollout

The smart-devices installer edits only its marked user block in the shared
`/etc/nats-server.conf`, validates the complete candidate via `nats-server -t`,
replaces it atomically and signals HUP. Failure after replacement re-reads the
current config, removes **only** the smart devices block, validates/reloads again and
fails. `install_nats.py --remove` is the explicit removal operation. It never
restores a whole stale server config. All unrelated blocks/routes survive.
File identity/content is checked before replacement; the lock coordinates only
this installer, not HA/camera/other writers. Do not run concurrent NATS rollouts.
HUP success is signal delivery, not proof of new-user authentication: actual
service connection/metadata must pass later acceptance.

Camera's installer has no base-template inclusion and its block can be lost on
a base NATS rerender. HA's users are conditionally included by the base template
when `desk_homeassistant_enabled` is true; its own installer is also additive.
Smart devices deliberately follows camera's independent installer rather than adding
a base-role hook. Reapply smart devices's ACL phase after any base NATS rollout and
verify all three brokers. A base rollout may temporarily break smart devices auth;
voter/owner permits expire conservatively. This is a known coexistence risk,
not automatic preservation. Never modify HA/camera/base roles to hide it.

The opt-in `playbooks/smart_devices/smart-devices.yml` is not imported into `site.yml`.
Use all three hosts, phases **prepare → acl → start → verify**, serial 1 per
phase for an initial deployment. `desk_smart_devices_eligible_nodes` defaults to
`[deskb1x, deskb2x, deskb3x]`; preflight rejects unknown nodes. The former
.103-only canary is retired. No single-node quorum shortcut exists. Config
changes require restart; start deliberately restarts the smart devices service.
Prepare copies files/config but does not restart. Do not run full prepare/start
across a running fleet without the rolling ownership gates below.

### Placement and stability

One shared `Placement` per node counts currently permitted smart devices owners in
RAM, with slot cost 100 (camera's policy). It samples existing local dashboard
metadata on mesh port 8010 every 1.5s in a separate bounded thread lane; CPU uses
camera's `.75*previous + .25*sample` EWMA, and memory is local MemAvailable.
Pressure is `round(cpu + max(0, 1024-memory_MiB)/32, 2)`. Missing/stale (>15s)
telemetry uses CPU 100 / memory 0, never fabricated zero pressure. Sampling has
no device IO and does not change the dashboard. This is a preference, not a new
eligibility threshold; a telemetry outage alone does not revoke a healthy lease.

At equal scores only, the sorted stable device ID's ordinal rotates the sorted
node preference. Unlike an unconstrained hash, this yields distinct preferences
for the first two devices and 2/2/1 for five at simultaneous equal-pressure
startup. It does not override a lower pressure/slot score, and changing a name
or config insertion order has no effect. Catalog changes may change future tie
preferences, but do not move healthy owners. All nodes must use the same catalog.
A shared per-node admission lock rechecks the local live slot count after status
fanout before acquiring another device; owner renewals do not use this lock.
This closes the local concurrent-start race without changing quorum or votes.

Healthy owners remain sticky during ordinary placement. Automatic rebalance is
node-wide and enabled by default (`desk_smart_devices_rebalance_enabled`). A
fresh signed `fleet_status` batch per peer supplies all device ownership counts;
there is no device IO or lease caching in this lane. Every configured node must
respond within a collection bounded to <5s, with matching definitions and a
complete catalog, completed 17s voter quarantine, no drain, exactly one owner per
device, and consistent eligible nodes. Near-expiry permits and active cluster
cooldowns also defer release. Unreachable, missing or stale views reset hold.

Only the eligible node with most devices (node-name ascending on a tie) may
release, after its count exceeds the least-loaded eligible peer by >=2 for
`desk_smart_devices_rebalance_hold_seconds` (default60, minimum1). It chooses the
highest sorted device ID and defers if that driver's lane is busy. It acquires
that idle lane, revokes its permit/observations **before** a signed term-matched
`release` clears voter grants, and retains the persisted promise. Voters reject
late renewal of the released term; a higher-term election still needs two votes.
No checkpoint or actuator write is involved. Ordinary shutdown/drain still lets
grants expire and keeps its existing behavior.

Every reached voter records the cluster handoff cooldown; the donor also blocks
new claims on that device for `desk_smart_devices_rebalance_cooldown_seconds`
(default60, minimum60). Another node's election uses the existing pressure/slot
ranking. Missing release ACKs never resurrect the donor: untouched grants expire
within their original15s. Cooldown and the next continuous hold can overlap;
both gates must pass. With defaults and prompt RPC, 3/3/0 normally releases once after
~60s, elects the replacement on a <=5s standby tick, and releases again after a
further ~60–65s, then settles at2/2/2. These are polling estimates, not an SLA.
Counts differing by only one never trigger release. Extreme pressure can still
affect the receiving node; this is not a global bin-packing guarantee.

`/status.rebalance` exposes `enabled`, `hold_since`, `last_release_at`, and
`cooldown_until`. Times use **local BOOTTIME seconds**, not Unix time and not
cross-node comparable. Hold/cooldown and released-term tombstones are RAM state;
restarts retain persisted lease promises and the original17s quarantine, but do
not retain cooldown timestamps. Handoff intentionally creates a brief unknown
observation gap; it does not turn a device off. Informational handoff logs use
`Rebalancing smart devices: ...` (enable INFO logging to collect them).

Deploy matched controller/placement/rebalance/service sources and all three
configs through the reviewed rolling procedure below; keep rebalance disabled
on all nodes while staging a mixed version, then enable consistently. Older
peers lack `fleet_status` and automatically suppress rebalance. Existing NATS
subjects/ACLs and cryptographic signing remain unchanged; no HA component change
is required. Disable rebalance and restore matched backed-up worker sources for
rollback, preserving vote terms. No rollout was executed for this change.

Before deployment approval: supply Vault/wheel artifacts, inspect layout and
baseline, validate all three configs/ACLs, then review exact rollback commands.
For an existing fleet, roll one node at a time in current ownership order, **not**
a fixed .103-first order: drain only that node's owned devices, allow other real
voters to renew and take over, and verify a unique fresh owner per device on the
other two nodes before stopping/updating it. Preserve voter files. Restart and
wait the full 17s quarantine; verify three responsive voters, stable generations,
fresh observations and the expected write flag before the next node. Clear that node's
drain markers once healthy; returning nodes do not steal owners. Repeat for each
node. Do not restart the next voter while another is still quarantined/offline.
Copying/replacing Python files on a running owner before this gate is unsafe.

There is inevitably an observation/owner gap while an old grant expires and a
new quorum elects: this single-active lease protocol cannot promise zero owner
interruption during handoff. The rolling gate avoids stopping a **current** owner
or losing the majority, not this inherent transition gap. Device schedules/state
are unaffected by the rollout itself; do not send device commands during it. Abort the rollout if takeover or
freshness gates fail. No deployment was run here.

Rollback: stop/drain smart devices on all affected nodes, preserve vote files/terms,
remove only smart devices ACLs with full validation/reload, disable its unit and
restore only its own backed-up files if needed. Device state and Xiaomi
schedules are never changed, so no device rollback is required. Freshly added
venv/wheels can be removed after proving nothing references them. No blanket
`/var/lib` cleanup, NATS config restore or unrelated service restart.

## HA Core integration

The optional `desk_smart_devices` custom component lives in `files/desk_smart_devices/`.
It creates switches from a **public catalog derived from the worker inventory**;
Core receives no miIO token, NATS password, RPC signing key or device IP. The
legacy `miio` declaration maps to its known boolean `power` capability in the
installer. Additional drivers can declare public `capabilities` in their device
configuration, for example `{"relay":{"platform":"switch","kind":"boolean"}}`.
Adding devices or another boolean switch driver needs no component changes.
A new entity platform (light, number, button) requires an explicit schema/platform
extension; it must not be silently represented as a boolean switch.

Each 5-second HA poll queries **all three mesh endpoints concurrently**, with a
2-second timeout per endpoint, no environment proxy, redirects or command API.
Owner selection is independent for every device: UV can be on b1 and LEDs on b2,
and Core can run on any node. Only an endpoint's own owner claim is accepted;
peer caches on other nodes cannot keep a failed owner available. Conflicting
owners, no owner, stale generation/observation, invalid booleans and timeouts
produce `unavailable`, never a fabricated `off`. State expires at 15 seconds;
wall-clock skew conservatively makes observations unavailable. The HA entity
registry keeps the length-framed device/capability unique ID across restarts and
owner changes; default object IDs are `switch.aquarium_uv` and
`switch.biotope_leds` (existing registry collisions may add suffixes). Do not
rename device IDs after commissioning. The frontend offers power toggles only when the matched power bridge is enabled.
Dashboard smart devices must use these HA entities, not worker URLs. Power controls preserve the same unique IDs and default entity IDs.

HTTP is used for observations; power uses the separate signed NATS subject. Existing node RPC identities can
request votes, and NATS subject ACLs cannot filter a signed envelope's `action`.
A least-privilege Core reader needs a separate status subject and key/identity
review. The existing metadata endpoint needs no shared-NATS or worker change.
HTTP has no message authentication/TLS: this step trusts the private mesh and
worker host integrity and is unsuitable for untrusted networks. Restore signed
read-only transport before treating the network as hostile. At 3 reads/5 seconds
per active Core, no request causes device IO or polling on standby workers.

Set `desk_homeassistant_smart_devices_enabled: true` only for reviewed preparation.
The role stages an explicit seven-file allowlist and runs `smart_devices_config.py
--prepare` against `/etc/desk-smart-devices/config.json`, extracting only stable IDs,
names, areas and public capability descriptors into `/etc/desk-homeassistant/smart-devices.json`.
Missing/unsupported inventory fails preparation. Observation-only setup needs no
new key; power controls require the separate credentials below.
The opt-in task does **not** restart Core or modify a running generation. The
existing HAHA `component_config.configure()` hook invokes the new installer
while Core is stopped during activation/checkpoint. It copies the five files to
`custom_components/desk_smart_devices/`, adds an owned empty `desk_smart_devices:` YAML key
and saves the catalog as `.storage/desk_smart_devices`. Existing snapshot inclusion
already covers all these paths; no journal/bundle format changes are needed.
Keep the staged installer/catalog/component identical on all possible Core nodes
before checkpoint or owner handoff. Setting the staging flag false does not
remove an already installed catalog/integration; use the reviewed rollback below.

Deployment remains a separate approval. Stage on HA standbys first (recheck
ownership; use b3 then b2 then b1 only if that matches current ownership), then
stage on the unchanged HA owner **without restarting it**. Do not run the full
Home Assistant playbook blindly: it performs unrelated DNS/preparation/controller
updates and requires the complete cluster. Use a reviewed staging-only wrapper
that copies the new allowlist, installer, catalog and updated `component_config.py`
on each host; preserve private file/metadata backups. Confirm each live worker's
public inventory agrees with the catalog before activation, including Core
container bridge reachability to all three mesh endpoints. No worker rollout or
owner redistribution is part of this task.

After all staged hashes match, schedule the existing controlled HA checkpoint
with `handoff=false`: it stops the single Core, runs the install hook, certifies
its bundle to a majority and restarts under the same owner if the lease survives.
Expect an interruption; ownership must be observed, not assumed guaranteed.
Verify the HA entities, configured power admission, recorder history, every node as
endpoint owner in offline tests first, and positive bundle/replica readiness.
Then test a planned HA failover only with separate authorization; restored state
must start unavailable until new worker observations arrive. Do not change lease,
quorum, voter terms, or device schedules to test the component.

Rollback through a separately reviewed removal hook in the same controlled
checkpoint: while Core is stopped, remove the installed smart devices folder, the
owned empty YAML key and `.storage/desk_smart_devices`; disable/remove the corresponding
staged smart devices catalog/helper so activation cannot reinstall it. A removal hook
is not shipped here; review it before production approval. Do not manually stop
Core and race the running HAHA supervisor to edit its generation. Restore only
`component_config.py` from its matching reviewed backup (or remove its smart devices
hook); retain unrelated later edits. Repeat a normal majority-certified HA
checkpoint of that stopped generation before future failover. Preserve recorder,
auth, registries and other integrations; do not restore an old whole-Core DB.
Historical smart devices entity-registry entries may remain unavailable; inspect them
through HA instead of bulk editing the registry. If a user configured a custom
`desk_smart_devices:` YAML block, stop and review rather than deleting it. No worker,
NATS ACL or device rollback is needed.


## Areas and future devices

Each device requires `area: aquarium` or `area: workshop`; missing/null/other
values fail startup and catalog validation. The area is public in `/status` and
the HA catalog. A row/catalog area mismatch yields unknown. Current devices
`aquarium_uv` and `biotope_leds` both use aquarium. Their default object IDs remain
`switch.aquarium_uv` and `switch.biotope_leds`; unique IDs use `desk_smart_devices`.
The disabled `future_examples` outside the active `devices` list illustrate
`dosing` (eWeLink) and `co2` (Tuya), area aquarium; `printer_plug` (Tuya), workshop.
No new driver is implemented and these examples cannot cause device traffic.

HA imports YAML through a singleton Config Entry, required for Device Registry
linkage. `config_flow.py` joins the explicit installer allowlist. On first device
creation only, official Area Registry get/create and Device Registry
`suggested_area` assign Aquarium/Workshop. An existing device receives no new
area suggestion, preserving manual moves and explicit unassignment, including
when the configured area changes. Registry storage files are never edited. Removing YAML or setting the staging
flag false does not delete an imported Config Entry. Any rollback must also
remove/unload that entry through the official HA UI/API as a separately reviewed
step; do not delete `.storage/core.config_entries` or user registry records.

API references: [device linkage](https://contributors.home-assistant.io/core/entities/registry/),
[areas](https://contributors.home-assistant.io/core/integrations/area-registry/),
[import flow](https://github.com/home-assistant/developers.home-assistant/blob/master/docs/core/integration/config_flow.md).
The actual pinned HA image has not been exercised here.

## Planned old-service migration — not executed

All new playbook examples use `-e @secret/smart-devices/vars.yml`. The operator
already moved the secret file; do not open it for this rename. New vault keys:
`vault_desk_smart_devices_rpc_key`, `vault_desk_smart_devices_device_secrets`,
`vault_desk_smart_devices_nats_users`. Preserve existing values/device IDs; change
node usernames to `desk-smart-devices-deskb1x`/`deskb2x`/`deskb3x` (full prefix for
each). New subjects are `desk.ha.smart_devices.*`, markers
`BEGIN/END DESK SMART DEVICES USERS`. Mixed old/new namespaces do not share votes.

1. Inventory live services/owners/markers, dependency artifacts and protected
   baseline. Privately back up the current NATS config, old installer, unit,
   configs and vote directories. This plan requires separate deployment approval.
2. Drain, stop and disable `desk-aquarium.service` on **all three nodes**. Verify
   every old process/UDP lane has stopped before any new service starts. Port
   20227 cannot be shared. The observation gap does not change plug power or
   vendor schedules: do not issue power commands during this migration.
3. Use the preserved **old** `install_nats.py --remove` to remove only the old
   `BEGIN/END DESK AQUARIUM USERS` block, validate the full candidate and reload.
   The new installer removes only its new block. Never restore a stale entire
   NATS config over unrelated changes. Coordinate ACL updates across all brokers.
4. Prepare all nodes with the new playbook, then ACL on all three, then start and
   verify. Before first start, preserve root-only old
   `/var/lib/desk-aquarium/<id>/vote.json` at the corresponding new
   `/var/lib/desk-smart-devices/<id>/vote.json`; do not reset promised terms.
   Enforce restart quarantine17s, three healthy voters, unique ownership,
   fresh area-bearing observations and the configured write flag. Keep the ARM64 wheelhouse
   and complete hash lock prerequisite; this rename supplies neither.
5. Stage the renamed HA sources through Task 24's controlled stopped-Core
   checkpoint path **before first entity creation**. Retire any old staged
   hook/catalog so it cannot reinstall both components. If the old HA domain was
   already activated, stop for a reviewed registry migration; do not directly
   edit HA storage or duplicate entities. Preserve auth/history/registry data.
6. Only after acceptance and verified backups remove the disabled old unit,
   daemon-reload and retire old `/opt`, `/etc`, `/run`, `/usr/local/libexec` and
   `/var/lib/desk-aquarium` paths after checking references. Keep the last rollback
   pair; no blanket deletion command is provided. Rollback stops the new service
   everywhere first, preserves advanced vote promises back to old paths, restores
   only the owned ACL identities with full validation, then starts the old
   generation with quarantine. Never run both generations simultaneously.

Example future invocation (all phases require review; full-cluster preflight
rejects `--limit`):

```sh
ansible-playbook -i inventory.ini playbooks/smart_devices/smart-devices.yml \
  -e @secret/smart-devices/vars.yml -e desk_smart_devices_phase=prepare --step
```

## Additional query-only LAN drivers (Task 26)

`config.example.json` now describes six devices: the original two miIO plugs,
one four-channel eWeLink board, two Tuya devices and one Magic Home light.
This is an example inventory, not an automatic expansion of the role's deployed
inventory. Each board/device keeps one existing lease and placement slot;
`dosing` has four channel entities and one owner. No controller, election,
quorum, placement or lease timing changed. Standbys open no device sockets.

The generic poll lane now reads all capabilities under one owner generation and
one 3-second deadline, then waits five seconds. eWeLink and Tuya invalidate their
RAM response cache at the start of each poll, so one short connection/query feeds
all channels/sensors. A failed capability clears the whole device round to avoid
publishing a fresh device timestamp with an older channel value. This is
conservative: a missing printer measurement also makes its power entity unknown
until a complete round succeeds. Observation timestamps use the oldest value in
the round. No desired-state replay or schedule changes occur.

The only additional implementations are `ewelink_driver.py`, `tuya_driver.py`
and `magic_home_driver.py`, plus registry entries. They use the existing
cryptography dependency and Python stdlib; no vendor libraries are installed.
Only the explicitly enabled power path may write; all other controls stay denied.
Internal eWeLink HTTP **POST /zeroconf/info** is a query,
not a channel-control operation. Tuya's 3.5 session negotiation is necessary for
query authentication and does not set DPs.

Add these shapes under `vault_desk_smart_devices_device_secrets` in the existing
private `secret/smart-devices/vars.yml`; values are intentionally absent here:

```yaml
dosing: {deviceid: '<matching public deviceid>', devicekey: '<private key>'}
co2_reactor: {device_id: '<device ID>', local_key: '<16-byte ASCII key>', protocol: '3.3'}
printer_3d: {device_id: '<device ID>', local_key: '<16-byte ASCII key>', protocol: '3.5'}
# bar_light requires no secret entry; existing miIO token entries stay unchanged.
```

- **eWeLink:** CK-BL602-4SW-HS/uiid 141, firmware 1.6.1, encrypted info envelope
  uses AES-CBC with MD5(devicekey). Check any HTTP reply deviceid if present;
  some firmware omits it, so CBC/plain HTTP alone does not authenticate the
  device. Explicit HTTP 404/405/501 or unsupported-command error 400 allows a
  bounded `_ewelink._tcp.local` PTR query (unicast-response bit), source-IP and
  TXT `id` checked, encrypted `data1..4` concatenated/decrypted. Timeout, bad
  identity or invalid ciphertext returns unknown without a second transport.
  Firmware support for `/zeroconf/info` and actual mDNS routing remain untested;
  do not infer reachability from a successful synthetic peer. Only observed
  `pulses`/`configure` outlet values become `pulse`, `pulse_width_ms` and `startup`
  metadata and HA switch attributes. The user supplied widths 4000/1800000/3500/
  2500 ms are fixture inputs, never defaults written back to the board.
- **Tuya 3.3/3.5:** TCP 6668, one short connection per complete successful poll;
  no scan, heartbeat, control command or automatic query retry. 3.3 is CRC32 plus
  AES-ECB; it has no cryptographic message authentication. 3.5 uses fresh nonce,
  HMAC-verified session negotiation and GCM verification. Only commands 3/5/16
  for 3.5 or command 10 for 3.3 are sent. A bounded number of empty ACKs is
  accepted. Unknown/missing/non-numeric DPs fail closed. The printer uses
  DP19 ×0.1 W, DP20 ×0.1 V (2315 -> 231.5 V), DP18 ×0.001 A. CO2 exposes
  power only. Countdown, memory, calibration and other DPs are never written.
  Other LAN clients/apps can occupy the device's single connection and produce
  unavailable states. Firmware expecting a different DP_QUERY_NEW payload is
  unsupported until observed and reviewed; there is no probing fallback.
- **Energy:** DP17 `add_ele` accumulation/reset and scale have not been measured.
  `energy_kwh` is **disabled by default**. Enable it only after verifying those
  semantics by explicitly supplying `energy_kwh_per_count` (finite >0 and <=1)
  and the matching public sensor descriptor with unit kWh. This is a scaled
  counter with no HA `total_increasing` state class; it is not asserted to be
  lifetime energy or suitable for Energy Dashboard accounting.
- **Magic Home:** model byte 0x06 is listed as RGBW by flux_led. Only query
  `81 8a 8b 96` is sent to TCP 5577. The supplied checksum-valid 14-byte reply
  decodes on, RGB (168,149,131), white 0. Expose `light.bar_light` with RGBW;
  `rgb`/`white` are properties of that one light observation, not writable
  duplicate entities. Do not infer RGBWW or color temperature from byte 11.
  Only the observed mode 0x61 is accepted; other modes become unknown pending
  review. No brightness is invented from maximum RGB or a mode byte.

HA adds sensor/light platforms because boolean switches cannot represent these
observations. Installer allowlists include both new files and the shared model
validates their exact types/units. Unique IDs remain device+capability; default entity IDs are:
`switch.dosing_macros`, `switch.dosing_water_change`, `switch.dosing_micros`,
`switch.dosing_fe`, `switch.co2_reactor`, `switch.printer_3d`,
`sensor.printer_3d_power`, `_voltage`, `_current`,
`light.bar_light`. HA registry collision rules may add suffixes. Existing manual
area assignments stay preserved. The component still concurrently queries all
three mesh endpoints, trusts only each device owner's self-claim, and clears
stale/conflicting/malformed observations. No tokens/device IPs enter its catalog.

Protocol references (independently implemented, no imported vendor dependency):
[SonoffLAN local protocol](https://github.com/AlexxIT/SonoffLAN/blob/master/custom_components/sonoff/core/ewelink/local.py),
[TinyTuya framing](https://github.com/jasonacox/tinytuya/blob/master/tinytuya/core/message_helper.py),
[TinyTuya session negotiation](https://github.com/jasonacox/tinytuya/blob/master/tinytuya/core/XenonDevice.py),
[flux_led model table](https://github.com/lightinglibs/flux_led#supported-models).

No device was queried in Task 26. Synthetic protocol/HA tests are not acceptance
of actual firmware. Before any future deployment, review a complete ARM64
wheelhouse/lock, reconcile staged HA component copies across all Core hosts,
then use the existing stopped-Core checkpoint activation path. Use the existing
standby-first/drain/majority/quarantine rollout plan for matched worker sources;
never stop an owner without verified handoff. Restore matched source/component
backups on rollback, preserve vote terms, and do not restore an old recorder DB.

### Entity names and existing registry entries

Entities use Home Assistant's `has_entity_name`: a device's main `power`
capability has no separate name; other capabilities use short names such as
Power, Voltage, Current and Channel 1. Optional per-device `labels` maps capability
IDs to display names. Dosing labels are channel_1=Macros, channel_2=Water change
(the water-change pump), channel_3=Micros, channel_4=FE (iron). Channel labels also
supply the initial entity-ID suffix: `dosing_macros`, `dosing_water_change`,
`dosing_micros`, `dosing_fe`. A blank label retains `dosing_channel_N`.
Labels must reference
existing capabilities, contain no control characters, and be at most 80
characters. They flow through the worker config and public HA catalog. Unique IDs
always retain the stable device and capability IDs, regardless of labels.

New entities suggest an explicit short entity ID before platform registration,
so a global area/device naming format does not repeat these prefixes. The power
measurement uses `sensor.printer_3d_power`; the main switch remains
`switch.printer_3d`. An occupied ID is left to HA's normal collision handling.
Existing registry unique IDs remain unchanged.

During config-entry setup, migration only renames the exact former
`<platform>.<area>_<device name>_<device/capability object ID>` default. It also
requires this config entry, the former original name, `has_entity_name=false`,
no user display-name override, and a free destination in both registry and live
states. Different IDs, numeric collision suffixes, renamed devices that no longer
match, and other config entries are left alone. This conservative test cannot
infer a user's intent if they manually selected precisely the old default ID;
there is no registry rename history check. Previously unlabelled channel defaults
(`switch.dosing_channel_N`, `has_entity_name=true`, default original name, no user
name override) also migrate once to the labelled ID, subject to the same entry
and free-target checks. Already labelled or custom IDs are retained on later
label changes. Migration uses the registry API, not storage-file edits.

Activation requires staging the matched component plus public catalog on all HA
replicas, then the existing certified stopped-Core checkpoint/install/start
operation (a brief Core interruption). Review entity-ID references in templates,
automations and dashboards and verify all 12 entities after activation; this
code does not rewrite YAML or dashboard references. Back up the current registry
through the certified checkpoint first. Worker display-label changes need the
normal reviewed config rollout; no device writes or protocol changes are needed.
Turning a deployment flag off does not uninstall an activated component or undo
registry renames. A code rollback also leaves renamed entity IDs in place; any
reverse rename needs the same collision/user-change review and registry API.

## Power-only control and read-only schedules

The HA component sends one `smart_devices_set` request over the existing
root-owned `/run/desk-cluster/bridge.sock`. The root agent admits only a ready,
active Core owner with no checkpoint in progress. `smart_devices_api.py` uses a
separate short-lived NATS connection, no reconnect/retry, and a distinct signing
key. Its wall expiry is at most 2.8s and never exceeds the remaining Core permit
minus one second. Core receives no device tokens/local keys.

HA users can publish **only** `desk.ha.smart_devices.set.deskb1x`, `.deskb2x`,
and `.deskb3x`; they can subscribe only to their own `set_reply.<node>.*`.
No HA voter/control subjects are allowed. Worker users subscribe to their own
set subject and publish replies, but cannot publish set requests. Existing
signed node RPC still refuses writes. Configure all six unique broker usernames.

The worker validates exact fields, capability, boolean value, device ID,
owner generation, drain eligibility and deadline. The same per-device lock
covers polling, writes and read-back. There is one driver write call and one
control frame/POST/datagram; handshake/query traffic is separate. Timeout or
lost ACK returns unknown and clears the old capability observation. There is
no automatic command retry or write reconciliation. The next normal 5s poll
can confirm actual state. A successful ACK is followed by a fresh read; a
mismatch returns the observed value and an HA error, never another write.
The HA entity is not optimistic and refreshes ordinary observations after
confirmation. A firmware pulse may already be OFF by read-back; do not interpret
mismatch/unknown as a reason to replay a dosing ON.

Signed envelope replay prevention and a 120s/128-entry business-ID receipt cache
avoid repeated dispatch within a generation; pending jobs are retained. Receipts
are RAM, not a durable exactly-once ledger. Restart changes owner generation;
old commands are rejected. A packet already sent cannot be recalled. An explicit
second user command has a new ID and may trigger dosing again.

Schedule-related attributes are read-only and bounded. eWeLink info/TXT can expose
per-outlet `pulse`, `pulse_width_ms`, `startup`, and optional `timers`. Timers are
labelled `timers_scope: device`, not attributed to an outlet without evidence;
long lists are truncated with `timers_truncated: true`. `local_fields` means only
the fields returned by firmware, not proof of a complete cloud schedule list.
An absent field stays unknown; a returned empty timers list is distinct.
Tuya can report `countdown_seconds` only with an explicitly reviewed
`countdown_dp` in inventory (seconds, 0..86400); no DP is guessed or written.
Magic Home model 0x06 can query its six local timer slots with the documented
read-only `22 2a 2b 0f 86` packet. The owner checks at most once per five minutes,
including failed attempts; it keeps the same ownership/deadline guard and a
separate optional half-second budget. Timer errors leave a good power read
available and clear expired timer metadata. Disabled entries are retained,
unused slots omitted; dates/times are the device's local clock, with no guessed
timezone. Sunrise/sunset or preset modes are described, never executed by HA.
The public size limit can truncate rows, signalled by `timers_truncated`.
A read-only query of bar_light on 2026-12-03 returned two stored daily timers:
16:00 on (default mode), 21:00 off, both disabled; four slots were unused.
The actual reply is covered by a regression fixture; deployed HA acceptance
remains pending. See [flux_led protocol](https://github.com/lightinglibs/flux_led/blob/master/flux_led/protocol.py)
and [timer encoding](https://github.com/lightinglibs/flux_led/blob/master/flux_led/timer.py).
The reviewed miIO 2/1 profile does not expose schedules; it continues to report
`schedule_status: not_available_local`. A public MIoT spec lacking timer
properties does not prove that vendor-app schedules live only in the cloud.
Both Tuya devices returned DP9=0 in a read-only status query. This matches
Tuya's standard countdown DP, but the exact products' mapping is not independently
verified; no countdown mapping is enabled automatically. No local repeating
schedule was identified. Numeric DPs alone do not establish the full app schedule
list. All schedules continue to be configured only in the corresponding vendor app. No schedule
entity/service or config mutation is added.

Before enabling power, supply these private variables (never put values here):

- `vault_desk_smart_devices_set_key`: >=32 characters, different from the voter key.
- `vault_desk_smart_devices_ha_nats_users`: exactly three node entries with
  distinct `{user,password}` identities, also distinct from worker users.
- `desk_smart_devices_write_enabled: true` consistently for worker and HA staging.

Prepare matched worker/config/installer files, apply the **acl** phase on all
brokers, then perform the reviewed serial worker restart/drain and verify votes,
observations and the configured flag. Stage the HA component, root bridge and
private `/etc/desk-homeassistant/smart-devices-control.json` on all Core hosts.
Use the existing stopped-Core certified checkpoint/handoff procedure to activate;
do not restore an old recorder/auth DB. Run no unrelated camera-role rollout.
The base NATS role still overwrites the owned block; reapply the smart-devices
ACL phase after a base NATS rollout. Never restore a stale full broker config.

Rollback admission first by setting the worker flag false and removing HA power
credentials/HA ACL users through the owned installer, then roll back matched
code through the same serial/HA checkpoint lifecycle. Draining/disabled workers
refuse new writes; an already-sent control cannot be undone. Keep schedules,
votes, device secrets and HA registries/recorder intact. Offline tests do not
certify actual firmware power control, broker ACL enforcement, or real HA SDK.

## Optional cloud schedule reads (Task 32)

Cloud schedules are display data. They do not execute, repair or synchronize
schedules. Device/app schedules and all power toggle behavior remain separate.
The current device owner fetches every 600 seconds while reads succeed.
Authentication and transport failures retry after 30 seconds, doubling to
600 seconds. The last successful list and timestamp remain available as
`cloud_stale` after a failure or after 630 seconds without a good read. The
cache lasts for the current ownership generation and lives in memory.

Xiaomi and eWeLink refresh sessions in a separate background lane when the
estimated expiry is within one hour. A schedule read can use the existing
session while refresh runs. Refresh and fetch have independent retry timers
and budgets of up to 12 and four seconds respectively, limited by ownership.
Socket timeouts are at most three seconds. Ownership checks bracket I/O.
System DNS and an in-flight thread cannot be cancelled forcibly. Local polling
continues independently.

`cloud_schedules.py` permits only these operations over verified HTTPS, without
proxies or redirects:

| Provider | Schedule read | Authentication renewal |
| --- | --- | --- |
| Xiaomi | `POST /app/scene/list`, `st_id=8`, `did=<did>`, empty `identify` (no category filter) | GET serviceLogin with passToken, then its restricted Xiaomi STS URL |
| eWeLink | `GET /v2/device/thing/status?type=1&id=<deviceid>&params=timers` | `POST /v2/user/refresh` |

There is no cloud device control or timer/scene create/update/delete route.
Only the configured provider hosts are allowed (Xiaomi regional api.io.mi.com,
account.xiaomi.com; regional CoolKit apia.coolkit.cc).
This application allowlist is not a host firewall egress rule.

The user runs `scripts/smart-devices-cloud-login.py` interactively. Accounts,
and passwords are hidden; a password is never persisted. The
script atomically updates only `vault_desk_smart_devices_cloud` in the existing
current-user-owned, nonsymlink 0600 JSON `secret/smart-devices/vars.yml`. Do not
run another writer against that file during login. Xiaomi needs the reviewed
hash-matched token-extractor source; eWeLink uses reviewed SonoffLAN base/cloud
modules and aiohttp. The helper installs nothing. This session's prepared
`scratchpad/login-smart-cloud.sh` provides `xiaomi [qr|password]` and `ewelink` commands. QR/captcha images are private temporary files removed on exit.
The minimal sessions and public device mapping have this shape (no real values):

```json
{"accounts":{"ewelink":{"region":"as","at":"<session>","rt":"<refresh>","appid":"<app>","expires_at":0}},"devices":{"dosing":{"provider":"ewelink","deviceid":"<id>","timezone":"Asia/Ho_Chi_Minh"}}}
```

Xiaomi stores user_id/pass_token/service_token/ssecurity/region/expiry.
The prepare phase stages that variable as root-only `/etc/desk-smart-devices/cloud.json`.
An empty object disables cloud reads. Optional missing/malformed credentials or
cache do not stop local power polling. Successful token renewals are persisted
0600 under `/var/lib/desk-smart-devices/cloud-PROVIDER.json`, tied to the seed
credential hash. A new login supersedes that cache. These renewed sessions are
node-local: rotated/revoked refresh credentials can require a new login after
failover. No distributed refresh-token synchronization is claimed.

Tuya cloud schedules for co2_reactor/printer_3d are deferred at the user's
request. No Tuya project, cloud credentials or cloud client is needed in this
change. Existing LAN status/control and any local schedule metadata remain.
Their generic next-schedule sensor can remain unknown when no local schedule
is available.

The bounded public projection contains at most 16 timers, roughly 3.2 KiB per
device, with type/at/repeat/enabled and known action/channel/timezone only.
Truncation is explicit. It includes schedule_updated_at and cloud status;
transport errors never change device availability. Holidays/countdowns whose
semantics cannot be evaluated remain in attributes without a guessed next time.
Xiaomi `identify` is an optional scene category, not the device selector.
Using a DID there can silently hide schedules. Select the DID explicitly and
leave that filter empty. This endpoint does not cover every Mi Home automation.

HA adds six `sensor.<device>_next_schedule` entities, `sensor.dosing_pulse` in
seconds, and `sensor.bar_light_color` as RGB hex. The original entity IDs and
unique IDs are preserved. Schedule state displays the next supported event in
Asia/Ho_Chi_Minh, with raw sanitized timers as attributes; cloud error, stale or
unknown schedules have an unknown state. Cron display supports numeric fields,
lists, ranges and steps over eight future dates; it is not an automation engine.
Rare annual schedules beyond that horizon are unknown. Pulse state is unknown
if enabled channels have different widths (per-channel values remain attributes).
Color reflects observed RGB, without inventing an RGB equivalent for white-only
output. All detail sensors require a fresh owner observation.

For rollout, review matched worker sources plus private cloud credentials on all
three nodes, then use the existing drain/quorum/serial-restart procedure. Do not
use `--limit` to evade the exact-three-node preflight. No broker ACL changes or
new dependencies are needed. Stage the matched HA component/catalog on all Core
hosts and activate with the existing stopped-Core certified checkpoint flow;
preserve recorder, registries and auth. For rollback, stage `{}` cloud credentials
and serially restart workers; remove or quarantine only the owned cloud session
cache after backing it up privately. Roll back matched HA sources through the
same Core lifecycle. New registry entries may remain unavailable until removed
through HA's supported UI/API; never restore an old DB to undo this feature.

References: [Xiaomi scene API](https://miecosystem.github.io/miot-plugin-sdk/module-miot_service_scene.html),
[eWeLink API v2](https://github.com/CoolKit-Technologies/eWeLink-API/blob/main/en/APICenterV2.md),
[eWeLink refresh and timers](https://github.com/CoolKit-Technologies/eWeLink-API/blob/main/en/OAuth2.0.md).
