# Native HA HTTPS

HTTPS is an opt-in deployment, absent from `site.yml`. Its default phase is
read-only `preflight`. Every modifying phase also requires
`desk_https_apply_approved: true` after separate production approval. Nothing in
this guide establishes live certificate readiness or authorizes a rollout.

## Routing and trust

The shared HAProxy composer suppresses access logs only for successful (HTTP 200)
trusted mesh GET checks of the exact `/__desk_https_health` path on the three
local HTTP frontends. Failed checks retain existing logging; client polling has the separate policy below. On HAProxy 2.6, cluster sets `http-request set-log-level silent` immediately
before its fixed local 200 reply; NTFY/HA use `http-response set-log-level silent`
only after backend status 200. Do not use `http-after-response set-log-level`,
which is unavailable on 2.6. The TCP TLS passthrough frontend cannot inspect HTTP
paths and retains its logs; NTFY's existing `no log` policy is unchanged. Logrotate is not managed
by this repository.

On the management HTTP frontend (VIP :80 and the cluster Caddy Unix upstream
used by :443), only GET requests to the exact paths `/api/cluster/panel`,
`/api/cluster/status` and `/monitor/api/realtime` suppress access logs when the
backend returns HTTP 200–299. Query strings do not change that path match.
The request records a transaction flag before backend path rewrites; the
`http-response set-log-level silent` rule checks that flag and `status 200:299`.
Both the full ingress template and incremental composer emit the policy inside
existing UI/monitoring markers; routing, ACLs and `ui_guard` remain unchanged.
Operations, POST/PUT/DELETE/HEAD, near-match paths, 3xx/4xx/5xx and failures before
response headers (connection refusal, empty responses, header timeout and
`<NOSRV>`) retain their logs. These actions use HAProxy 2.6 syntax; do not replace
them with an unsupported `http-after-response` action.

Suppression happens on receipt of 2xx headers, before the body completes. A
subsequent client abort, truncated body or body timeout can therefore also be
silent; the policy cannot guarantee logging those late errors. The encrypted
TCP frontend keeps its connection logs. To revert only polling suppression,
restore the preceding composer/template, recompose the full HTTP configuration,
validate it together with MQTT and reload one node at a time; keep the existing
mesh health policy.

The existing management VIP `192.168.1.186:443` runs HAProxy TCP passthrough to
three native ARM64 Caddy instances on `10.10.10.11–13:8443`. Each of the four
SNI names has its own three-member backend with trusted-certificate, hostname
and SNI health checks. The three legacy hostnames require HTTP 200 through Caddy and their
local Unix sockets; herdr and Jira use Caddy-only synthetic health. Cluster ingress health ends at the HAProxy frontend and is
independent of Dashboard state; NTFY and HA also require their existing application
readiness. A live TLS listener
alone cannot keep a node UP. Data and health checks send PROXY v2; `check-ssl` applies
only to probes, never a second TLS layer on client traffic. Keepalived election,
MQTT, HTTP listeners, NTFY base URL and existing client settings are unchanged.

Caddy's standard PROXY listener accepts both protocol versions. The small
`desk_proxy_v2` listener guard requires a v2 preamble, followed by the standard
parser's exact three-peer allowlist and TLS. Missing/v1 headers, malformed
commands and untrusted peers fail before serving requests. Header deadlines
remain owned by the standard parser, including incomplete v2 payloads.

Routing inspection must run on every node before activation. For the three legacy hostnames, the selected
upstream is a local HAProxy Unix listener, rather than a mesh-sourced connection
to the management VIP. Owner/standby routes differ, and the existing HTTP source
ACLs correctly reject mesh sources. The local listeners avoid dependence on
asymmetric LAN/mesh return routing or `rp_filter` changes. No source ACL is widened.

Each Unix socket is owned by `desk-caddy`, mode `0600`, and uses `accept-proxy`
on the **same existing HAProxy frontend**. Caddy sends PROXY v2 with the original
client address, so the existing `src` ACL still decides access. Forwarding
headers are scrubbed/rebuilt; the existing TCP HTTP binds do not accept PROXY.
The private second ntfy hop preserves HTTPS client identity only from known
cluster peers with the sanitized HTTPS envelope. Legacy HTTP keeps its existing
ntfy identity/rate-limit boundary.

`GET /__desk_https_health` is reserved for health checks. Caddy rejects this path
for public client addresses, ignoring spoofed forwarding headers. Only a v2
peer-address request on the permissioned Unix listener receives cluster ingress
health directly from HAProxy, without changing its source or calling Dashboard.
NTFY and HA retain their existing readiness paths (`/ready` and
`/api/desk_cluster/ready`) and probe-only loopback source. Other requests retain
their original source and all client ACLs.
Two failed checks withdraw that hostname's node; two successful checks restore it.

| Host | Existing client paths retained | Local frontend |
| --- | --- | --- |
| `cluster.huynm.dev` | `/`, exact `/api/cluster/status`, `/api/cluster/panel`, node operation endpoints | Settings `:80` routing via `desk-https-cluster.sock` |
| same | `/xiaozhi/`, Settings aliases, `/xiaozhi/ota/` bootstrap exemption | same |
| same | `/dns/` assets and certified `/dns/control/*` API, cookie/redirect rewrites | same |
| same | `/monitor/` assets/API/realtime SSE, sticky hub selection | same |
| same | `/vpn/` assets and permitted `/vpn/api/*` | same |
| same | `/network/`, authenticated `/network/server/*`, `/network/desk/*`, SSE | same |
| `ntfy.cluster.huynm.dev` | `/`, `/static/*`, topic publish/read/auth, `/json`, `/sse`, `/ws`, permitted account/admin APIs | `:2586` routing via `desk-https-ntfy.sock` |
| `ha.cluster.huynm.dev` | native root/auth/assets/dashboards, `/api/websocket`, `desk_cluster/*` WS commands | local `:8123` via `desk-https-ha.sock` |
| same | `/webrtc/*`, signed `/api/webrtc/ws`, session-protected `/api/webrtc/hls/*` | same |
| same | recording/thumbnail/session APIs and capability-scoped `/desk-camera-media/v1/*` | same |

There is no direct HTTPS route to core/gateway diagnostics, NATS monitoring,
go2rtc/relay APIs, private camera `:20226`, DNS sync/private transport, Beszel
config/peer ports, VPN native/peer APIs or HA agents. The existing denial of
`/internal/` remains, with edge denial of internal peer/sync/observe/local/native
namespaces. Public UI APIs such as `/dns/control/*` and `/network/server/*` remain
available through their existing validation boundaries. WebRTC media LAN/VPN
transport is unchanged; MSE/signaling and browser HTTP assets traverse HA.

## Herdr on the LAN PC

`https://herdr.huynm.dev` follows VIP `192.168.1.186:443` through cluster
Caddy to ordinary HTTP `192.168.1.168:7317`. This separate route sends no
upstream PROXY preamble. Upstream connection establishment is limited to 5s, without read or response timeouts on WebSocket terminals. Caddy uses the inbound PROXY-derived address to admit
only LAN `192.168.1.0/24` and WireGuard `10.77.0.0/24` application clients (others receive 403), scrubs identity
headers, and supplies the HTTPS forwarding envelope. Keep the PC's pairing/token authentication.
No PC firewall change is needed if its existing LAN rule permits the actual node
sources; otherwise review only those sources on TCP 7317 separately.

The reserved health path returns 200 locally only for trusted mesh identities,
including PROXY LOCAL; client identities receive 404. It does not call the PC.
PC failure can return 502 for herdr while all fifteen TLS health members stay UP.
The role's verification gate deliberately requires only the nine legacy members;
Keepalived readiness does not depend on herdr or PC uptime. HTTP upgrade supports
WebSocket transport; real Ovis origin/cookie/authenticated WSS and reconnect,
PWA/service worker and push remain live acceptance checks.

Add exactly one **manually owned** certified AdGuard UI rewrite,
`herdr.huynm.dev → 192.168.1.186`, last, after trusted TLS and application checks
using an authorized client's temporary hostname mapping. The `dns` phase and
ownership journal continue managing only the three legacy names. Confirm no
pre-existing herdr record or journal ownership before rollout; investigate any
collision rather than infer ownership. DNS-01 does not need public A/AAAA or
inbound public web ports. The hostname becomes public in certificate transparency;
the existing Cloudflare DNS-edit token remains zone-scoped.

For an existing installation, approve baseline inspection first, then Caddy and
ingress separately. Do not use `--limit`: preflight requires the complete cluster.
Use `--step` for each modifying phase, with explicit order
**deskb1x → deskb2x → deskb3x**. Before each Caddy activation, validate the candidate
in the service environment and require the other six legacy members UP. After
each restart, require all nine legacy members UP across every HAProxy and trusted
herdr TLS/mesh health on that node before advancing. `serial: 1` does not enforce
these manual recovery gates. Activation restarts Caddy and interrupts existing
sessions on that node, including old sites. HAProxy's one-hour inactivity limit
still applies to WebSockets. Before each ingress reload, validate full HTTP+MQTT;
then require all nine legacy and three herdr members UP. Validate trusted TLS and
actual application/WSS through the VIP before publishing the manual rewrite.

For **herdr-only rollback**, remove only its manual rewrite through certified UI
(or restore its captured prior state), then remove its SNI/backend fragment through
the full composer with HTTP+MQTT validation and serial reload. Remove only its
Caddy site with serial validation/restarts and legacy recovery gates; revert names
in defaults/preflight together and retain certificates. Keep the explicit legacy
verify selector. Never use whole-role `rollback`, `--remove-https`, or DNS-helper
rollback for one hostname. The manual rewrite creates no journal entry. If prior
ownership exists, reconcile and clean that exact record first, then atomically
remove only its journal row; do not invalidate the journal by narrowing names first.

## Remote sing-box phone profiles

Manage Android and iOS profiles at [sing-box over HTTPS](https://cluster.huynm.dev/singbox/)
or [sing-box over the LAN VIP](http://192.168.1.186/singbox/). The dashboard opens
sing-box on the same address and scheme. Save shared home domains, Wi-Fi SSIDs,
company domains and Mac SSH settings there. Leave the password and host key
blank to keep their saved values. Each enabled device uses its own existing
wg-easy peer and gets a separate `/sb/<token>/profile.json` URL on the current
origin. Use the HTTPS page when copying a permanent Remote URL. HTTP sends
the token in plaintext, and an outside Wi-Fi network using `192.168.1.x`
can make the private IP unreachable.

Select **Copy URL** and use it as the Remote profile URL in SFA on Android or
SFI on iOS. Import on home Wi-Fi, then select **Update** after saving settings.
After rotating a token, replace the Remote URL on that device before updating.
The URL grants access to a profile from the home LAN or WireGuard network.
Keep the URL private.

HAProxy checks the connection source for direct HTTP and receives the same
source from Caddy over a private PROXY v2 Unix socket for HTTPS. Both paths
allow `192.168.1.0/24` and `10.77.0.0/24`. The WireGuard owner can also
translate traffic to its LAN node address when sending it to the VIP.
Out-of-network requests, invalid tokens and disabled profiles get HTTP 404.
Profile downloads and settings responses use `Cache-Control: no-store`.
Caddy and HAProxy skip access logging for download URLs. HAProxy also omits
the unparsed request line from HTTP parser error logs. The service fetches
client configuration with read-only wg-easy requests and keeps the private
key and PSK out of the sing-box journal.

The three nodes share encrypted settings through the configuration journal.
Two nodes must be reachable to publish settings or confirm the latest profile.
On save, each enabled profile is rendered and validated with sing-box 1.14.9
before the change can take effect. Downloads also retrieve and check the current
WireGuard client configuration. The private peer listener uses TCP 51856 on
cluster addresses. HAProxy balances the web service across all three nodes
on mesh TCP 51857. It checks `/internal/ready` on that listener, and client
ingress blocks `/internal` and its subpaths. Migration uses the service's
local Unix socket.

### One-time installation and migration

Install against the complete ingress inventory with HTTPS and the native VPN UI
already running. The single-purpose playbook installs the service in sorted
order `deskb1x` → `deskb2x` → `deskb3x` and confirms migration. It activates
HAProxy in the same order, requiring all three sing-box backends UP and the
existing HTTPS checks to pass on each node. Once all three HAProxy instances
have the route, it switches HTTPS to the shared route by reloading Caddy in
the same order. Install the relative link with the dashboard UI playbook.

The initial migration reads the ignored v1 inputs
`secret/singbox-phone.yml` and `secret/singbox-phone/phone.json.j2`. Keep
both private with mode `0600`. The service finds the Fold6 peer from the
legacy profile's address and compares the new profile against the legacy
profile with credentials masked. Add the iPhone from the UI after migration
and select its existing wg-easy peer. Retain the private controller bundle at
`secret/singbox-service/` (mode `0700`) for reinstalls. It contains the
cluster's encryption and TLS identity. Back it up securely with the encrypted
journal. Once the migration has converged, the encrypted `seed.enc` in that
bundle can be removed.

Run these from the repository root after authorizing the rollout.

```sh
ansible-playbook -i inventory.ini playbooks/https/singbox-phone.yml --syntax-check
ansible-playbook -i inventory.ini playbooks/https/singbox-phone.yml --step
ansible-playbook -i inventory.ini playbooks/dashboard/dashboard-ui.yml --step
```

Verify the dashboard link and the `/singbox` redirect over HTTP and HTTPS.
Check that the settings page generates a Remote URL on the current origin
and that each URL serves JSON from the home LAN. Verify both phone imports
on home Wi-Fi and updates over the home VPN. A wrong token, a profile request
from outside LAN/VPN and a client request to `/internal/ready` should each get
HTTP 404. Use a URL read from a silent prompt if checking with curl.

```bash
read -rs -p 'Remote URL: ' profile_url; printf '\n'
printf 'url = "%s"\n' "$profile_url" |
  curl --noproxy '*' --config - -fs -w '%{stderr}HTTP %{http_code}\n' | jq 'keys'
unset profile_url
```

### Route rollback

Each changed HAProxy node prints its pre-change HTTP configuration backup under
`/var/tmp/desk-singbox-routes-*/haproxy.cfg`. Caddy saves its previous file with
Ansible's timestamped backup. Each phase restores the failing node on reload
or verification failure. If earlier nodes advanced, restore Caddy first so
HTTPS again uses the local sing-box socket. Then restore HAProxy on the nodes
that advanced, validating each saved HTTP configuration with the node's current
MQTT configuration before reloading. Work serially and recheck the existing
HTTPS paths between nodes. Restore the previous dashboard UI if its deployment
also advanced. Keep the sing-box service and encrypted journal in place so
existing Remote URLs and saved settings remain usable over HTTPS.

## Build and certificate lifecycle

The checked-in Go module and checksums pin Caddy `2.11.7`, Cloudflare module
`0.2.4`, and Go `1.26.9`. A direct Go main imports the standard Caddy modules,
Cloudflare and the v2 guard; no additional build wrapper or runtime service is
needed. On Linux, export `DESK_BUILD_ROOT=/tmp/desk-build`, create that directory, and pass `-e desk_build_root="$DESK_BUILD_ROOT"` to Ansible. Build on the controller:

```sh
scripts/build-caddy.sh "${DESK_BUILD_ROOT:-/private/tmp}/desk-caddy-package"
```

The package contains `caddy`, `manifest.json` with SHA-256, and `build.txt`.
Ansible verifies the controller artifact before replacement and checks ARM64 ELF,
hash and required modules again on the node. It never runs a remote source build.

Provide an ignored `secret/desk-https/cloudflare.env`, one unquoted line:
`CLOUDFLARE_API_TOKEN=<scoped token>`. The format guard accepts legacy 40-character
tokens and the 53-character `cfut_`/`cfat_` formats (prefix, 40-character payload,
8-character checksum). It rejects `cfk_` Global API Keys, malformed lengths,
quoted values and extra assignments. This is a structural check; Cloudflare
verifies validity and active status through its read-only token verification API.
See [Cloudflare token formats](https://developers.cloudflare.com/fundamentals/api/get-started/token-formats/).
Use only zone read and DNS edit
permissions for the relevant zone, never a global API key or cloudflared account
credential. Provisioning/rotation requires separate approval. Token operations
are `no_log`/`diff: false`; malformed input is rejected before Caddy can echo it.

The unit runs as `desk-caddy`, without privileged-port capability. Persistent
storage is `/var/lib/desk-caddy` (`0700`, `XDG_DATA_HOME`), independently on each
node. Keep the entire directory, including ACME accounts and keys, across
restarts, upgrades and rollback. Caddy owns issuance/renewal; no cron, shared
storage, Redis, Consul or new leader is introduced. Config autosave is disabled;
admin is bound only to `127.0.0.1:20219`.

Only DNS-01 is enabled, using explicit public propagation resolvers. Initial
installation is serial. Renewals remain independent, so serial Ansible is not a
renewal lock: the pinned provider's concurrent TXT append/exact-value cleanup is
tested with three independent providers and overlapping TXT content. Failed
renewal must retain the previous certificate; do not delete storage or force
production renewals to test it. Real CA issuance/renewal and token scope remain
live acceptance checks after approval.

## Jira on the LAN PC

`https://jira.huynm.dev` follows VIP `192.168.1.186:443` through its own SNI
backend and Caddy site to ordinary HTTP `192.168.1.174:5173`. Like Herdr, it
admits LAN `192.168.1.0/24` and WireGuard `10.77.0.0/24` clients, removes
`Forwarded`, `CF-Connecting-IP`, `True-Client-IP` and `X-Real-IP`, and sends no
upstream PROXY preamble. Its HTTP transport has only `dial_timeout 5s`;
WebSocket upgrades, including Vite HMR, use Caddy's normal proxy support.
Keep application authentication. Allow Host `jira.huynm.dev` in the app
(Vite: `server.allowedHosts: ['jira.huynm.dev']`) and reserve DHCP address
`192.168.1.174`. Verify authenticated application behavior and HMR over HTTPS
before changing DNS; the offline echo fixture does not validate the actual app.

The mesh-only `/__desk_https_health` response is independent of the PC; ordinary
LAN/WG clients receive 404 there, and outside application clients receive 403.
There are five SNI backends and fifteen checked TLS members. The verification
gate still requires exactly the nine legacy members; neither PC controls VIP
readiness. A stopped Jira app can return 502 while its three TLS members stay UP.

The shared `certificate` snippet requests exact-host certificates through
production ACME DNS-01 using the Cloudflare provider and
`CLOUDFLARE_API_TOKEN`; this is not a wildcard certificate. Adding the Caddy
site adds Jira to automatic issuance on each node. Deployment needs the existing
ACME email/package inputs and valid token provisioning; issuance can publish
DNS TXT challenges and exposes the hostname in certificate transparency.
Preserve each node's `/var/lib/desk-caddy` and wait for a trusted Jira chain/SNI
before continuing. A successful restart alone does not establish certificate
readiness. DNS-01 needs no AdGuard rewrite or public A/AAAA record.

After approved serial Caddy then ingress rollout and pre-DNS HTTPS/application
checks, add the manually owned AdGuard UI rewrite
`jira.huynm.dev → 192.168.1.186` **last**. Check for an existing record or ownership
collision first. The DNS helper and journal retain only the three legacy names.
To undo the manual DNS exposure, remove only this Jira rewrite; do not run the
whole-role rollback or `--remove-https`. Removing deployed Jira configuration is
a separate reviewed change. Stock HTTPS preflight requires all three inventory
hosts and its mutation play uses sorted order (b1, b2, b3); a reverse canary
(b3, b2, b1) needs a reviewed stepping plan or order override/wrapper before execution.

## Ordered deployment after approval

Use one reviewed public vars file for the ACME email/package paths and phase
options; keep the token in the ignored file. Do not persist approval in shared
inventory. Run from the repository root with the normal inventory/Vault setup.

1. `ansible-playbook -i inventory.ini playbooks/https/caddy.yml` performs read-only
   preflight on all three nodes: VIP ownership/snapshot, source routes,
   `rp_filter`, legacy source-ACL responses and HTTP/MQTT service composition.
2. Select `desk_https_phase=caddy`, with explicit approval and ACME email. Install
   the pinned native services serially. Wait for trusted certificates on every
   node/name; process start alone is not certificate readiness.
3. Select `compatibility`. Its whole-cluster TLS/negative-PROXY gate runs before
   mutation. It installs permissioned local listeners, existing origin boundary
   fixes, origin-aware navigation and the cached patched Beszel UI serially,
   without exposing public `:443`.
4. Finish the HA panel asset update through the existing stopped-Core component
   activation/checkpoint workflow. Compatibility stages `panel.js`; it does not
   hot-patch or restart Core. Retain existing HA configuration, authentication,
   camera authorities and checkpoints.
5. Select `ingress`. Before changing the first HAProxy, all nodes must pass the
   complete Caddy-to-local-backend matrix, valid data/health v2 headers, rejected
   missing/v1/untrusted headers, and spoofed-forwarding-header source-ACL tests.
   Then install `:443` serially, validate HTTP+MQTT together and gracefully reload.
6. Select `dns`. Public TLS/data is checked using SNI against the VIP before DNS
   edits. Only the named coordinator adds the three exact private rewrites through
   the existing certified policy API. It waits for idle/all-three readback;
   HTTP 202 is pending. Conflicts stop without replacing live UI policy.
7. Select `verify` and complete browser/media/failover acceptance below.
8. Optional client migration is a separate decision. Do not redirect HTTP or
   enable HSTS during the initial deployment.

For a modifying phase, supply both the selected phase and
`desk_https_apply_approved=true` only after that phase is approved. The preflight
play is non-serial; every modifying play is `serial: 1`, `any_errors_fatal: true`.
Rollback uses separate reachability discovery instead of requiring full-cluster
deployment preflight. Its discovery tolerates unreachable nodes; approval remains
mandatory and the serial mutation play still stops on a local failure.

## Compatibility, acceptance and rollback

Dashboard links switch to the HA/NTFY HTTPS names only on the cluster HTTPS
origin. HA's maintenance link follows the same rule after its normal component
activation. Beszel's generated browser agent URL follows the HTTPS origin and
`/monitor/` without changing existing agents. Node-control and NetAlertX accept
the exact HTTPS origin with verified Host/scheme, retaining HTTP-origin behavior
and mutation confirmation/quorum rules. Do not remove Origin or enable broad CORS.

Legacy NTFY `base-url`, HA `internal_url`, Pi panel URL, report/canonical server
URLs and server-to-server HTTP calls remain unchanged. Check browser requests,
redirects, cookies, generated links and OAuth callbacks explicitly; do not apply
blanket response-body rewrites or treat every server-side HTTP URL as mixed content.

Acceptance after approval includes:

- Trusted chain, SAN/SNI and expiry for all fifteen node/name combinations, including
  v2 address/LOCAL health header forms; all fifteen HAProxy servers UP (the automatic gate checks nine legacy members).
- Every inventory path above, static assets, navigation, account/admin mutation,
  DNS policy readback, NetAlertX settings/scan, and node-operation prepare with no
  actual reboot. Reject foreign Origin, wrong Host and missing confirmation.
- NTFY JSON/SSE/WS, Beszel SSE, HA WS, WebRTC/HLS, camera thumbnails, recording
  Range requests and media touch/close. No mixed content or silent downgrade.
- LAN/VPN permissions exactly match existing ACLs; forged forwarding headers do
  not make an outside client trusted. No private API/port becomes reachable.
- Under separately approved failure injection, stop one Caddy and verify new
  requests use two survivors, then restore it. Fail the VIP owner and verify new
  HTTPS connections/reconnects, plus unchanged HTTP/MQTT/NTFY behavior. Existing
  WebSocket/TCP sessions are not promised seamless migration.
- Rerun each phase and the ordinary ingress/monitoring/UI/VPN/network/NTFY/HA
  composers. No duplicate HTTPS/socket block, unnecessary restart, new cert or
  policy write. Full ingress reruns retain VPN and exact panel routes as well.

Rollback is separately approved `desk_https_phase=rollback`: on reachable nodes,
remove only the marked HTTPS/socket rules and verified deployment-owned DNS records, validate
HTTP+MQTT together, then reload serially. Matching pre-existing rewrites are never
claimed. A conflicting later UI edit leaves DNS cleanup pending.
DNS cleanup is attempted once by the first reachable node. If that node lacks
the original ownership journal (including when deskb1x is down), the journal is
invalid, policy cannot be certified, or a UI conflict exists, DNS is retained and
reported `pending`; local ingress rollback continues. Never infer ownership from
a matching live record. Recover the original journal/node and rerun cleanup.
Unreachable nodes are also reported pending and must be rolled back after recovery.
The journal fsyncs ownership before the write, so an interrupted policy request
can be reconciled. Do not restore an old global AdGuard config, touch Keepalived,
delete cert storage or roll back unrelated changes. Caddy may remain running on
its private, v2-only listener while certificates continue renewing.

The HTTP composer restores its previous candidate on reload failure. Caddy
activation restores replaced inputs/service state if systemd activation fails.
Always investigate the original error before retrying; do not bypass preflight.

## Focused offline checks

Use a Python environment with the repository's existing Ansible/Jinja/YAML test
dependencies. The native binary is only a local test build; production packaging
always targets Linux ARM64.

```sh
cd roles/desk_https/caddy
go test -mod=readonly ./...
go build -mod=readonly -o "${DESK_BUILD_ROOT:-/private/tmp}/desk-caddy-test" ./cmd/desk-caddy
cd ../../..
CADDY_BIN="${DESK_BUILD_ROOT:-/private/tmp}/desk-caddy-test" HAPROXY_BIN=/path/to/native/ssl-enabled/haproxy python3 -m unittest discover -s roles/desk_https/tests -v
node roles/desk_https/tests/test_links.js
ansible-playbook -i inventory.ini playbooks/https/caddy.yml --syntax-check
git diff --check
```

TLS/transport tests use temporary loopback/Unix sockets and generated local
certificates, never production or public DNS. The Caddy adapter is exercised with
a synthetic token. The health fixture uses three real Caddys and local HAProxy
processes; Dashboard 503 must leave cluster ingress UP while other UI paths work.
Stopping one local proxy must withdraw its three legacy members while TLS
still works and herdr/Jira remain UP; restarting restores the legacy members. The
separate loopback PC fixtures test plain HTTP, failure isolation/recovery and
WebSocket upgrade/echo/reconnect; transport fixtures verify source/header gates. The rollback
fixture executes the play logic with command actions replaced, testing loss of
deskb2x and deskb1x without performing system/DNS writes. Existing monitoring, NTFY ingress, dashboard, UI, node-control,
HA proxy and playbook-layout regression tests remain applicable.

The device UI `http://192.168.1.128:8080/` remains an explicit blocker: no device
hostname or device proxy is added. Detailed Xiaozhi Settings API/WS/callback source
lives in the separately pinned server checkout; its complete browser compatibility
also requires verification against that exact deployed revision.

### Health-check cadence

Each SNI backend uses verified TLS/HTTP checks every 5 seconds, with 2-second
transition checks and 5-second down checks; fall/rise remain 2/2. Certificate,
PROXY v2 and local HTTP readiness checks remain required. Initial fault detection
can take 3 seconds longer than the former 2-second cadence; PC availability is
still excluded from the synthetic herdr/Jira health responses.
