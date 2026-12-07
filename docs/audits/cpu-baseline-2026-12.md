# Desk Cluster CPU baseline · 2026-12-06

The first change worth testing is to avoid starting both five-second peer-ARP services on standby. The two short-lived cgroups together captured **18.6–19.4% of one core per node** across five minutes (4.7–4.9 points of a four-core host). Meanwhile Smart Devices, main HAProxy, Camera and Network set most of the steady application floor. Owner workloads make b2/b3 spikes larger.

## Five-minute baseline

Local time UTC+07. The clean window ran **17:27:39–17:32:39**, with 150 consecutive 2 s intervals per node. User reference while Xiaozhi was Off was 27–28% average, 23–27% median, 47–61% max and roughly 10% of intervals ≥40%. The following is an independent window. Busy is user + nice + system + IRQ + softirq + steal divided by the sum including idle and iowait, excluding guest accounts already in user/nice. Four logical CPU slots per node.

| Node | Mean | Median | p95 | Max | Intervals ≥40% | Collector scope / one core | Approx. mean without collector scope |
|---|---:|---:|---:|---:|---:|---:|---:|
| deskb1x | 24.32% | 20.72% | 37.61% | 44.63% | 4.00% | 3.05% | 23.56% |
| deskb2x | 27.69% | 27.27% | 42.78% | 57.18% | 8.00% | 3.11% | 26.91% |
| deskb3x | 28.41% | 25.19% | 46.38% | 55.00% | 12.67% | 3.12% | 27.63% |

The Off marker was present at both ends. Core, worker, MQTT gateway and runtime-apply were inactive on each node during the metadata check. Control Plane stayed active on all three. NetAlertX was active on b2 and warm on b1/b3. HA Core ran on b3. All three ran a thumbnail and three go2rtc scopes. The first, process-heavy sampler consumed ~25–27% of a core by itself and overlapped other SSH activity. Its raw host CPU is unsuitable as the baseline.

### Spike attribution

Largest busy interval per node in the clean run, with the heaviest observed service or container cgroups. CPU in the last column is percent of **one** core. A unit that starts and exits within a window can be absent from this list.

| Node | Window end | Host busy | Largest sampled cgroups |
|---|---|---:|---|
| b1 | 17:31:23 | 44.6% | xiaozhi-control-plane.service 28.1%, desk-smart-devices.service 7.9%, haproxy.service 7.8%, desk-caddy.service 4.7% |
| b2 | 17:31:19 | 57.2% | desk-netalertx 44.3%, xiaozhi-control-plane.service 24.3%, desk-smart-devices.service 6.5%, desk-network.service 5.8% |
| b3 | 17:32:13 | 55.0% | xiaozhi-control-plane.service 23.6%, desk-camera.service 7.8%, desk-smart-devices.service 6.6%, haproxy.service 5.7% |

Root cgroup averaged 94.07/107.68/109.61% of one core (b1/b2/b3). system.slice averaged 65.98/64.76/71.76%, including short-lived work. desk-dns.slice averaged 12.53/14.22/13.59%, including DNS peer ARP. NATS was 4.28/3.03/1.13% and journald 0.07/0.07/0.08%. Linux created 27.3/28.3/27.6 tasks/s on average (threads and children as well as process starts). CPU outside named service rows includes transient children that disappear, SSH/OS units and kernel work. Parent slices retain short-lived descendants and must not be added to their children. Similar wall-time spikes can have different contributors. The audit does not attribute all remaining CPU to specific calls.

## Inventory and CPU by service

Inventory covers the 34/34/35 running cluster or DeskBox services, two active-exited units, six custom timers and five/five/six running containers. HAProxy, Keepalived and NATS are included because their deployment config is cluster-specific. Each cell is **delta CPU-seconds · mean/max percentage of one core** over the clean 300 s window. A dash in a node column means absent. A dash in quota means no CPUQuota. S denotes a shared ancestor cap, confirmed from live cpu.max. Parent quota and descendant quota apply together. Display rounding can make a small nonzero delta appear zero.

| Unit / container | Quota % of one core | b1 CPU-s · avg/peak | b2 CPU-s · avg/peak | b3 CPU-s · avg/peak | Work and cadence |
|---|---:|---:|---:|---:|---|
| desk-smart-devices.service | 40 | 20.89 · 6.96/9.5 | 23.11 · 7.70/34.5 | 22.07 · 7.36/32.4 | 6 devices. Owner polls device every 5 s, HMAC/JSON NATS status and leases every 2 s owner / 5 s standby, fleet batch every 2 s, local HTTP CPU sample 1.5 s, metadata 1 s, cloud scheduling loop 1 s and fetch around 600 s per owner. No recurring CLI. [service.py](../../roles/desk_smart_devices/files/service.py#L119-L152) |
| desk-camera.service | 40 | 15.07 · 5.02/7.0 | 15.39 · 5.13/7.4 | 23.33 · 7.78/14.0 | Three workloads share NATS connection and peer status cache. Reconcile 2 s when locally active / 5 s idle, shortened for deadlines. Reads dashboard + bounded state/permit files. Podman inspection is playback setup work, not a periodic fork. [controller.py](../../roles/desk_camera/files/controller.py#L163-L202) |
| desk-camera-relay.service | — | 6.66 · 2.22/3.4 | 6.71 · 2.24/3.3 | 12.27 · 4.09/5.1 | Runtime reads local permit JSON about every 250 ms per camera, 100 ms around fencing. Starts/stops go2rtc on activation/generation changes. [runtime.py](../../roles/desk_camera/files/runtime.py#L25-L70) |
| desk-camera-thumbnails.service | 60 | 1.06 · 0.35/1.2 | 1.08 · 0.36/1.3 | 1.09 · 0.36/1.4 | Podman launcher/conmon for the separate scope below. Container worker scans pending jobs at 250 ms while idle and starts ffmpeg on actual frame jobs. [thumbnail_worker.py](../../roles/desk_camera/files/thumbnail_worker.py#L84-L136) |
| desk-camera-proxy.service | 10 | 3.39 · 1.13/1.3 | 3.59 · 1.20/1.4 | 3.56 · 1.19/1.3 | HAProxy for camera owner/ready routing. Nine HTTP checks at 1 s per node, plus on-demand streams. [proxy.service](../../roles/desk_camera/files/proxy.service#L7-L11) |
| desk-network.service | — | 13.68 · 4.56/5.6 | 13.99 · 4.66/9.3 | 14.14 · 4.71/6.3 | Controller status/lease 2 s over pooled HTTPS, fence 500 ms, owner auth/API readiness around 3 s. Atomic status/permit. Container lifecycle uses Podman subprocesses. Checkpoint checks at 300 s run in separate slice. [ha.py](../../roles/desk_network/files/ha.py#L501-L596) |
| desk-network-scan.service | 25 | 0.11 · 0.04/0.3 | 0.53 · 0.18/3.2 | 1.14 · 0.38/5.7 | NATS/Unix socket service waiting for jobs. ARP scanner runs bounded subprocess when selected. Publishes scan status. [scan_service.py](../../roles/desk_network/files/scan_service.py#L79-L130) |
| desk-homeassistant.service | — | 7.62 · 2.54/3.2 | 7.78 · 2.59/3.2 | 12.14 · 4.05/11.8 | Signed NATS peer/lease loop 2 s, local telemetry, owner native health and recurring permit/public JSON, owner config digest 30 s, old-artifact cleanup 600 s. Systemctl for lifecycle operations. [agent.py](../../roles/desk_homeassistant/files/agent.py#L283-L325) |
| desk-homeassistant-core.service | — | — | — | 1.96 · 0.65/1.6 | Owner-only Python supervisor, permit/fence/readiness for separate Core OCI scope. Local wrapper CPU only in this row. [runtime.py](../../roles/desk_homeassistant/files/runtime.py) |
| xiaozhi-control-plane.service | — | 8.22 · 2.74/28.9 | 8.22 · 2.74/24.3 | 8.36 · 2.79/39.8 | All three run aiohttp APIs, NATS config hints, Drive reconciliation at the verified 45 s interval and soundbank/memory support. Voice state excludes it from stop mask. [xiaozhi-control-plane.service.j2](../../roles/xiaozhi_control_plane/templates/xiaozhi-control-plane.service.j2) |
| desk-node-control.service | 50 | 2.96 · 0.99/6.7 | 2.93 · 0.98/5.5 | 3.19 · 1.06/4.9 | Power monitor nominal 15 s, certified peer refresh, systemctl unit readback, 1 s transitional cadence. API operations on demand. [xiaozhi_power.py](../../roles/desk_node_control/files/xiaozhi_power.py#L371-L396) |
| desk-dashboard.service | 15 | 4.53 · 1.51/3.3 | 4.57 · 1.52/3.2 | 4.99 · 1.66/3.3 | Go local telemetry and peer aggregate every 5 s, proc/sysfs and local HTTP; slower config/DNS probes 30/15 s, additional paths on demand. [dashboard.go](../../roles/desk_dashboard/files/dashboard.go#L3484-L3509) |
| desk-caddy.service | — | 8.63 · 2.88/8.9 | 7.31 · 2.44/5.5 | 9.29 · 3.10/6.3 | TLS/HTTP event loop, reverse proxy and ACME lifecycle. Five vhosts receive aggregate steady 9 synthetic TLS checks/s across 3 Caddy nodes. No per-request shell. [ingress.cfg.j2](../../roles/desk_https/templates/ingress.cfg.j2#L14-L27) |
| haproxy.service | — | 19.63 · 6.54/9.4 | 15.27 · 5.09/7.7 | 15.39 · 5.13/8.2 | Main ingress plus MQTT live fragment, sockets and backend probes. See actual check rates below. [haproxy.service.conf.j2](../../roles/xiaozhi_mqtt_ingress/templates/haproxy.service.conf.j2) |
| keepalived.service | — | 2.80 · 0.93/1.2 | 2.80 · 0.93/1.3 | 2.85 · 0.95/1.3 | Cluster ingress VRRP advert 1 s; forks Go `desk-healthcheck ingress` every 2 s to read HAProxy Unix stats. [keepalived.conf.j2](../../roles/xiaozhi_ingress/templates/keepalived.conf.j2#L8-L27) |
| nats-server.service | — | 12.83 · 4.28/5.6 | 9.09 · 3.03/4.8 | 3.38 · 1.13/2.1 | Go event-driven broker, routing, request/reply and keepalives. Signed app messages are handled by clients; CPU here is broker transport. [nats-server.service.j2](../../roles/nats/templates/nats-server.service.j2) |
| beszel-agent.service | S25 | 0.32 · 0.11/1.6 | 12.07 · 4.02/25.1 | 0.54 · 0.18/5.5 | Beszel agent event-driven connections and native system sampling, shared 25% monitoring slice. Exact deployed sample period unverified. [beszel-agent.service.j2](../../roles/desk_monitoring/templates/beszel-agent.service.j2) |
| beszel-hub.service | S25 | 1.18 · 0.39/5.0 | 1.37 · 0.46/8.3 | 1.22 · 0.41/4.7 | Running on all three nodes. Go/PocketBase WS/periodic system collection; configured failed noncluster checks back off if using matching build. Agent fetch is usually 60 s in managed build. [beszel-backoff.patch](../../roles/desk_monitoring/files/beszel-backoff.patch) |
| beszel-config-sync.service | S10 | 4.87 · 1.62/3.2 | 4.93 · 1.64/3.2 | 5.02 · 1.67/3.6 | Python reconciles every 5 s: local hub health, signed TLS peer fanout and apply guard. Full settings/record objects when applying, plus journal state serialization. [config_sync.py](../../roles/desk_monitoring/files/config_sync.py#L488-L502) |
| beszel-ui-proxy.service | S10 | 0.24 · 0.08/0.2 | 0.26 · 0.09/0.3 | 0.25 · 0.08/0.2 | HAProxy local native/UI/config routing, event-driven. Shares the monitoring config cap with sync worker. [ui-proxy.cfg.j2](../../roles/desk_monitoring/templates/ui-proxy.cfg.j2) |
| desk-ntfy.service | 30 | 4.81 · 1.60/10.3 | 4.69 · 1.56/1.9 | 4.73 · 1.58/2.1 | Rust replicated wrapper/native child and HTTP/SSE. 2 s reconcile including local event-history poll on owner. [main.rs](../../roles/desk_ntfy/runtime/src/main.rs#L359-L380) |
| desk-adguard.service | S100 | 1.80 · 0.60/14.4 | 2.25 · 0.75/14.4 | 2.16 · 0.72/15.6 | Go DNS/filter control and query-log I/O. Request-driven lookups, occasional filter updates. Shares DNS slice when configured as observed. [desk-adguard.service.j2](../../roles/desk_dns/templates/desk-adguard.service.j2) |
| desk-dnsdist.service | S50 | 3.37 · 1.12/1.5 | 3.90 · 1.30/2.4 | 3.41 · 1.14/1.5 | DNS frontend, upstream DNS probes/cache, event-driven. Shares DNS frontend slice. [dnsdist.conf.j2](../../roles/desk_dns/templates/dnsdist.conf.j2) |
| desk-dns-backend.service | S100 | 6.41 · 2.14/3.6 | 6.59 · 2.20/3.4 | 6.54 · 2.18/4.0 | Backend HAProxy, DNS over HTTP / maintenance health, request driven. [backend-haproxy.cfg.j2](../../roles/desk_dns/templates/backend-haproxy.cfg.j2) |
| desk-dns-ui.service | S100 | 0.04 · 0.01/0.0 | 0.54 · 0.18/0.5 | 0.04 · 0.01/0.0 | AdGuard HAProxy UI/native routing on requests. [ui-haproxy.cfg.j2](../../roles/desk_dns/templates/ui-haproxy.cfg.j2) |
| desk-dns-cluster-ui.service | S100 | 0.56 · 0.19/1.3 | 2.29 · 0.76/2.2 | 0.59 · 0.20/1.9 | Python cluster DNS UI HTTP endpoint, maps node health/telemetry on request. [cluster_ui.py](../../roles/desk_dns/files/cluster_ui.py) |
| desk-dns-activity.service | 5/S100 | 3.49 · 1.16/1.4 | 3.56 · 1.19/1.4 | 3.58 · 1.19/1.4 | Reads tail of AdGuard query log and publishes bounded rolling DNS activity on changed state; checks ~250 ms. [dns_activity.py](../../roles/desk_dns/files/dns_activity.py#L16-L30) |
| desk-dns-sync-agent.service | S20 | 3.02 · 1.01/3.9 | 3.20 · 1.07/5.7 | 3.15 · 1.05/4.0 | Python HTTP DNS policy agent, receives timer and policy RPC. Committed revision refresh and conditional apply. [dns_policy.py](../../roles/desk_dns/files/dns_policy.py#L66-L73) |
| desk-dns-vip.service | S50 | 1.99 · 0.66/1.9 | 2.12 · 0.71/2.0 | 2.12 · 0.71/2.0 | VRRP advert 1 s; two Go health/preference probes every 5 s. [keepalived.conf.j2](../../roles/desk_dns/templates/keepalived.conf.j2#L8-L41) |
| desk-vpn-vip.service | — | 7.01 · 2.34/5.6 | 7.15 · 2.38/7.0 | 8.01 · 2.67/7.3 | VRRP advert 1 s; three Go probe forks every 5 s, readiness and avoidance of ingress/DNS owners. [keepalived.conf.j2](../../roles/desk_vpn/templates/keepalived.conf.j2#L7-L42) |
| desk-vpn-recovery.service | 10 | 0.55 · 0.18/0.3 | 0.59 · 0.20/0.3 | 1.13 · 0.38/1.0 | Go tick 1 s, reads state, invokes wg/ip on owner hint/recovery path. [recovery.go](../../roles/desk_vpn_recovery/files/recovery.go#L368) |
| desk-vpn-ui.service | 60 | 2.40 · 0.80/36.4 | 1.35 · 0.45/12.0 | 1.16 · 0.39/12.2 | Node web UI login and WireGuard management. Request-driven plus upstream stats requests, exact upstream background cadence unverified. [desk-vpn-ui.service.j2](../../roles/desk_vpn_ui/templates/desk-vpn-ui.service.j2) |
| desk-vpn-ui-sync.service | 20 | 3.01 · 1.00/3.1 | 3.07 · 1.02/3.7 | 3.09 · 1.03/3.9 | Python quorum config status refresh 10 s, HTTPS peers, invokes wg and helper for apply, live runtime polls may call ip/wg. [sync.py](../../roles/desk_vpn_ui/files/sync.py#L110-L189) |
| deskbox-bluetooth.service | — | 0.00 · 0.00/0.0 | 0.00 · 0.00/0.0 | 0.00 · 0.00/0.0 | Vendor btattach on UART and startup readiness/rfkill helpers. Resident fd, no custom recurring subprocess identified. |
| deskbox-front-panel.service | — | 8.41 · 2.81/3.5 | 8.57 · 2.86/3.5 | 8.59 · 2.86/3.6 | Vendor front-panel Python driver. Live source has 50 ms and 200 ms sleeps (lines 135 and 255). Exact redraw cadence unverified. Live path /usr/libexec/deskbox-front-panel. |
| OCI desk-netalertx | 50 | 2.73 · 0.91/3.1 | 28.18 · 9.39/50.4 | 2.78 · 0.93/3.2 | 3 warm scopes. b2 owner runs native scanner/PHP/supercronic; b1/b3 warm runtime checks permit every 100 ms. ARP schedule every minute, DB cleanup hourly at :07, maintenance 03:17. [warm_runtime.py](../../roles/desk_network/files/warm_runtime.py#L124-L153) |
| OCI desk-homeassistant-core | 100 | — | — | 11.75 · 3.92/14.2 | One active Core on b3. Integrations/recorder, Smart Devices metadata every 5 s, periodic config sync gated by pending/age. Core's own CPU here. [__init__.py](../../roles/desk_homeassistant/files/desk_cluster/__init__.py#L103-L149) |
| OCI desk-camera-thumbnails | 50 | 2.27 · 0.76/1.1 | 2.34 · 0.78/1.2 | 8.47 · 2.82/21.0 | Warm worker on each node, four 250 ms queue scans/s and thumbnails/recordings/observations on work. `/worker.py` sample is this container. [thumbnail_worker.py](../../roles/desk_camera/files/thumbnail_worker.py#L84-L136) |
| OCI desk-camera-relay | 50 | 0.02 · 0.01/0.0 | 0.03 · 0.01/0.0 | 0.80 · 0.27/0.8 | go2rtc resident relay, demand stream and optional recording/observation, no fixed CLI on idle. One scope per node. [runtime.py](../../roles/desk_camera/files/runtime.py) |
| OCI desk-camera-relay-tapo_c222_161 | 50 | 0.02 · 0.01/0.0 | 0.03 · 0.01/0.0 | 0.82 · 0.27/0.8 | Second independent go2rtc camera relay scope per node. [runtime.py](../../roles/desk_camera/files/runtime.py) |
| OCI desk-camera-relay-tapo_c222_163 | 50 | 0.02 · 0.01/0.0 | 0.02 · 0.01/0.0 | 0.81 · 0.27/0.7 | Third independent go2rtc camera relay scope per node. [runtime.py](../../roles/desk_camera/files/runtime.py) |
| desk-homeassistant-checkpoint.slice | 50 | 0.00 · 0.00/0.0 | 0.00 · 0.00/0.0 | 0.00 · 0.00/0.0 | Transient checkpoint workers, separate from agent and Core. Current config-only sync is online after 20 min if dirty/stable; full clean handoff uses different lifecycle. [__init__.py](../../roles/desk_homeassistant/files/desk_cluster/__init__.py#L103-L149) |
| desk-network-checkpoint.slice | 50 | 0.00 · 0.00/0.0 | 1.06 · 0.35/39.7 | 0.00 · 0.00/0.0 | Transient worker budget for semantic fingerprint/checkpoint/restore. 300 s periodic check, full age policy 6 h defaults if unchanged. [checkpoint_budget.py](../../roles/desk_network/files/checkpoint_budget.py) |
| systemd-journald.service | — | 0.22 · 0.07/0.9 | 0.21 · 0.07/0.7 | 0.23 · 0.08/0.6 | OS comparator, aggregated logging. |
| rsyslog.service | — | 0.01 · 0.00/0.2 | 0.01 · 0.00/0.2 | 0.01 · 0.00/0.1 | OS comparator, rsyslog files. |
| init.scope | — | 4.00 · 1.33/7.7 | 4.41 · 1.47/5.6 | 4.31 · 1.44/5.4 | PID 1/systemd comparator. Unit setup, reaping, D-Bus and supervision. |

Shared slice quotas from live cgroups were DNS 100%, DNS front 50%, DNS sync 20%, Beszel agent/hub 25%, Beszel config sync/UI proxy 10%, and each checkpoint slice 50%. Relevant existing weights include 1 for dashboard, camera, Network and HA agents, 5 for DNS sync/Beszel config and 10 for NTFY/AdGuard. Camera and Network controller already have Nice=15; Wi-Fi watch and Network scan use Nice=19. These are relative priorities within a slice hierarchy. In the clean windows, DNS sync slice recorded 389/424/416 throttled periods and Beszel config slice 337/354/364. Camera controller recorded 142 on b3 versus 18/14 on b1/b2. A throttled period marks quota pressure, without identifying request latency or CPU savings from changing the quota.

Active-exited units on all three were desk-vpn.service (wg-quick startup, kernel WireGuard thereafter) and deskbox-front-panel-early.service (boot-only vendor initialization). Neither had a resident cgroup to measure. The four masked voice workload units did not have a running cgroup. No extra running local /etc/systemd/system unit outside the named families appeared in systemd and no additional OCI scope appeared. Container names came from Podman metadata joined by full container ID. Stopped Podman records were excluded. Generic OS services and vendor maintenance timers are outside this custom inventory.

### Custom timers

The companion timer sampler polled matching cgroups every 200 ms in a separate 300 s window. For each observed cgroup lifetime it records the last observed cumulative usage. The numbers are **captured CPU-seconds (observed invocations)**, approximate lower bounds for full runs since elapsed CPU after the last sighting and very short lifetimes can be missed. An invocation already active at the start may contribute a small amount from before the window. Timer-only cgroups have no CPU charge of their own. Wakeup sampling can still miss brief runs. No additive total combines this window with the separate baseline. A post-window systemd CPUUsageNSec spot read returned 0.82/0.08/0.83 CPU-s for the most recent Xiaozhi peer-ARP invocation and 0.53/0.12/0.56 for DNS peer ARP. Those single runs confirm the order of magnitude and the variation between invocations.

| Timer and invoked service | Cadence / CPUQuota | b1 | b2 | b3 | Work |
|---|---|---:|---:|---:|---|
| xiaozhi-peer-arp.timer | 5 s, 1 s accuracy / unlimited | 34.53 (53) | 33.55 (52) | 35.81 (52) | Python startup, JSON and ip address read on all nodes, owner second ip and two ARP frames. [Source](../../roles/xiaozhi_ingress/files/peer_arp.py#L70-L99) |
| desk-dns-peer-arp.timer | 5 s, 1 s accuracy / S100 | 21.35 (53) | 24.10 (52) | 22.26 (52) | Same pattern for DNS VIP under DNS slice. [Source](../../roles/desk_dns/tasks/peer_arp.yml#L13-L45) |
| desk-dns-sync.timer | 30 s after inactivity, +0–2 s jitter / S20 | 6.88 (9) | 6.47 (8) | 7.12 (9) | Python pull and loopback HTTP to the persistent DNS policy reconciler. [Source](../../roles/desk_dns/files/desk_dns_sync.py#L719-L729) |
| desk-dns-filter-refresh.timer | 5 min after inactivity, +0–30 s jitter / S20 | 0.87 (1) | 0.81 (1) | 0.90 (1) | Python API/filter refresh. Large filter-list work is in AdGuard. [Source](../../roles/desk_dns/files/desk_dns_sync.py#L424-L449) |
| desk-vpn-ddns.timer | 120 s after inactivity, +0–10 s jitter / 20 | 2.29 (3) | 3.30 (3) | 3.50 (2) | Python owner gate plus address/DNS comparisons, owner-only Cloudflare calls. [Source](../../roles/desk_vpn_ddns/templates/desk-vpn-ddns.timer.j2) |
| desk-wifi-watch.timer | 30 s, 5 s accuracy / 30 | 2.88 (9) | 3.36 (10) | 3.48 (10) | Python startup and one ping normally, bounded subprocess diagnostics on failure. [Source](../../roles/desk_wifi_watch/files/desk-wifi-watch.py#L45-L136) |

Keepalived health scripts are in the corresponding daemon cgroup. NetAlertX uses container supercronic, so its scheduled jobs are in the container and selected scanner cgroups. Node log rotation is attached to the generic daily logrotate timer, not an extra resident custom process. [Node logrotate policy](../../playbooks/node/files/desk-node-logs).

## What drives the spikes

- **Two peer-ARP timers are the largest readily removable cost.** They are separate from NetAlertX discovery. Both activate Python every 5 s on all three nodes, decode bounded metadata and fork ip -j address on standby as well as owner. The owner opens a raw socket, rechecks ownership with a second ip call and sends two frames. The cgroup includes interpreter, sandbox setup and descendants. This sample does not split those costs. Keepalived's Go probes also fork at 2 s / 5 s independently of the two timers. [Ingress peer ARP](../../roles/xiaozhi_ingress/files/peer_arp.py#L70-L99), [DNS timer and sandbox](../../roles/desk_dns/tasks/peer_arp.yml#L13-L45), [VPN Keepalived checks](../../roles/desk_vpn/templates/keepalived.conf.j2#L7-L30).
- **Smart Devices, Camera and Network are a steady control-plane floor.** Smart Devices has six ownership loops per node plus a fleet rebalance batch per peer every 2 s. A device round can issue two remote status requests and each owned round two additional lease requests. Local 1 s metadata, 1.5 s placement and 5 s owner device work add wakeups and overlapping crypto/JSON/socket handling. Camera already shares a fleet status cache, but runtime metadata and NATS traffic still recur. Network polls peers every 2 s and runs its 500 ms watchdog. These cgroups remained active throughout quiet windows. NATS broker CPU is separate. The audit did not measure per-subject NATS rates or attribute CPU to individual functions. [Smart Devices controller](../../roles/desk_smart_devices/files/controller.py#L95-L125), [placement](../../roles/desk_smart_devices/files/placement.py#L66-L75), [rebalance](../../roles/desk_smart_devices/files/rebalance.py#L94-L110), [Camera transport](../../roles/desk_camera/files/transport.py#L55-L81), [Network loop](../../roles/desk_network/files/ha.py#L501-L596).
- **Owner work determines where the largest application spikes land.** b2 hosted active NetAlertX. Its container ran two warm_runtime.py processes, one supervising and one running the forked native collector. Process name alone cannot distinguish them. First-pass PID samples reached 44.5% of one core for warm_runtime.py and 48.5% for arp.py on b2. These peaks are from separate windows. In the clean run the b2 container averaged 9.39% of one core and peaked at 50.4%, compared with under 1% average on b1/b3. The container cgroup already includes those children. The 60 s ARP adapter dispatches to a selected scanner over NATS, measured separately under desk-network-scan.service. b3 hosted HA Core and busy camera relay/thumbnail paths. In the process-heavy run the Core cgroup reached 75.7% of one core in the interval ending 17:24:40, and HA checkpoint slices registered work on all three nodes. In the clean run HA Core averaged 3.92% of one core and the HA checkpoint slices were quiet. HA agent state/digest checks and checkpoint jobs are separate from Core integration/recorder CPU. [NetAlertX child](../../roles/desk_network/files/warm_runtime.py#L108-L153), [distributed scans](../../roles/desk_network/files/scan_service.py#L98-L126), [HA digest and lease](../../roles/desk_homeassistant/files/agent.py#L285-L324).
- **Xiaozhi Off leaves a working config plane.** Node Control shuts down worker, core, MQTT gateway and runtime apply. Control Plane still serves Settings and ingress health, and runs Drive convergence plus NATS config change hints. Live b3 source has control_plane.py:12–31, core/cluster/config_reconciliation.py:144–192,262–308 and config/control_plane.py:19 (45 s, confirmed in the running environment on all three nodes). This is a candidate for the bursts. Inbound calls, config hints, memory and soundbank work can also contribute. No per-request profile or Drive call counts were collected. Stopping this unit would remove Settings and a readiness input to the ingress VIP. [Voice unit list](../../roles/desk_node_control/files/xiaozhi_power.py), [ingress readiness](../../roles/desk_healthcheck/files/healthcheck.go#L48-L75).
- **HAProxy runs steady health work.** Live main config has about **10 checks/s/node** at steady intervals, including 3 TLS handshakes/s/node from 15 Caddy server lines at 5 s. The other rates are 1.5/s Control Plane, 2/s NTFY, 1/s HA, 1/s Network, 0.2/s DNS VIP, 1.2/s across four admin pools, and 0.1/s Beszel agent checks. MQTT adds a configured 1.5/s for the three gateways. Camera's separate proxy adds 9 HTTP checks/s/node. These rates omit transitions and traffic. The HAProxy journal query for the clean window returned 2/0/0 entries (b1/b2/b3), with zero reload messages. This does not quantify checks versus requests or exclude a reload outside the window. [Caddy checks](../../roles/desk_https/templates/ingress.cfg.j2), [HTTP ingress](../../roles/xiaozhi_ingress/templates/haproxy.cfg.j2), [MQTT checks](../../roles/xiaozhi_mqtt_ingress/templates/mqtt.cfg.j2).
- **DNS and Wi-Fi add short periodic work.** DNS pull starts Python and local HTTP every 30 s plus jitter. The long-lived agent refreshes peer state over TLS and applies only when the revision is pending. Peer responses can include policy objects that need JSON and crypto. Filter refresh separately calls the native filter API. Wi-Fi watch starts Python and runs one ping on the normal 30 s path. Failure adds multiple pings plus bounded ip, nmcli and kernel journal reads. The timer cgroups quantify short bursts. Journald's steady CPU is small. The audit did not measure journal bytes written. [DNS pull](../../roles/desk_dns/files/desk_dns_sync.py#L719-L752), [DNS policy](../../roles/desk_dns/files/dns_policy.py#L66-L115), [Wi-Fi diagnostics](../../roles/desk_wifi_watch/files/desk-wifi-watch.py#L45-L136).

## Optimisation phases

Targets are acceptance thresholds for fresh five-minute runs on each node with voice Off, equivalent owners and no concurrent profiler. Retest voice On, maintenance drain, both VIP transfers, lease expiration and reconnect. Compare mean, median, p95, maximum, percentage ≥40%, cgroup CPU-seconds and task creation rate. A 24-hour follow-up covers hourly DB cleanup and daily maintenance.

| Order | Change | Expected effect and validation |
|---|---|---|
| 1 | Skip standby peer-ARP work before Python startup. Use a small native owner check, or an existing daemon with rtnetlink notifications if needed. Send immediately on owner acquisition, keep rate-limited refresh and recheck the address before send. Start with the existing 5 s refresh on owner, then test 15 s. | At 15 s, linear invocation cost implies a gross **3.0–3.3 host percentage point** saving. Skipping standby launches removes most of this cost where neither VIP is present. The two estimates overlap. Check Wi-Fi reachability after VIP move, no stale replies from old owner and recovery at least as fast as today. |
| 2 | Batch Smart Devices status by peer using its fleet status and Camera's cache pattern. Keep fresh per-device grants. Gate rebalance checks when no local handoff is possible. Spread owner device polls. Use file notifications for permit/job readers where practical, with deadline wakeups and full reread after overflow. Consider slower Network/HA standby status only after separating renewal and fencing. | Target Smart Devices CPU −30%, Camera controller/runtime −20% and NATS CPU −20%. Preserve majority, 15 s grants, 10 s permits, fence deadlines, observation expiry and command confirmation. Initial gate after phases 1–2 **mean ≤20%, p95 ≤36%, ≥40% under 5%**. |
| 3 | Make Control Plane background work Off-aware. Keep Settings, readiness, writes and NATS hints. Prefer revision/ETag before parsing Drive objects. Test 45→120 s only Off with prompt On catchup. Run DNS policy retry in its existing daemon with revision-first reads, commit wakeup and 60–120 s idle repair. Try healthy Wi-Fi 30→60 s if alert timing permits. Add stable per-node jitter to noncritical periodic work. | Target CP and DNS pull **−50% CPU-seconds** on unchanged config. Jitter helps overlap and p95 with little mean change. If slower discovery is acceptable, test NetAlertX ARP 60→120 s with manual scan and presence grace preserved. Halving the measured owner excess above warm on b2 saves at most ~1 host point if that excess is entirely rate-dependent. Keep the current one-minute scan until that trade-off is accepted. |
| 4 | Trim redundant health flow after A/B. Retain Camera's 1 s owner checks until failover tests support changing them. Test 5→10 s for cold-site synthetic TLS only with equivalent certificate/SNI coverage. Coalesce duplicated panel/telemetry reads. MQTT while Off can use a slower degraded check if On recovery stays fast. | Target **mean ≤15%, p95 ≤30%** on each node. CPUWeight/Nice affect contention with little idle CPU saving. Tune from throttled periods and end-to-end latencies. Do not lower lease/fence priority to improve graph peaks. |
| Stretch | Re-profile residual system work and compare owner versus warm standby under comparable traffic. | **<10% mean** allows 40% of one core total. The measured always-on floor and owner workloads make it a stretch target. These measurements do not establish feasibility on a node actively serving HA, cameras or scans. |

## Go or Rust

| Candidate | Decision | CPU/RAM estimate and trade-off |
|---|---|---|
| Peer ARP and related health helpers | Best bounded candidate if owner gating leaves material cost. Reuse a small Go helper because ingress/DNS already ship a native health binary. Preserve independent VIP ownership checks and minimum raw socket privileges. Compare with a single resident event sender only if recurring owner work remains high. | Current timer pair is ~0.18–0.20 CPU-core/node, the ceiling before cadence changes. Native startup removes interpreter work, while systemd setup and ip forks remain unless removed separately. Measure CPU-ms/invocation by role. One-shots use no resident RAM between activations, a resident sender adds memory and lifecycle. |
| Smart Devices or Camera metadata | Batch first. Consider only a profiled Go status/projection hot path if CPU remains material. Full rewrite would span crypto, driver behavior, readiness and leases. | Smart Devices Python PSS 30.5–34.6 MiB, Camera controller 25.7–28.3 MiB. Hypothetical 50% steady CPU reductions would save roughly 0.9 host point for Smart Devices and 0.6–1.0 for Camera controller. A 10–20 MiB PSS saving is a benchmark target for a bounded replacement. |
| Network and HA agents, Control Plane, NetAlertX | Keep the languages. Gate background work and profile native/SDK work. Network already uses a Rust checkpoint worker. Drive/auth and HA integration parity make full rewrites expensive. | Network controller PSS ~21.5–23.6 MiB, Control Plane ~56–70 MiB. Even deleting all observed steady Control Plane CPU would save under 1 host point. HA and NetAlertX owners need integration/SQL/scan attribution before choosing a hot path. |
| DNS sync, Wi-Fi watch and existing native components | Remove activation/check duplication first. DNS already has a persistent agent. HAProxy, NATS, Caddy, Beszel, Dashboard and NTFY already run compiled code. | Advance a migration only after an ARM64 A/B shows **≥30% less CPU for the selected lane or ≥10 MiB lower PSS**, with equal recovery behavior and no p95 regression. |

## Reproduction and limits

The collectors sent Python via stdin over SSH using sudo -n python3 -I -B -. The node operations read systemd metadata, /proc/stat, cgroup v2 counters, a bounded journal sample, selected deployment source/config fields and Podman metadata files. No node file writes, container exec, service actions, deploy or commit. The detailed and timer samplers overlapped. The final cgroup sampler ran by itself after both finished, read a fixed directory list and measured its own SSH scope. Reads still incur some kernel/SSH overhead outside that scope. Two-second windows smear short bursts. Adjacent PID snapshots miss children that start and exit between reads. No process attachment, syscall trace, packet capture, synthetic load or fault injection was used.

Raw evidence and analysis scripts are under /tmp/task54-cpu/. The numbered clean JSONL files contain baseline cgroups and /proc/stat. The light JSONL files contain timer samples. The numbered JSONL files without a suffix contain detailed PID observations. The meta/extra JSONL files contain deployment metadata and filtered journal data. Eight deployed modules matched repo bytes on all nodes, covering Smart Devices service/controller, Camera controller, Network controller/warm runtime, HA agent, Beszel config sync and DNS sync. Deployment-specific facts came from live unit definitions and cgroups. External components have the stated verification limits.

## Changes

Task 55 is local preparation. Rollout and ARM64 runtime measurements are pending. Estimates below use percentage points of busy CPU on a four-core node. They are planning ranges based on the baseline, so adding them gives only a rough order of magnitude.

| Item | Change and behavior | Estimated host CPU saving |
|---|---|---:|
| A1 · Peer ARP | A resident Rust service runs both independent refresh loops at 5 s with the existing config/snapshot paths. It rereads them each cycle, reads link/address state with rtnetlink and sends the legacy bytes only when the VIP is present. Keepalived still handles ownership and its own takeover announcements. Startup runs a refresh immediately and errors log once per failing lane until recovery. DNS ARP CPU moves out of the DNS slice into the shared native unit. | **4.0–4.8 points**, assuming most of the observed 4.7–4.9 points came from Python/CLI startup. |
| A2 · Wi-Fi watch | Rust replaces the observer executable. It keeps the gateway, bounded ping and failure classifications, counters and heartbeat. It still invokes the existing probe executables. The 30 s timer gains 0–1 s random delay and accuracy tightens from 5 s to 4 s to preserve the nominal upper scheduling allowance. | 0.05–0.25 points. The full old lane cost 0.24–0.29. |
| A3 · DNS pull | A persistent Python scheduler calls the exact legacy pull and rereads its config per invocation. The existing policy agent still owns the HTTP/API, votes, revision and apply. This avoids porting DNS sync and its failure behavior to Rust. Each completed attempt waits 30 s plus 0–2 s jitter by default. Restart triggers a pull immediately, the unit reports ready after a successful pull, and the per-attempt 120 s budget remains. Legacy timer rollback stays available. systemd timer coalescing is replaced by the daemon wait. | 0.1–0.35 points. The old lane cost 0.54–0.59 including policy work triggered by its loopback request. |
| B1 · HAProxy | Network and HA change `inter 3s` to `inter 5s fastinter 1s downinter 3s`, keeping `fall 2 rise 1`, readiness HTTP checks and response predicates. Six healthy member checks drop from 2 to 1.2/s per ingress node. A fault just after a check gets its first probe up to ~2 s later. An immediate sustained failure needs nominally up to ~6 s of scheduling before and after, with two failed probes. A fault lasting only between samples can be missed. Down recovery still has a nominal 3 s schedule. All estimates exclude check execution/timeouts and the new 2% spread. Critical 2 s probes, Camera owner checks and all Caddy TLS/SNI/cert coverage stay in place. | 0.05–0.2 points. Spread primarily reduces overlap. |
| B2 · Camera and Network | Camera permit and thumbnail job readers cache unchanged JSON by stat identity, retaining 250 ms scans and the existing permit expiry checks. NetAlertX warm runtime watches the permit directory, wakes on child exit and uses the actual BOOTTIME permit deadline. Normal idle safety read is 1 s, notification loss falls back to 100 ms. A missed event in the safety-read interval could delay new authorization or revocation by up to ~1 s, while a known grant expires at its original deadline. | 0.1–0.6 points across the three lanes per node. Real stream, thumbnail and scan work remains. |
| B3 · Smart Devices | Coalesce same-loop status reads by peer. A rejecting old peer falls back to single-device RPC. Lease renewals still get individual signed votes and no completed status batch is reused. Build metadata on GET with a maximum 250 ms projection cache, also refreshing after a confirmed write. Skip the rebalance collector on a node that cannot donate. Owners still require all voters and the same hold/cooldown conditions. | 0.2–0.7 points across Smart Devices and associated NATS work. |
| B4 · Xiaozhi Drive | Separate patch for `hudrucan/xiaozhi-desk-robot-server` at pinned `773cdee74463f6b888bff90c6f84e498a3e0fa21`. A regular root-owned local paused marker switches the background reconcile from 45 s to 120 s. Marker removal wakes within ~1 s plus service scheduling, and startup, NATS revision hints, reconnect and explicit writes still reconcile. An unhinted external Drive edit while Off may wait up to 75 s longer for a periodic attempt. The patch must be published before changing the cluster pin. | Up to **0.43 points** if all measured Control Plane CPU scales with periodic calls. Fewer overlapping Drive bursts are the main expected benefit. |
| B5 · Keepalived | Keep the existing local HAProxy stats query, parser decisions and 2 s Keepalived invocation. The Go probe uses a single scheduler P and reuses the CSV record. Reusing a watched HTTP status would add cache delay and another health dependency. The fork still occurs. | 0–0.15 points. x86 parser benchmark 41.4→20.5 μs and 263→139 allocations per invocation, excluding fork and IPC. |
| B6 · Other timers | Beszel's safety reconciliation runs immediately and then 9.5–10.5 s after completion instead of 5 s. Direct operations still use their existing code paths. Missed or out-of-band changes noticed by the background poll can wait up to ~5.5 s longer. Wi-Fi jitter is counted in A2. DNS pull, filter refresh and VPN DDNS already had jitter. | 0.15–0.21 points if most Beszel sync CPU scales with its poll rate. Jitter by itself saves little average CPU. |

The edits plausibly remove **about 5–7 host points** once fully deployed. A1 accounts for most of that estimate. The observed 24.3–28.4% leaves room above the 15% goal even if these changes work as expected. NetAlertX scans, HA and camera work remain placement dependent. Compare the same 300 s window and owner roles after A1, after B, and after A3. Check mean, p95, time at or above 40%, ARP refresh/reachability for both VIPs, HAProxy member transitions, lease expiry, DNS committed revision and voice Off/On behavior. Follow with a daily cycle so scheduled cleanup and scans are represented.

### Rollout and rollback order

These are review steps for the operator. Record the deployed revision, VIP owner, service health and sync state before each batch. Use a standby canary where a play accepts `--limit`. Full-cluster preflights must retain all expected voters. Read the mutation boundary in `--step` before proceeding and verify each node before advancing.

1. **A1** Run `playbooks/node/peer-arp.yml --limit deskb3x -e '{"desk_peer_arp_native_enabled":true}' --step`, repeating per node after each check. Confirm both old timers disabled, native unit active and both VIPs reachable including after transfer. The controller build needs Rust, the installed `aarch64-unknown-linux-musl` target and a writable `desk_build_root`. Set the same host flag for future DNS/ingress plays. Roll back with the same play and JSON boolean `false`; it stops the daemon and enables/runs the legacy timers.
2. **A2** Run `playbooks/node/wifi-watch.yml --limit deskb3x -e '{"desk_wifi_watch_native_enabled":true}' --step`, then the other nodes. Check a completed observation and the timer/heartbeat. Persist the flag for future plays. Use `false` to restore the Python executable choice; the 30 s timer remains, including its revised jitter.
3. **B1/B5** Run the reviewed serial `playbooks/ui/ingress.yml` and then `playbooks/cluster/healthchecks.yml` for the main proxy and native health binary. Apply the HA fragment via its existing composition task in `playbooks/homeassistant/homeassistant.yml` when its wider role operations are desired. Prefer a validated fragment-only rollout where the broader HA play is unnecessary. Render and validate main plus MQTT ahead of each reload. Record both VIPs and existing healthy member counts after each node. Restore the previous rendered configuration and binary with the same validation and reload checks if needed.
4. **B2/B3/B6** Use `playbooks/camera/camera-media.yml` for camera runtime and thumbnail workers, `playbooks/network/network-warm.yml` for the warm runtime, `playbooks/smart_devices/smart-devices.yml` with its existing private inputs (`prepare`, `start`, `verify`), and `playbooks/monitoring/monitoring-sync.yml` for Beszel sync. These plays can recreate or restart their own workloads. Review pending handlers, owner placement, quorum and positive checkpoint/handoff evidence where applicable. Smart Devices requires both endpoints and capability readbacks after mixed-version operation. Restore matched previous runtime sources and units with the same rollout gates.
5. **B4** Apply and test the patch in the separate server repository, publish a reviewed commit, then update the exact release pin in `playbooks/xiaozhi/settings/soundbank-authoring.yml`. Use the play's normal readiness and rollback gate after reviewing other changes from the release. Confirm Off follows 120 s, On reconciles on marker removal and remote revision hints still apply while Off. Restore the prior pin for rollback.
6. **A3 last** Run `playbooks/dns/dns-sync-pull.yml --limit deskb3x -e '{"desk_dns_pull_daemon_enabled":true}' --step`. Confirm first successful pull, stable DNS VIP and matching revisions before moving to the other nodes. Persist the same flag for `playbooks/dns/dns-sync.yml`. Roll back with JSON boolean `false` in the scheduler play. It restores the legacy timer and requests a guarded pull without altering DNS records, voter state or the agent.

### Offline evidence

- Rust golden tests compare ARP bytes and owner-only gating to Python and compare Wi-Fi event text, exit/state and heartbeat against the old observer. Both release binaries are static ARM64 ELF. Native rtnetlink self-test used loopback. No raw frames were sent during testing.
- DNS 112, Wi-Fi 17, Monitoring 52, Smart Devices 110 plus one ownerless-gate test, Camera 202, Network 221 and HTTPS 27 Python tests passed. The Camera/Network suites skipped 27 optional SDK, native-worker and system integration cases. HTTPS skipped three native integration cases. The Caddy executable was then built and validated all three rendered configurations using synthetic credentials. The attempted final socket-suite invocation was rejected before execution by automatic approval review with a context-size HTTP 413.
- Native HAProxy validated main plus MQTT for all three rendered configurations. Go healthcheck tests and the external B4 three-case test passed. Ansible syntax checks and whitespace checks passed. These tests do not measure failover latency or ARM64 CPU in production.

## Batch C

### Post-A/B measurements

At 21:43:56 ICT on 2026-12-06, three parallel read-only SSH sessions sampled
`/proc/stat` and cgroup v2 `cpu.stat:usage_usec` every 2 s. The 153 samples span
at least 303.98 s per node. Host busy excludes idle and iowait. The collector and
its SSH session were charged 9.25/9.52/8.96 CPU-s, which were subtracted
interval by interval. The separate, earlier approximately 300 s window gave
19.50/17.06/16.70% after the same correction. The ranked service deltas use
cgroups with the same inode at both endpoints. Short-lived or recreated units
can be missed, and parent slices are omitted from the ranking to avoid double
counting. Raw samples and the full ranking from this run are under
`/tmp/task57/final/`.

| Node | Window | Mean | p95 | Peak | Placement at both endpoints |
|---|---:|---:|---:|---:|---|
| deskb1x | 304.02 s | 19.67% | 29.50% | 35.94% | Ingress VIP .186 and active NetAlertX, term 334 |
| deskb2x | 303.98 s | 17.37% | 23.25% | 35.14% | DNS VIP .250 and warm NetAlertX standby |
| deskb3x | 304.00 s | 16.90% | 21.84% | 33.73% | VPN VIP .254, active HA Core and warm NetAlertX standby |

NetAlertX placement differed from the prior baseline. Camera CPU includes work
on every node and is not a camera-owner inventory. Xiaozhi was Off at both
endpoints. Control Plane remains in the measured host total and is excluded
from Batch C's savings.

Selected services are shown in CPU-seconds and rank among the measured
service/scope cgroups on each node. For a four-core node, 12.16 CPU-s in this
window is approximately one host CPU percentage point.

| Service or container | b1 CPU-s / rank | b2 CPU-s / rank | b3 CPU-s / rank |
|---|---:|---:|---:|
| NetAlertX container | 26.53 / #1 | 1.70 / #28 | 1.70 / #29 |
| Camera controller | 21.61 / #2 | 20.64 / #2 | 17.30 / #2 |
| Smart Devices | 20.86 / #3 | 21.57 / #1 | 21.00 / #1 |
| HAProxy | 18.24 / #4 | 15.52 / #3 | 15.30 / #3 |
| Network controller | 13.49 / #5 | 14.79 / #4 | 14.74 / #4 |
| NATS | 12.00 / #6 | 12.34 / #5 | 3.17 / #18 |
| Camera relay service | 9.43 / #7 | 7.81 / #9 | 5.67 / #12 |
| Xiaozhi Control Plane | 8.44 / #8 | 8.32 / #7 | 8.46 / #7 |
| Front panel | 8.35 / #9 | 8.51 / #6 | 8.34 / #8 |
| HA agent | 7.67 / #10 | 7.88 / #8 | 11.24 / #6 |
| HA Core container | — | — | 11.27 / #5 |
| Caddy | 7.47 / #11 | 7.67 / #10 | 7.97 / #9 |
| VPN VIP service | 6.97 / #12 | 7.38 / #11 | 7.58 / #10 |
| NTFY | 4.73 / #15 | 4.81 / #14 | 4.73 / #13 |
| Thumbnail container | 5.94 / #14 | 4.34 / #15 | 2.29 / #24 |
| Ingress Keepalived | 2.83 / #23 | 2.75 / #23 | 2.77 / #22 |
| Beszel config sync | 2.72 / #24 | 2.85 / #22 | 2.74 / #23 |
| Beszel agent | 0.42 / #38 | 0.47 / #37 | 0.43 / #37 |

### Changes and estimated savings

| Change | Evidence and scope | Estimated host CPU points per node |
|---|---|---:|
| C1 · Camera | Reuse the relay's proxy-free HTTP opener. Publish inactive readiness on startup, transition and exit. Repeat readiness probes and heartbeats while a generation is active. The 250 ms permit and active-thumbnail watchdog paths already reuse parsed JSON by file identity. Thumbnail jobs arrive by socket. A local x86 fixture measured 162 µs per opener construction and 34 µs per idle atomic update on tmpfs. Up to three relays avoid roughly 2.4 combined constructions or writes per second at steady state. | 0–0.04 |
| C3 · Smart Devices | Read the local observation only when locally owned. Public metadata skips the election-status build and still checks peer age and conflicting owners. Ordered replay expiry visits only expired IDs and keeps the 20 s window and 1,024-entry ceiling. A local x86 six-device fixture projected identical output in 41 vs 208 µs. In a 100–300-entry replay fixture, a steady-state cleanup fell from 11–32 µs to less than 1 µs. Actual demand and ARM64 cost of these paths were not measured. | 0–0.10 |
| Front panel | Use a bounded kernel IPv4 address dump on the existing one-second poll. Keep the previous `ip` query as a fallback. A read-only microbenchmark matched every management address and VIP on all three nodes. Old/new CPU per query in b1/b2/b3 order was 9.78/0.59, 9.99/0.67 and 10.24/0.63 ms. The old timing includes child CPU. | ~0.23–0.24 |

Expected combined saving is **roughly 0.23–0.38 host points per node**. This
places comparable means around **19.3–19.4%, 17.0–17.1%, and 16.5–16.7%**.
These are estimates. The b1 sample would need more than 56 CPU-s removed in
304 s to reach 15%. This batch leaves the target unmet.

**C2.** The 5 s Caddy checks exercise PROXY v2, SNI, certificate chain and
hostname verification, routing and an HTTP 200 response. A plain TCP/HTTP
probe would lose coverage of the TLS failures that withdraw one site today.
The HAProxy and Caddy cgroups together cost 1.91–2.11 host points, including
traffic and all their checks. That total is an upper bound, not a check-only
saving. The HAProxy configuration stays as measured.

**C4.** An experimental Network warm-status parse cache saved about 10 µs per
hit in a local fixture. That was too small to justify a change on a path read
by the 500 ms fence. The 2 s peer loop, native workload, and fence retain their
current behavior. Camera reconcile stays at 2 s/5 s. Smart Devices retains the
5 s device poll, 2 s/5 s reconcile and existing on-demand 250 ms metadata cache.
NATS serves unrelated traffic. Keepalived and Beszel measurements did not
justify modifying their timings for this batch.

### Reaction delay

The table compares scheduling and cache bounds. Probe execution and OS
scheduling affect both versions. Permissions, lease durations, quorum and
voting, VIP/VRRP timings and check fall/rise counts are unchanged.

| Event | Old bound | New bound | Worst added delay |
|---|---|---|---:|
| Camera permit minted, replaced, revoked or expired | Next 250 ms relay pass, subject to existing Podman calls | Same 250 ms pass and existing calls. Startup and generation transitions publish readiness immediately after the existing checks. | 0 s |
| Camera active readiness changes | Next probe after 1 s, ≤1.25 s of loop scheduling | Same probe timing, timeout, authentication and readiness condition | 0 s |
| Smart Devices status or owner observation changes | Existing on-demand cache ≤250 ms, existing observation/peer-age gates | Same cache and gates. Projection reads the current local owner state. | 0 s |
| Smart Devices replay expiry, lease renewal and failover | 20 s replay window. 2 s owner / 5 s standby loop, 10 s permit and 15 s grants. | Same bounds. Replay cleanup still runs on request and rejects retained IDs. | 0 s |
| Front-panel display notices local VIP gain/loss | Next 1 s status poll plus address lookup. Legacy query timeout 2 s. | Same poll with a bounded 100 ms netlink attempt. On error, the existing 2 s fallback applies. | ≤0.1 s on fallback. The physical panel has no VIP authority. |

### Review-only rollout and rollback

1. **Front panel first.** Use
   `ansible-playbook -i inventory.ini playbooks/panel/panel.yml --limit deskb3x --step`.
   Check the local VIP indicators and segment updates. Repeat with
   `--limit deskb2x`, then `--limit deskb1x`. Revert the panel code and repeat
   the same limited play for rollback.
2. **Camera relay.** The stock
   [camera play](../../playbooks/camera/camera-media.yml) is serial and its
   preflight requires all three hosts. A one-node `--limit` is rejected.
   Prefer a reviewed single-node relay-only rollout for this diff, starting on
   a live-confirmed idle replica, then the other idle replica if available,
   then any active replica after drain and ready handoff. Restore the previous
   `runtime.py` with the same safe restart order to roll back. For a full-role
   rollout use the stock play with `--step` and all three hosts in inventory
   order. It can also refresh the controller, thumbnail worker and proxy.
3. **Smart Devices.** Use the
   [Smart Devices play](../../playbooks/smart_devices/smart-devices.yml)
   with the existing private vars on each invocation and phases
   `prepare → start → verify`. The ACL phase is unnecessary for this diff.
   The whole-cluster preflight also rejects one-node `--limit`. Use a reviewed
   `--step` run, gate each restart on fresh device owners on the other two
   voters, and verify the restarted voter after its 17 s quarantine before
   the next. For a one-host canary, a scoped code-only rollout would need to
   stage the matching `controller.py` and `transport.py` as a pair. Pick a
   node with the fewest owned devices, drain its devices before restart, then
   repeat one node at a time. Roll back with the previous pair and retain the
   persisted vote files. [Existing device rollout gates](../DESK_SMART_DEVICES.md#deployment-and-rollback)
4. Repeat a parallel ≥300 s CPU sample with matched ownership and workload.
   Compare host mean/p95 and the individual cgroups. Verify camera revocation
   and readiness, Smart Devices freshness and replay rejection, and panel
   VIP updates. No rollout or service restart was run for this audit.

### Validation

The requested Python runner passed Camera 203, Smart Devices 113, Network 221
and panel 43 tests. It skipped seven optional Camera SDK cases and 20 Network
native-worker/systemd cases. All three rollout playbooks passed syntax checks.
Python 3.11 grammar and whitespace checks passed. A local loopback address
comparison and the three read-only ARM64 address comparisons matched `ip`.
No Go or JavaScript sources changed.

## Network discovery

Task 58 changes the Network owner's discovery to a passive-first model. New
configurations run a full ARP scan every **15 minutes**. This is the shortest
interval in the requested range and limits the wait for quiet devices that the
Wi-Fi interface cannot see. The native ARPSCAN cron remains editable and
replicated. AVAHISCAN stays at five minutes.

- The existing `desk-peer-arp` binary has a separate `--observe-lan` mode.
  A kernel filter on each node's `wlan0` passes ARP and client DHCP. The mode
  accepts ARP requests, replies and gratuitous sender addresses, and DHCP
  Discover/Request hostnames. A DHCP requested IP alone does not establish
  presence. On the current home router this DHCP path receives nothing: a
  240-second capture of UDP 67/68 on all three nodes during a client Wi-Fi
  reconnect on 2026-12-07 saw zero frames, so the AP does not forward other
  stations' DHCP broadcasts. The parser stays in place at no runtime cost;
  names come from mDNS or manual entry, and the router exposes no lease table. The observer ignores management MACs, VIPs, zero/link-local
  addresses and non-unicast source MACs. It remembers up to 512 MACs and emits
  at most 32 records per second per listener. A MAC normally emits once per
  60 seconds, with exceptions for an IP change or the first hostname.
- The existing non-root scan worker publishes compact HMAC-signed sightings
  under its own `desk.network.sighting.<node>` subject. Every coordinator
  maintains a bounded RAM cache. The fenced native child on the lease owner
  reads it through the existing local socket on the native five-second loop.
  Wi-Fi managed mode sees broadcast and traffic delivered to the station.
  It does not capture arbitrary unicast traffic between other clients.
- At eight minutes without evidence, the owner submits one batch of stale
  MAC/IP pairs to an eligible worker. Checks repeat every 30 seconds while
  stale. The worker tries unicast ARP first, then broadcasts only for missed
  target IPs to cover devices that ignore unicast requests. Absence requires
  two recent completed misses, a responding gateway in each batch, and ten
  minutes since the last positive observation. Failed transport, lost lease,
  active voice, maintenance or missing gateway do not count as misses.
  A fresh sighting or an exact targeted response clears the misses. A fresh
  claim on an IP displaces the older conflicting entry, as with active ARP.
- The image-pinned native hook submits the whole current presence projection
  through NetAlertX's `process_plugin_events` and `process_scan`, including
  DHCP names where native naming rules allow them. NetAlertX updates
  `devPresentLastScan` from the presence-asserting rows in `CurrentScan` on
  import and clears `CurrentScan` afterward. It does not expire the flag by
  elapsed time. Identical projections skip the result-file replacement and
  presence pipeline. No keepalive import is needed. If another native plugin
  requests a scan, the full ARP projection still accompanies that import.
  `devLastConnection` and `Online_History` now advance on imports, which are
  less frequent during quiet periods. A successful unchanged full scan
  reports verification separately from the last native import.
- Quorum, leases, the warm permit and process fencing use the existing paths.
  A new owner starts with certified current presence, checks stale rows
  promptly, and reads recent sightings available in its coordinator. Scan
  pause holds automatic probes and imports. The observer may still collect
  evidence while paused.

| Event | Previous 1-minute configuration | Passive-first with 15-minute full scan |
| --- | --- | --- |
| New device with visible ARP or DHCP with a usable IP | Next successful full scan, usually within about 1 minute plus scan/import time | Next native loop, normally within about 5 seconds of accepted evidence plus import time |
| New, silent or unobservable device that answers an active scan | Same full-scan bound | Next full scan, up to about 15 minutes plus scheduler/scan/import time |
| Known online device with no passive traffic | Refreshed by each successful full scan | Targeted check starts at 8 minutes since last evidence, normally within another 30 seconds |
| Known device goes offline (last positive evidence close to departure) | 10-minute grace, then next successful minute cycle and import | 10-minute grace, then typically up to 30 seconds for the next stale batch and one native tick |
| Missing worker, gateway, broker or eligible owner | Last-known presence retained if no successful scan | Last-known presence retained until evidence returns. No finite offline bound during an outage or a user pause |

These are healthy-path estimates. Active full scans share the existing dispatch
lane and may delay a concurrent targeted check by a scan cycle. Native work may
also delay a tick. A DHCP name without an address waits for usable ARP/DHCP
evidence or the full scan. Neither generation guarantees visibility of devices
that never answer ARP.

### CPU and WAL evidence

The owner baseline provided for Task 58 was 8 CPU seconds per 120 seconds in
the NetAlertX container, 5 in `desk-network.service`, and 0.8 in checkpoint work.
On four cores those are about 1.67, 1.04 and 0.17 host percentage points,
respectively. The full-scan count falls from 1,440 to 96 per day, **93.3% fewer**
scheduled launches. Passive capture, signed messages and targeted traffic add
some work, and the controller, checkpoint cadence, mDNS and native maintenance
remain. For scale, if half of the observed container CPU is attributable to
the old full-scan/import path, the cadence change avoids about **0.78 host
points** before new overhead. The workload share and resulting cluster CPU
are unmeasured.

An x86-64 offline fixture used the pinned plugin promotion and presence update
functions, a 64-device SQLite WAL database, and 120 identical cycles after the
first import. Forced repeated imports took 333.52 ms of process CPU and added
3,460,800 WAL bytes. Deduplication took 1.85 ms and added 0 bytes. All 64 devices
stayed present after identical cycles. A later changed projection marked the
removed device offline. The fixture models only the plugin/SQL path, without
native API, notifications, cron, AP forwarding, or eMMC accounting. Live
NetAlertX container CPU and WAL savings require a production canary.

### Rollout

1. Recheck actual ownership and ready voters. With b1 still owner, canary
   `playbooks/network/network-scan-workers.yml --limit deskb3x`, then b2, then
   b1. This installs the ARM64 listener and reloads the scoped NATS ACLs.
   Confirm transport and passive capture readiness on all three, and wait for
   a real sighting from each subject on the owner coordinator. Keep the
   existing Network owner running during this worker phase.
2. Run `playbooks/network/network-warm.yml --step` with all three hosts.
   It stages matched helpers/config, refreshes one standby at a time and
   checks its inactive warm cache, synchronization and recovered voter before
   touching the original owner. Confirm the target and current owner before
   each restart. The play captures its original owner dynamically and rejects
   a partial `--limit`. Do not advance after a failed standby or invalid
   image-source check.
3. On the healthy owner open native **Settings → ARPSCAN → Schedule** and
   change the existing `*/1 * * * *` to `*/15 * * * *` once. Save through the
   existing replicated Settings path and verify the certified config and
   reported `scan_minutes=15`. Preserve subsequent schedule edits. Check a
   visible new device, a quiet known device, a deliberate offline test and
   an unchanged full scan. Inspect native presence, result-file age and scan
   status, then compare equal-workload CPU/WAL windows with the baseline.
4. To roll back, set `desk_network_passive_discovery_enabled=false`. Run the
   guarded warm play first so the owner stops depending on sightings and
   targeted probes. Then run the worker play serially to stop listeners and
   remove their extra NATS permissions. Restore `*/1 * * * *` through native
   Settings if one-minute active discovery is desired. Preserve certified
   checkpoints, device history and grants.

### Validation

Network regression passed 232 tests with the existing 20 optional
native-checkpoint/systemd cases skipped. All six Rust node-agent tests passed,
including three new ARP/DHCP parser and limiter tests. The ARM64 release build,
four Network playbook syntax checks, Python 3.11 grammar and whitespace
checks passed. Capture visibility, real NATS routing, sleep-mode ARP timing
and end-to-end ingestion on the ARM64 cluster remain canary checks. The live
schedule was inspected read-only. This task did not change node files or
restart services.

### Changed files

| Directory | Files |
| --- | --- |
| `tools/desk-node-agents` | `src/lan_observe.rs`, `src/bin/desk-peer-arp.rs`, `build-arm64.sh` |
| `roles/desk_network/files` | `passive_discovery.py`, `ha.py`, `warm_runtime.py`, `discovery.py`, `scan_service.py`, `scan_protocol.py`, `install_nats_scan.py` |
| `roles/desk_network` | `tasks/distributed.yml`, `tasks/main.yml`, `templates/config.json.j2`, `tests/test_passive_discovery.py`, `tests/test_discovery.py`, `tests/test_ha.py` |
| `playbooks/network` | `network-helpers.yml`, `network-warm.yml` |
| `group_vars` | `deskboxes.yml` |
| `docs` | `DESK_NETWORK.md`, `audits/cpu-baseline-2026-12.md` |
