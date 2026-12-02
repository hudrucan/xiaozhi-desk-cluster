# Owner-side Tapo status observations

The owner reader externalizes the pinned native integration's `getMost()` status batch.
The three C222 cameras retain their existing native Tapo Control entities, unique
IDs, platform mapping, dashboards and command clients. It does not implement
Core-independent commands or remove the vendor SDK from Core.

## Boundary

`observation_contract.py` pins the legacy-camera batch in pytapo 3.4.26: 87 read
requests, 82 result methods. The owner returns the same bounded result shape to
the existing native `getCamData()` mapper. The adapter also preserves getMost's
local `basicInfo` and preset-cache updates. Vendor integration source is untouched.

The existing warm media process hosts a separate read-only client per locally
owned camera. There is one status read lane at most per camera (three per node),
independent of other cameras and the media admission lock: a slow login or long
recording download must not freeze another camera's status.
Standby processes do not log in. Normal autonomous polling runs every 30 seconds,
including when Core is absent. No new service, listener or election is added.

Every camera request is checked against the explicit read request/parameter
allowlist before SDK transport. Unknown methods, media-handle allocation and
writes are rejected, including pytapo's implicit `setCruise(False)` fallback on a
read error. Only the audited legacy transport is allowed; HTTP connect/read
windows are one second. Initial construction/authentication has a separate
20-second cooperative budget, allowing an aggregate 15-second login while the
same owner generation renews its permit. The subsequent status read has its own
six-second budget. This does not extend the permit: every HTTP request and result
still requires the same generation and at least three seconds of remaining permit.
The SDK application session stays cached only within that generation; it is
closed on generation change, error or shutdown. Shutdown also fences a constructor
that has not finished yet. These are cooperative SDK checks, not thread killing
or a guarantee that an unresponsive third-party call finishes at a hard deadline.
An already-running synchronous HTTP call drains; its result is discarded after
revocation. Existing lease/quorum timing is unchanged.

Snapshots carry workload, owner generation, a random snapshot ID, channel IDs and
observation time. JSON size is capped at 32 KiB, with shape/depth/item limits and
private-field rejection. No SDK object, token, media handle or credential is
exported. Snapshots travel through existing root Unix IPC and signed NATS;
metadata requests are capped at four and never await camera I/O on the lease
subscription callback.

An early bootstrap adapter replaces only selected cameras' SDK `getMost()`.
Core asks the unique ready owner for a snapshot no older than two seconds; a
cache miss wakes a coalesced owner read and returns `pending` immediately. Core
waits in its SDK executor for at most a two-second metadata window, with each
bridge socket timeout limited to the remaining window and a three-second
per-client failure backoff. Cold login stays in the owner lane and can finish
between native setup retries; Core does not wait through the full login. The
wait/backoff locks are per SDK client, not shared across camera entries. Explicit native
refresh after a command requires a different snapshot. A stale, unavailable or
mismatched observation raises an error, without falling back to a camera read in
Core or pretending the SD card is absent. This avoids an extra 30-second cache
cycle on top of native polling.

Camera errors have their own bounded retry backoff; repeated Core requests cannot
bypass it. Owner-generation changes invalidate clients and cached results.

## Remaining Core dependencies

Native SDK construction/authentication, startup discovery/capability probes,
ancillary integration reads and unselected command/action methods remain in Core.
Native entity state publication and automation execution still require Core.
The owner polling service continues through a Core outage. HA automations and
new native command admission still require Core.

Bed and Guess retain owner-side SD recording authority and independent browser
media delivery. Makeup remains live-only. Status polling never allocates a media
handle. Guess has a separate [owner command contract](CAMERA_COMMANDS.md) with
identity/deduplication, ambiguous-timeout handling and generation fencing.
Bed/Makeup commands retain their native Core path.

## Deployment and recovery

The additive role installs inactive observation support. Explicit selection lives
in `/etc/desk-camera/recording-policy/observations.json` (warm reader) and
`/etc/desk-camera/observation-core-policy.json` (Core source policy). The latter is
copied into `.storage/desk_camera_observation_authority` by the stopped-Core hook,
then included in the ordinary certified checkpoint.

`playbooks/camera/camera-observations.yml --tags workers` installs one controller/worker at a time,
waits for voters and warm readiness, enables read-only shadow observations, and
validates all cameras from each node. During this short validation stage both
Core and the shadow reader can poll. `--tags core` first revalidates observations,
loads the bridge on standby agents, then cleanly certifies current configuration
and hands off Core. Current local configuration saves are preserved in that
checkpoint. Protected services and DNS policy are checked across each stage.

A controller restart revokes direct viewer capabilities: run maintenance with
idle media. Rollback first removes Core observation selection through a clean
certified restart, while the compatible owner reader remains available. Only
then disable warm observation policy and revert worker sources. Do not remove an
adapter still selected by a certified Core policy.

## Failure isolation and login diagnosis

The owned card catches child WebRTC setup/update exceptions locally, displays a
retrying message for that camera and retries mounting every five seconds. A failed
child cannot throw through Lovelace's shared `hass` assignment to sibling cards.
The SD metadata endpoint also returns unknown for a malformed camera runtime
without discarding healthy cameras' card states. WebRTC signalling HTTP101 alone
does not prove decoded video; the observation lane fix and these error boundaries
do not establish the cause of an earlier whole-page incident without console and
media evidence.

Pinned pytapo performs secure-mode discovery, challenge/proof authentication and
possible transport/login retries before its initial basic-info result. Hash
selection itself is local computation; elapsed login time does not identify which
step was slow. Diagnose with redacted per-step durations and status/error codes
only, on the active owner, comparing camera firmware/transport and session reuse.
Never capture credentials, request/response bodies, nonce/token values or enable
concurrent diagnostic camera clients on standbys.
