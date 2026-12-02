# Aquarium read-only service — pending deployment

Step 1 has a service, scoped NATS transport, per-device majority controller,
metadata HTTP endpoint and opt-in Ansible playbook. It has not been deployed.
HA, camera and base NATS roles are unchanged. No Home Assistant custom component
is installed in this step. The dashboard must eventually consume HA entities;
it must not access device protocols or this service directly.

## Contract and authority

Each node runs one service and one persisted `Lease` per stable device ID.
`controller.py` intentionally copies the minimal majority election/renewal block
from `roles/desk_camera/files/controller.py:163–180`, with camera health,
playback, telemetry and score policy removed by Task 23b approval. It reuses HA
`lease.py`, `protocol.py`, `config_journal.py` **unchanged**, installed into the
new service directory. The installer does not change their original copies.
A future shared extraction should review both controller copies together.

Three voters, 2/3 fresh grants, 15s grant TTL, 17s startup quarantine, 10s owner
permit from request-start BOOTTIME, owner loop 2s and standby loop 5s remain.
Definitions must match; live owners are sticky. A persisted higher term and
restart quarantine prevent a rebooted voter from immediately contradicting a
lost RAM grant. Voters run on all three nodes even when only deskb3x is eligible.
`/var/lib/desk-aquarium/<device>/drain` prevents that node owning that device;
voting remains available. Never delete `vote.json` to accelerate takeover.

Only a currently permitted owner polls every 5s. No standby discovery,
heartbeat, hello or device read occurs. Reads use the existing per-device
nonqueueing worker lane, a 3s BOOTTIME budget and a 1s permit margin; ownership
and generation are checked before each send/retry and after receive. The loop
stays responsive while the bounded driver runs in a thread. SIGTERM first
revokes IO admission, drains real threads and then closes transport/listener.
An in-flight UDP packet cannot be recalled or fenced by the plug itself.
A future non-idempotent operation requires additional device-side safeguards.

All writes are disabled: service startup requires JSON `write_enabled: false`;
`set` returns `writes_disabled` at the signed NATS boundary; the generic worker
refuses every non-get action; `MiioPlug.write` also raises `writes_disabled`.
The miIO descriptor advertises `writable: false`. Setting the future flag true
fails startup. Stage 3 must explicitly review code/tests to enable anything.
Task 22's lower-level synthetic wire write tests are retained to protect the
protocol implementation; they never contact the real plugs.

## Transport and status

One nats-py connection/node. Requests use
`desk.ha.aquarium.control.<node>`; responses use
`desk.ha.aquarium.reply.<requester>.<envelope-id>`. The existing signed envelope
requires node sender/recipient, 32-hex ID and wall timestamp within 10s.
The receiver additionally checks exact subject/reply, bounded replay cache
(20s/1024 IDs), recipient and signature. Pending requests are capped at 32 with
1.5s timeout; grants are never cached. `status`/`get` return cached state and
voter metadata; `lease` is the internal majority control operation. User `get`
does not initiate additional device IO. No Core credential/admission is claimed
or emulated; the optional Task 22 RPC prototype is not the running service's
transport, and both paths reject writes.

`GET http://10.10.10.1x:20227/status` has no mutation endpoint or secrets. It
returns `write_enabled: false` and a device list: stable ID, owner, generation,
`available`, `state: available|unknown`, `observed_at`, observed capabilities.
The timestamp is the last successful device read, not HTTP response time.
Lease/generation loss or observation TTL expires availability; missing/failed
reads mean unknown, never off. Remote owner metadata is conservative and bounded
by received owner remaining time and observation freshness. An HTTP snapshot
producer stalled for over 1s returns unknown with no owner/state claim.

The port appeared only in aquarium docs/code in the repository search. Live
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
capability schemas; adding a platform or enabling writes needs contract review.
Port 6668 alone does not identify a usable Tuya protocol. No cloud login or
private token export is part of this role.

Required Vault variables (values supplied privately by Huy, not generated here):

- `vault_desk_aquarium_device_secrets`: mapping stable device ID to `{token: ...}`.
- `vault_desk_aquarium_rpc_key`: aquarium-specific string, at least 32 characters;
  never use the HA/media key.
- `vault_desk_aquarium_nats_users`: exactly deskb1x/b2x/b3x, each `{user, password}`
  with three distinct aquarium-specific usernames.

`/etc/desk-aquarium` is root-owned 0700, config/secrets 0600. Service startup
rejects nonregular, symlink, non-root-owned or non-0600 private files. It uses
only stable-ID secrets; `secret_ref` is descriptive, not a secret-file path.
The private venv is `/opt/desk-aquarium`; code lives under
`/usr/local/libexec/desk-aquarium` and state under `/var/lib/desk-aquarium`.
The hardened root service has no capabilities, a read-only system filesystem,
private tmp, 40% CPU quota and 96M memory cap. Python 3.11 with venv/pip support
must already be provisioned; this role does not install system packages.

## Offline wheelhouse prerequisite

`requirements.lock` is a comments-only placeholder, intentionally not installable.
There are no invented hashes. Set `desk_aquarium_wheelhouse` and
`desk_aquarium_requirements_lock` to reviewed builder artifacts. Preflight fails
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

Aquarium's installer edits only its marked user block in the shared
`/etc/nats-server.conf`, validates the complete candidate via `nats-server -t`,
replaces it atomically and signals HUP. Failure after replacement re-reads the
current config, removes **only** the aquarium block, validates/reloads again and
fails. `install_nats.py --remove` is the explicit removal operation. It never
restores a whole stale server config. All unrelated blocks/routes survive.
File identity/content is checked before replacement; the lock coordinates only
this installer, not HA/camera/other writers. Do not run concurrent NATS rollouts.
HUP success is signal delivery, not proof of new-user authentication: actual
service connection/metadata must pass later acceptance.

Camera's installer has no base-template inclusion and its block can be lost on
a base NATS rerender. HA's users are conditionally included by the base template
when `desk_homeassistant_enabled` is true; its own installer is also additive.
Aquarium deliberately follows camera's independent installer rather than adding
a base-role hook. Reapply aquarium's ACL phase after any base NATS rollout and
verify all three brokers. A base rollout may temporarily break aquarium auth;
voter/owner permits expire conservatively. This is a known coexistence risk,
not automatic preservation. Never modify HA/camera/base roles to hide it.

The opt-in `playbooks/aquarium/aquarium.yml` is not imported into `site.yml`.
Use all three hosts, phases **prepare → acl → start → verify**, serial 1 per
phase. `desk_aquarium_eligible_nodes` defaults to `[deskb3x]`. There is no
single-node quorum shortcut. A future approved canary prepares three real
voters/brokers but permits only .103 to poll. Configuration changes require
restart; the start phase deliberately restarts the aquarium service. Existing
running replicas should be drained/verified before replacement. Prepare does
not restart or enable any service; no production commands were run here.

Before deployment approval: supply Vault and validated wheel artifacts, inspect
port/broker layout and protected service baseline, review configs/unit, then
review exact commands and rollback. Validate all voters, quarantine, exclusive
.103 polling, cached timestamps/unknowns, signed/replay/write rejection and
NATS outage behavior. Real failover needs an additionally eligible node; with
only .103 eligible, its loss correctly leaves no owner.

Rollback: stop/drain aquarium on all affected nodes, preserve vote files/terms,
remove only aquarium ACLs with full validation/reload, disable its unit and
restore only its own backed-up files if needed. Device state and Xiaomi
schedules are never changed, so no device rollback is required. Freshly added
venv/wheels can be removed after proving nothing references them. No blanket
`/var/lib` cleanup, NATS config restore or unrelated service restart.
