# Smart devices and Aquarium

`desk-smart-devices` provides per-device ownership, power controls and schedule
metadata across three nodes. Open `http://192.168.1.186/aquarium` for controls and
logs. The optional Home Assistant integration exposes the same devices as native
entities. The [dashboard guide](DESK_DASHBOARD.md#aquarium) lists the HTTP API.

Start with the offline artifacts and private variables below. Run the explicit
playbook from the repository root:

```sh
ansible-playbook -i inventory.ini playbooks/smart_devices/smart-devices.yml \
  -e @secret/smart-devices/vars.yml -e desk_smart_devices_phase=prepare --step
```

Pass `-e @secret/smart-devices/vars.yml` on **every deployment invocation**,
including HA staging when it supplies the control credentials. The role
defaults `desk_smart_devices_write_enabled` to false. Omitting the private
variables can reset the rendered `write_enabled` flag and disable controls.

## Deployment and rollback

The opt-in [playbook](../playbooks/smart_devices/smart-devices.yml) requires all
three hosts and runs serially. Use `prepare → acl → start → verify` for initial
installation. Prepare stages files; start restarts the service. Verify the
flag, broker connectivity, fresh observations and all three voters.

For an existing fleet, update one node at a time. Drain that node's devices
with `/var/lib/desk-smart-devices/<device>/drain`, wait for unique fresh owners
on the other nodes, then stage/restart the drained node. Preserve `vote.json`.
Wait out the 17s quarantine, verify all three voters and clear the drain markers
before advancing. A handoff can briefly leave the device observation unknown.
Keep rebalance consistently disabled while staging mixed versions.

The installer owns a marked block in `/etc/nats-server.conf`. It validates
the entire candidate with `nats-server -t`, atomically replaces it and signals
HUP. On reload failure it rereads the config, removes only its block and
validates and reloads the result.
Do not run concurrent broker writers. Reapply the ACL phase after a base NATS
rerender, which can remove the block. Validate actual broker authentication
after reload. `install_nats.py --remove` removes only the owned block.

On rollback, disable write admission, drain in-flight work, restore matching
worker/config backups serially and preserve vote terms. If retiring the service,
stop and disable it and remove its ACL block with validation and reload. Keep
other broker config, device schedules and HA recorder/auth/registries intact.

## Configuration and drivers

[Example inventory](../roles/desk_smart_devices/config.example.json) defines
Aquarium UV (`.9`, DID460526654) and Biotope LEDs (`.4`, DID482619622), four-channel
`dosing`, `co2_reactor`, `printer_3d` and `bar_light`. Each board uses one lease and
placement slot. Every device requires `area: aquarium` or `area: workshop`.
Keep stable device IDs across deployments.

Store credentials in `secret/smart-devices/vars.yml`:

- `vault_desk_smart_devices_device_secrets` maps stable IDs to driver credentials.
- `vault_desk_smart_devices_rpc_key` is at least 32 characters and specific to this
  service.
- `vault_desk_smart_devices_nats_users` has distinct `{user,password}` entries for
  `deskb1x`, `deskb2x`, `deskb3x`.
- Power writes require `desk_smart_devices_write_enabled: true`, a separate
  `vault_desk_smart_devices_set_key` of at least 32 characters and three distinct
  `vault_desk_smart_devices_ha_nats_users` identities. Use six distinct usernames.

Use these shapes under `vault_desk_smart_devices_device_secrets` in the existing
private `secret/smart-devices/vars.yml`; values are intentionally absent here:

```yaml
dosing: {deviceid: '<matching public deviceid>', devicekey: '<private key>'}
co2_reactor: {device_id: '<device ID>', local_key: '<16-byte ASCII key>', protocol: '3.3'}
printer_3d: {device_id: '<device ID>', local_key: '<16-byte ASCII key>', protocol: '3.5'}
# bar_light requires no secret entry; existing miIO token entries stay unchanged.
```

| Driver | LAN contract |
| --- | --- |
| miIO | `cuco.plug.cp1`, firmware `2.0.1_0011`. Single boolean property `did=x,siid=2,piid=1` via `get_properties`. Checks DID, message ID, length, checksum, PKCS7 and property shape. No batch, legacy `get_prop power`, metering or arbitrary RPC. |
| eWeLink | CK-BL602-4SW-HS/uiid 141, firmware 1.6.1. AES-CBC/MD5(devicekey), `POST /zeroconf/info` reads. HTTP 404/405/501 or unsupported-command 400 permits bounded `_ewelink._tcp.local` PTR/TXT fallback, with source-IP, TXT ID and ciphertext checks. Timeout or bad identity/ciphertext does not fall back. HTTP/CBC alone does not authenticate firmware that omits the response device ID. |
| Tuya | TCP 6668. 3.3 uses CRC32/AES-ECB and query command 10. 3.5 uses nonce/HMAC negotiation, GCM and commands 3/5/16 to read. Bounded empty ACKs are accepted. Printer DP19 ×0.1 W, DP20 ×0.1 V, DP18 ×0.001 A. CO2 exposes power. A competing LAN client can occupy the device connection. No fallback payload guessing. |
| Magic Home | Model 0x06 RGBW on TCP 5577. State query `81 8a 8b 96` accepts static mode 0x61. RGB and white belong to one `light.bar_light` observation. Brightness/color temperature are not inferred from state bytes. |

The optional printer `energy_kwh` sensor requires a reviewed DP17 scale
`energy_kwh_per_count` (finite, >0 and <=1) and a matching kWh descriptor.
It has no `total_increasing` state class. Verify accumulation/reset semantics
before using it for energy accounting.

Protocol references (independently implemented, no imported vendor dependency):
[SonoffLAN local protocol](https://github.com/AlexxIT/SonoffLAN/blob/master/custom_components/sonoff/core/ewelink/local.py),
[TinyTuya framing](https://github.com/jasonacox/tinytuya/blob/master/tinytuya/core/message_helper.py),
[TinyTuya session negotiation](https://github.com/jasonacox/tinytuya/blob/master/tinytuya/core/XenonDevice.py),
[flux_led model table](https://github.com/lightinglibs/flux_led#supported-models).

The root service uses private 0700 config and state directories, regular root-owned
0600 config/secrets, the venv at `/opt/desk-smart-devices` and sources under
`/usr/local/libexec/desk-smart-devices`. Durable state is in
`/var/lib/desk-smart-devices`. The unit has 40% CPU quota, 96M memory cap,
private tmp, a read-only system filesystem and an empty capability set.
Provision Python 3.11 with venv/pip support before deployment.

## Offline wheelhouse prerequisite

`requirements.lock` is a comments-only placeholder, intentionally not installable.
Set `desk_smart_devices_wheelhouse` and
`desk_smart_devices_requirements_lock` to reviewed builder artifacts. Preflight fails
before any node tasks if absent/placeholder. Installation uses `--no-index
--require-hashes --only-binary=:all:`; it cannot fetch from a package index.

On an approved builder, choose exact compatible versions first. Package set is
`cryptography`, `nats-py`, plus resolved transitive dependencies (normally `cffi`
and `pycparser` for Python 3.11; use actual wheel METADATA). Build the wheelhouse with reviewed versions:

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

## Ownership, transport and status

Each device has three voters and needs two fresh grants. Grant TTL is 15s,
startup quarantine is 17s and owner permit is 10s from request-start BOOTTIME.
The owner reconciles every 2s, standby every 5s. All three nodes are eligible
by default through `desk_smart_devices_eligible_nodes`. Device definitions must
match. The service reuses HA's `lease.py`, `protocol.py` and configuration journal.

Only an eligible owner polls a device every 5s. Each round uses a nonqueueing
per-device lane, 3s BOOTTIME budget and 1s remaining-permit margin, checking
generation before I/O and after receipt. Failed reads retain last confirmed
capability values only until their 15s freshness limit. SIGTERM revokes admission
and drains I/O before closing listeners. An in-flight packet cannot be recalled.

One nats-py connection per node carries voter/status RPC on
`desk.ha.smart_devices.control.<node>`, with replies on
`desk.ha.smart_devices.reply.<requester>.<envelope-id>`. The signed envelope
validates sender/recipient, exact subjects, 32-hex ID and timestamp within 10s.
Replay cache holds 1024 IDs for 20s. Up to 32 requests wait 1.5s. Cached `get`
and `status` never initiate device I/O. Lease grants are uncached.

`GET http://10.10.10.1x:20227/status` binds each node's mesh IP and serves
`write_enabled`, device ID/area, owner/generation, availability, observations,
timestamps and bounded metadata. Clients accept only fresh self-owner claims.
Missing, stale or conflicting claims produce unknown/unavailable. A snapshot
producer stalled for over 1s returns no owner/state claim. The endpoint uses a
bounded HTTP lane and 2s accepted-socket timeout. It has no mutation route or
credentials and relies on private mesh access rather than TLS or HTTP auth.

### Placement and stability

One shared `Placement` per node counts currently permitted smart devices owners in
RAM, with slot cost 100. It samples existing local dashboard
metadata on mesh port 8010 every 1.5s in a separate bounded thread lane; CPU uses
camera's `.75*previous + .25*sample` EWMA, and memory is local MemAvailable.
Pressure is `round(cpu + max(0, 1024-memory_MiB)/32, 2)`. Missing/stale (>15s)
telemetry uses CPU 100 / memory 0, never fabricated zero pressure. Pressure ranks eligible nodes; stale telemetry alone does not revoke a lease.

At equal scores only, the sorted stable device ID's ordinal rotates the sorted
node preference. This yields distinct preferences for the first two devices and 2/2/1 for
five at simultaneous equal-pressure startup. Names and config insertion order
do not change tie order. Keep the same catalog on all three nodes.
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
both gates must pass. Counts differing by only one never trigger release. Extreme pressure can still
affect the receiving node; this is not a global bin-packing guarantee.

`/status.rebalance` exposes `enabled`, `hold_since`, `last_release_at`, and
`cooldown_until`. Times use **local BOOTTIME seconds**, not Unix time and not
cross-node comparable. Hold/cooldown and released-term tombstones are RAM state;
restarts retain persisted lease promises and the original17s quarantine, but do
not retain cooldown timestamps. Handoff intentionally creates a brief unknown
observation gap; it does not turn a device off. Informational handoff logs use
`Rebalancing smart devices: ...` (enable INFO logging to collect them).

## Power control and read-back

Dashboard power commands use newline-delimited JSON on the local
`/run/desk-smart-devices/aquarium.sock` in the service's private runtime
directory. The request contains `device`, boolean `on`, and `channel` for dosing.
The submitter verifies a fresh owner/generation, then publishes one signed
`set` request with a deadline of at most 2.8s. The short-lived connection has
reconnect disabled. The socket confirms only when the returned observation
matches the requested power.

The HA component sends `smart_devices_set` via `/run/desk-cluster/bridge.sock`.
The root agent requires a ready Core owner, no checkpoint in progress and wall
expiry at most 2.8s, further bounded by the remaining Core permit minus 1s.
HA broker identities publish only the three `desk.ha.smart_devices.set.<node>`
subjects and subscribe only to their own `set_reply.<node>.*`. Workers accept
signed owner-routed requests. Voter/control RPC rejects power writes.

The owner validates device, capability, generation, drain eligibility and
deadline. Only boolean `power` and `channel_1` through `channel_4` are writable.
One write runs under the poll lock, followed by up to three read-backs within
the deadline, 150ms apart. A lost acknowledgement can still be confirmed by
read-back. Mismatch or unknown does not replay the write. Last confirmed state
survives failed reads until expiry. Confirmed results refresh the status snapshot
before reply. The 120s/128-entry receipt cache is generation-local RAM. A later
explicit request has a new ID and can trigger another dose.

Light controls are on/off only. No client here edits schedules, pulse, startup,
countdown, color, brightness or arbitrary device configuration. Firmware inching
remains active and may turn a relay off before read-back.

## Notifications

Notifications are enabled by default through `desk_smart_devices_ntfy_enabled`.
Supply the `smart_devices` publisher in `secret/ntfy/publishers.json` or set
the flag to false to run without notifications. The scoped token
publishes to `desk-events` through the management VIP on port 2586. See
[NTFY publisher setup](DESK_NTFY.md).

The first successful owner poll establishes a per-capability baseline for that
generation. Later confirmed On/Off transitions include dosing labels Macros,
Water change, Micros and Fe. A 16-entry RAM queue feeds a separate sender with
a 2s socket timeout. Full queue, expired observations or ownership loss can
drop events. Publication failure does not block polling or power admission.

## Replicated feeder and water logs

The same local socket accepts feeder and water journal commands. The
`aquarium/feeder` and `aquarium/water` documents are encrypted on disk and use
signed peer RPC. A save needs a 2/3 certificate and committed acknowledgements
from at least two nodes. With no majority, the API returns 503. Reads consult
peer revisions before returning the local certified value, and background
repair runs every 15s. Each document is bounded to 2 MiB. Feeder entries
record times and portions; the log sends no hardware commands.

## Home Assistant integration

Set `desk_homeassistant_smart_devices_enabled: true` for matching HA staging.
The installer extracts a public catalog into
`/etc/desk-homeassistant/smart-devices.json`. It stages seven component files
from [desk_smart_devices](../roles/desk_smart_devices/files/desk_smart_devices/),
then installs them during the stopped-Core checkpoint/activation hook. The hook
owns an empty `desk_smart_devices:` key and `.storage/desk_smart_devices`.
The existing certified bundle includes both the component and catalog. The
power bridge uses private `/etc/desk-homeassistant/smart-devices-control.json`.

Core reads all three mesh endpoints concurrently every 5s with 2s per-endpoint
timeouts. Only each owner's self-claim is accepted. Conflicts, malformed state,
timeout or 15s expiry produce unavailable. Public descriptors carry stable IDs,
names, areas, labels and capabilities, without device IPs or credentials.

Stage matched sources/catalog on all Core hosts, standbys first, without
restarting the live owner. Check that the catalog matches the live device
inventory and that the Core container can read all three mesh endpoints. Use a
certified stopped-Core checkpoint with
`handoff=false` to install and restart under the same owner if its lease survives.
Verify bundle replication, entity references and fresh observations. See
[Core operations](HOME_ASSISTANT.md#operations-and-rollback).

The singleton YAML import entry links devices to the HA registry. First creation
suggests Aquarium or Workshop; existing assignments and unassignment remain
under user control. The staging flag does not unload an imported Config Entry.
For removal, unload/remove the entry through HA, then use a reviewed stopped-Core
removal hook for the component, owned empty YAML key and catalog. Restore matched
helper sources and certify the resulting bundle. Preserve unrelated YAML and
registry data. Do not restore an old Core database to undo the integration.

Default IDs include `switch.aquarium_uv`, `switch.biotope_leds`,
`switch.co2_reactor`, `switch.printer_3d`, `sensor.printer_3d_power`,
`sensor.printer_3d_voltage`, `sensor.printer_3d_current` and `light.bar_light`.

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

Review automation and dashboard references after an ID migration. A code rollback
does not undo registry renames. Use the registry API and the same collision
checks for any reverse rename.

HA API references: [device linkage](https://contributors.home-assistant.io/core/entities/registry/),
[areas](https://contributors.home-assistant.io/core/integrations/area-registry/),
[import flow](https://github.com/home-assistant/developers.home-assistant/blob/master/docs/core/integration/config_flow.md).

## Local schedules

Timers expose enabled state, time, repeat and known action/channel. An empty
list differs from a missing list. `local_fields` describes the available
firmware fields. eWeLink exposes per-outlet pulse width and startup metadata
and can report device-wide timers. Tuya supports a reviewed `countdown_dp`
(seconds, 0..86400) when explicitly configured. The miIO 2/1 property has no
local schedule field.

Magic Home reads the six-slot Surplife table with framed `E0 06`, at most once
per five minutes, in a separate optional half-second budget. Timer read errors
do not invalidate good power data. Presets expose device-clock times, enabled
state, RGB hex and brightness where present; scene or unknown modes do not
invent a color. The [flux_led state protocol](https://github.com/lightinglibs/flux_led/blob/master/flux_led/protocol.py)
and [legacy timer encoding](https://github.com/lightinglibs/flux_led/blob/master/flux_led/timer.py)
describe the older format, which does not represent these app presets.

## Optional cloud schedule reads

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

Run [the login helper](../scripts/smart-devices-cloud-login.py) interactively. It prompts
without echo, keeps passwords out of storage and atomically updates only `vault_desk_smart_devices_cloud` in the existing
current-user-owned, nonsymlink 0600 JSON `secret/smart-devices/vars.yml`. Do not
run another writer against that file during login. Xiaomi needs the reviewed
hash-matched token-extractor source; eWeLink uses reviewed SonoffLAN base/cloud
modules and aiohttp. The helper removes private temporary QR/captcha images on exit.

```sh
python3 scripts/smart-devices-cloud-login.py --help
```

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

Tuya uses LAN status and control. Cloud schedule reads are unavailable for
`co2_reactor` and `printer_3d`.

The bounded public projection contains at most 16 timers, roughly 3.2 KiB per
device, with type/at/repeat/enabled and known action/channel/timezone. Local light presets
also include color and brightness.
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

Use the matched worker/HA rollout above for cloud support. To disable it, stage
`{}` as cloud credentials, restart serially and remove only the backed-up
provider session cache if retiring the credentials. Preserve local operations
and any unrelated HA state.

References: [Xiaomi scene API](https://miecosystem.github.io/miot-plugin-sdk/module-miot_service_scene.html),
[eWeLink API v2](https://github.com/CoolKit-Technologies/eWeLink-API/blob/main/en/APICenterV2.md),
[eWeLink refresh and timers](https://github.com/CoolKit-Technologies/eWeLink-API/blob/main/en/OAuth2.0.md).
