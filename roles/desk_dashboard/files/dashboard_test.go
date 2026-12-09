package main

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

func TestPublicUIAssets(t *testing.T) {
	directory := "../../desk_ui/files/static"
	for path, contentType := range map[string]string{
		"/manifest.webmanifest": "application/manifest+json",
		"/favicon.svg":          "image/svg+xml", "/icon-square.svg": "image/svg+xml",
		"/favicon-aqua.svg":     "image/svg+xml",
		"/favicon.ico":          "image/vnd.microsoft.icon",
		"/apple-touch-icon.png": "image/png", "/icon-192.png": "image/png", "/icon-512.png": "image/png",
	} {
		t.Run(path, func(t *testing.T) {
			r := httptest.NewRequest("GET", path, nil) // No cookie or Authorization header.
			w := httptest.NewRecorder()
			if !serveUIAsset(w, r, directory) || w.Code != http.StatusOK {
				t.Fatalf("public asset unavailable: %d %s", w.Code, w.Body.String())
			}
			if w.Header().Get("Content-Type") != contentType {
				t.Fatal("wrong content type", w.Header())
			}
			cache := "public, max-age=86400"
			if path == "/manifest.webmanifest" {
				cache = "public, max-age=300"
			}
			if w.Header().Get("Cache-Control") != cache {
				t.Fatal("wrong cache policy", w.Header())
			}
			want, err := os.ReadFile(filepath.Join(directory, path[1:]))
			if err != nil || !bytes.Equal(w.Body.Bytes(), want) {
				t.Fatal("asset bytes changed", err)
			}
			for _, remote := range []string{"127.0.0.1:1234", "203.0.113.1:1234"} {
				r.RemoteAddr = remote
				w = httptest.NewRecorder()
				(&Dashboard{}).handle(w, r)
				if remote == "127.0.0.1:1234" {
					// The deployed directory may not exist offline, but no new auth gate is allowed.
					if w.Code == 401 || w.Code == 403 || w.Header().Get("Cache-Control") != cache {
						t.Fatal("asset gained authentication requirements", w.Code, w.Header())
					}
				} else if w.Code != http.StatusForbidden {
					t.Fatal("private listener peer policy bypassed", w.Code)
				}
			}
		})
	}
	for _, path := range []string{"/config.json", "/../config.json", "/other.png", "/favicon.svg/extra"} {
		if serveUIAsset(httptest.NewRecorder(), httptest.NewRequest("GET", path, nil), directory) {
			t.Fatal("unexpected public file path", path)
		}
	}
}

func TestUIScriptsRevalidateGzipAndRefreshAfterDeploy(t *testing.T) {
	const original = "console.log('original');\n"
	const replacement = "console.log('modified');\n"
	directory := t.TempDir()
	scripts := uiScripts{}
	for _, name := range []string{"aquarium-view.js", "cameras-view.js"} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(directory, name)
			stamp := time.Now().Add(-time.Minute).Truncate(time.Second)
			write := func(path, data string) {
				t.Helper()
				if err := os.WriteFile(path, []byte(data), 0600); err != nil {
					t.Fatal(err)
				}
				if err := os.Chtimes(path, stamp, stamp); err != nil {
					t.Fatal(err)
				}
			}
			render := func(encoding, validator, value string) *httptest.ResponseRecorder {
				t.Helper()
				r := httptest.NewRequest(http.MethodGet, "/"+name, nil)
				r.Header.Set("Accept-Encoding", encoding)
				if validator != "" {
					r.Header.Set(validator, value)
				}
				w := httptest.NewRecorder()
				scripts.serve(w, r, path)
				return w
			}
			write(path, original)
			plain := render("br, gzip;q=0, *;q=1", "", "")
			if plain.Code != 200 || plain.Header().Get("Content-Encoding") != "" || plain.Body.String() != original {
				t.Fatal(plain.Code, plain.Header(), plain.Body.String())
			}
			compressed := render("br, gzip;q=0.8", "", "")
			etag := compressed.Header().Get("ETag")
			modified := compressed.Header().Get("Last-Modified")
			if compressed.Code != 200 || etag == "" || etag == plain.Header().Get("ETag") || modified != stamp.UTC().Format(http.TimeFormat) ||
				compressed.Header().Get("Cache-Control") != "no-cache" || compressed.Header().Get("Vary") != "Accept-Encoding" ||
				compressed.Header().Get("Content-Encoding") != "gzip" || compressed.Header().Get("Content-Type") != "application/javascript" {
				t.Fatal(compressed.Code, compressed.Header())
			}
			reader, err := gzip.NewReader(compressed.Body)
			if err != nil {
				t.Fatal(err)
			}
			data, err := io.ReadAll(reader)
			reader.Close()
			if err != nil || string(data) != original {
				t.Fatalf("gzip body %q: %v", data, err)
			}
			for header, value := range map[string]string{"If-None-Match": etag, "If-Modified-Since": modified} {
				notModified := render("gzip", header, value)
				if notModified.Code != 304 || notModified.Body.Len() != 0 || notModified.Header().Get("Cache-Control") != "no-cache" ||
					notModified.Header().Get("Vary") != "Accept-Encoding" {
					t.Fatal(header, notModified.Code, notModified.Header())
				}
			}
			write(path+".new", replacement)
			if err := os.Rename(path+".new", path); err != nil {
				t.Fatal(err)
			}
			updated := render("", "If-None-Match", plain.Header().Get("ETag"))
			if updated.Code != 200 || updated.Body.String() != replacement {
				t.Fatal(updated.Code, updated.Body.String())
			}
		})
	}
}

func TestEventOrderAndScrollableProjectionStayBounded(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	s, members := panelFixture(now)
	for _, id := range []string{"a", "c", "b"} {
		s.Events = append(s.Events, Event{ID: id, At: now, Node: "deskb1x", Kind: "notification", Message: id})
	}
	for iteration := 0; iteration < 8; iteration++ {
		s.Events = mergeEvents(append(s.Events, s.Events...), now)
		p := panelSnapshot(s, members, now)
		if len(p.Events) != 3 || p.Events[0].ID != "c" || p.Events[1].ID != "b" || p.Events[2].ID != "a" {
			t.Fatalf("equal-time events moved between refreshes: %+v", p.Events)
		}
	}
	for i := 0; i < 64; i++ {
		s.Events = append(s.Events, Event{ID: strings.Repeat("x", 128), At: now, Node: "deskb1x", Kind: "notification", Message: strings.Repeat("<", 256)})
	}
	p := panelSnapshot(s, members, now)
	raw, err := json.Marshal(p)
	if err != nil || len(raw) > panelMaxBytes || len(p.Events) > 12 || len(p.Events) < 3 {
		t.Fatalf("escaped messages exceeded shared payload budget: events=%d bytes=%d err=%v", len(p.Events), len(raw), err)
	}
}

func TestNotificationEventsRemainBoundedReadOnlyPanelEvents(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	meta := map[string]any{"observed_at": now.Unix(), "events": []map[string]any{{"id": "abcDEF123456", "time": now.Unix(), "message": "Door opened"}}}
	events := notificationEvents(meta, "deskb1x", now)
	if len(events) != 1 || events[0].Kind != "notification" || events[0].Node != "deskb1x" {
		t.Fatal(events)
	}
	cluster := Event{ID: "cluster", At: now.Add(-time.Second), Node: "deskb2x", Kind: "ownership", Message: "VIP moved"}
	merged := mergeEvents(append(events, events[0], cluster), now)
	if len(merged) != 2 {
		t.Fatal("notification dedup must retain cluster events", merged)
	}
	snapshot, members := panelFixture(now)
	snapshot.Events = merged
	projected := panelSnapshot(snapshot, members, now)
	if len(projected.Events) != 2 || projected.Events[0].Kind != "notification" || projected.Events[1].Kind != "ownership" || projected.PollMS != 5000 {
		t.Fatal("Pi event or polling contract changed", projected)
	}
	raw, err := json.Marshal(projected)
	if err != nil || len(raw) > panelMaxBytes {
		t.Fatal("Pi payload exceeds contract")
	}
	if len(notificationEvents(meta, "deskb1x", now.Add(21*time.Second))) != 0 {
		t.Fatal("stale metadata retained")
	}
	meta["events"] = []map[string]any{{"id": "abcDEF123456", "time": now.Unix(), "message": strings.Repeat("x", 257)}}
	if len(notificationEvents(meta, "deskb1x", now)) != 0 {
		t.Fatal("oversize notification retained")
	}
}

func TestNtfyHealthProjectionExpiresWithoutChangingPiEventsContract(t *testing.T) {
	now := time.Now().UTC()
	snapshot, members := panelFixture(now)
	snapshot.Nodes[0].Components["ntfy"] = "ready"
	snapshot.Nodes[1].Components["ntfy"] = "unavailable"
	p := panelSnapshot(snapshot, members, now)
	if p.Nodes[0].Components["ntfy"] != "ready" || p.Nodes[1].Components["ntfy"] != "unavailable" || p.Nodes[2].Components["ntfy"] != "unknown" || p.Owners["xiaozhi"].Node == nil || p.PollMS != 5000 {
		t.Fatal("ntfy readiness, shared VIP or polling lost", p)
	}
	snapshot.At = now.Add(-staleAfter - time.Second)
	p = panelSnapshot(snapshot, members, now)
	if p.Nodes[0].Components["ntfy"] != "unknown" || p.Owners["xiaozhi"].Node != nil {
		t.Fatal("stale ntfy readiness or VIP retained")
	}
	raw, err := json.Marshal(p)
	if err != nil || len(raw) > panelMaxBytes {
		t.Fatal("Pi payload contract exceeded")
	}
}

func TestHostCPUExcludesGuestAndIOWait(t *testing.T) {
	a := parseCPU("cpu 10 0 10 60 20 0 0 0 100 0\n")
	b := parseCPU("cpu 20 0 20 120 40 0 0 0 200 0\n")
	value := cpuPercent(a, b)
	if value == nil || *value != 20 {
		t.Fatalf("expected 20%% host CPU, got %v", value)
	}
	if cpuPercent(cpuSample{}, b) != nil || cpuPercent(b, a) != nil {
		t.Fatal("first/reset samples must be unknown")
	}
}
func TestMemoryUsesAvailable(t *testing.T) {
	v := memoryPercent("MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 700 kB\n")
	if v == nil || *v != 30 {
		t.Fatal("cache is reclaimable, expected 30%")
	}
}
func TestStorageUsesAvailableBlocks(t *testing.T) {
	stat := syscall.Statfs_t{Blocks: 100, Bfree: 70, Bavail: 60}
	if value := storagePercent(stat); value == nil || *value != 33.3 {
		t.Fatalf("expected 33.3%% excluding reserved free blocks, got %v", value)
	}
	for _, stat := range []syscall.Statfs_t{
		{}, {Blocks: 100, Bfree: 100}, {Blocks: 100, Bfree: 101},
		{Blocks: 100, Bfree: 70, Bavail: 71},
	} {
		if storagePercent(stat) != nil {
			t.Fatalf("invalid or unusable filesystem counts accepted: %+v", stat)
		}
	}
}
func TestActivityRejectsStaleWrongBootAndNode(t *testing.T) {
	v := map[string]any{"protocol": "xiaozhi-worker-activity-v1", "worker_id": "deskb1x", "boot_id": "boot", "instance": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "monotonic": float64(99)}
	if !freshActivity(v, "boot", "deskb1x", "xiaozhi-worker-activity-v1", 3, 100) {
		t.Fatal("fresh fixture rejected")
	}
	for _, args := range [][2]string{{"old", "deskb1x"}, {"boot", "deskb2x"}} {
		if freshActivity(v, args[0], args[1], "xiaozhi-worker-activity-v1", 3, 100) {
			t.Fatal("invalid owner accepted")
		}
	}
	v["monotonic"] = float64(100.005)
	if !freshActivity(v, "boot", "deskb1x", "xiaozhi-worker-activity-v1", 3, 100) {
		t.Fatal("clock rounding must not discard fresh metadata")
	}
	v["monotonic"] = float64(99)
	if freshActivity(v, "boot", "deskb1x", "xiaozhi-worker-activity-v1", 3, 104) {
		t.Fatal("stale activity accepted")
	}
}
func TestOnlyConfiguredPeersCanReadAndNoWrites(t *testing.T) {
	d := &Dashboard{config: Config{Members: []Member{{ID: "deskb1x", Private: "10.10.10.11"}}}}
	for _, fixture := range []struct {
		method, path, remote string
		code                 int
	}{{"GET", "/api/cluster/status", "192.168.1.23:1234", 403}, {"POST", "/api/cluster/status", "10.10.10.11:1234", 405}, {"GET", "/api/cluster/status?url=http://other", "10.10.10.11:1234", 400}, {"GET", "/local", "10.10.10.11:1234", 200}, {"GET", "/other", "10.10.10.11:1234", 404}} {
		req := httptest.NewRequest(fixture.method, fixture.path, nil)
		req.RemoteAddr = fixture.remote
		response := httptest.NewRecorder()
		d.handle(response, req)
		if response.Code != fixture.code {
			t.Fatalf("%s %s got %d", fixture.method, fixture.path, response.Code)
		}
	}
}
func TestUnavailableNodeCannotKeepVIPOrActivity(t *testing.T) {
	m := Member{ID: "deskb1x", Management: "192.168.1.101"}
	n := unknown(m)
	if n.VIP["dns"] != nil || n.VIP["xiaozhi"] != nil || n.MQTT != nil || n.Activity["llm"] != nil {
		t.Fatal("unknown node claims ownership")
	}
	n.Online = true
	n.At = time.Now().Add(-21 * time.Second)
	if validateNode(n, m, time.Now()) {
		t.Fatal("stale node accepted")
	}
}
func TestEventsAreTransitionsBoundedAndSkipVoiceNoise(t *testing.T) {
	d := &Dashboard{config: Config{Node: "deskb1x"}, started: time.Now()}
	m := Member{ID: "deskb1x"}
	a := unknown(m)
	a.Online = true
	a.Components["core"] = "ready"
	b := a
	b.Activity = map[string]*int{}
	v := 1
	b.Activity["llm"] = &v
	d.observe(a, b)
	if len(d.events) != 0 {
		t.Fatal("voice job must not create cluster events")
	}
	for i := 0; i < 80; i++ {
		d.event(a, "node", "Node telemetry restored")
	}
	if len(d.events) != 64 {
		t.Fatal("history not bounded")
	}
	b.Online = false
	now := time.Now()
	d.observeAt(a, b, now)
	d.observeAt(b, b, now.Add(telemetryEventDelay))
	if d.events[63].Message != "Node telemetry unavailable" {
		t.Fatal("missing unavailability event")
	}
}

func TestEventReplicationIsBoundedAndDeduplicatesObservers(t *testing.T) {
	now := time.Now()
	events := []Event{{ID: "a", At: now, Node: "deskb2x", Kind: "node", Message: "Node telemetry unavailable"}, {ID: "b", At: now.Add(-time.Second), Node: "deskb2x", Kind: "node", Message: "Node telemetry unavailable"}, {ID: "a", At: now, Node: "deskb2x", Kind: "node", Message: "Node telemetry unavailable"}, {ID: "old", At: now.Add(-7 * time.Hour), Node: "deskb1x", Kind: "ownership", Message: "DNS VIP acquired"}}
	if got := mergeEvents(events, now); len(got) != 1 {
		t.Fatalf("expected one recent logical event, got %d", len(got))
	}
}

func TestRefreshingDesiredStateStillRequiresAValidatedSnapshot(t *testing.T) {
	cp := map[string]any{"protocol": "xiaozhi-control-plane-v1", "node_id": "deskb3x",
		"configuration":  map[string]any{"desired_revision": float64(11), "sync_status": "synced"},
		"reconciliation": map[string]any{"state": "refreshing", "last_success_at": time.Now().Add(-time.Minute).Format(time.RFC3339Nano)}}
	if desiredSync(cp, "deskb3x").State != "synced" {
		t.Fatal("validated snapshot was lost during refresh")
	}
	r := object(cp["reconciliation"])
	r["last_success_at"] = time.Now().Add(-10 * time.Minute).Format(time.RFC3339Nano)
	if desiredSync(cp, "deskb3x").State != "pending" {
		t.Fatal("stale reconciliation accepted")
	}
	r["error_code"] = "cloud_refresh_failed"
	if desiredSync(cp, "deskb3x").State != "failed" {
		t.Fatal("failed refresh accepted")
	}
}

func panelFixture(now time.Time) (Snapshot, []Member) {
	members := []Member{{ID: "deskb1x", Management: "192.168.1.101"}, {ID: "deskb2x", Management: "192.168.1.102"}, {ID: "deskb3x", Management: "192.168.1.103"}}
	zero, one := 0, 1
	yes, no := true, false
	cpu := 11.12345
	s := Snapshot{Protocol: protocol, At: now, Events: []Event{}, Firmware: Firmware{At: now, State: "offline"}}
	for i, m := range members {
		n := unknown(m)
		n.Online = true
		n.At = now
		n.Boot = "not-for-panel"
		n.CPU = &cpu
		n.VIP["xiaozhi"] = &no
		n.VIP["dns"] = &no
		if i == 0 {
			n.VIP["xiaozhi"] = &yes
		}
		if i == 1 {
			n.VIP["dns"] = &yes
		}
		n.Activity = map[string]*int{"asr": &zero, "llm": &zero, "tts": &one}
		n.Core = &zero
		n.MQTT = &zero
		n.Components = map[string]string{"worker": "ready", "core": "ready", "mqtt": "ready", "dns": "ready"}
		n.DNSHealth = DNSHealth{At: now, Mode: "adguard", Backends: []string{"deskb1x", "deskb2x", "deskb3x"}}
		s.Nodes = append(s.Nodes, n)
	}
	return s, members
}
func TestPausedVoicePreservesControlPlaneSyncAndDNS(t *testing.T) {
	now := time.Now()
	s, _ := panelFixture(now)
	n := &s.Nodes[0]
	yes := true
	n.Admission = map[string]*bool{"worker": &yes, "core": &yes, "mqtt": &yes}
	n.MonitoringReady = true
	sync := SyncStatus{State: "synced"}
	applyXiaozhiPause(n, sync, true, false)
	for _, key := range []string{"worker", "core", "mqtt"} {
		if n.Components[key] != "paused" || n.Admission[key] == nil || *n.Admission[key] {
			t.Fatalf("%s should be paused with node admission open: %+v", key, n)
		}
	}
	if *n.Core != 0 || *n.MQTT != 0 || *n.Activity["tts"] != 0 ||
		n.Components["dns"] != "ready" || n.Config["xiaozhi"].State != "synced" || !n.MaintenanceSupported {
		t.Fatalf("paused node retained stale voice activity or lost independent readiness: %+v", n)
	}
	if score, ok := monitorScore(*n, now); !ok || score != *n.CPU+20 {
		t.Fatalf("paused voice should leave a usable monitoring score with VIP cost: %v, %v", score, ok)
	}

	marker := map[string]any{"protocol": "desk-node-maintenance-v1", "node": n.ID,
		"boot_id": "current-boot", "expires": float64(now.Unix() + 30)}
	if maintenanceDraining(nil, n.ID, "current-boot", now) ||
		maintenanceDraining(marker, n.ID, "previous-boot", now) ||
		maintenanceDraining(marker, n.ID, "current-boot", now.Add(30*time.Second)) {
		t.Fatal("unrelated or expired maintenance marker closed admission")
	}
	draining := maintenanceDraining(marker, n.ID, "current-boot", now)
	applyXiaozhiPause(n, sync, true, draining)
	for _, key := range []string{"worker", "core", "mqtt"} {
		if n.Components[key] != "paused" || !*n.Admission[key] {
			t.Fatalf("paused node must still publish real maintenance for %s", key)
		}
	}
	if _, ok := monitorScore(*n, now); ok {
		t.Fatal("actual maintenance must exclude the node from monitoring placement")
	}
}

func TestPanelUsesCachedBoundedProjectionWithoutPrivateMetadata(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	for i := 0; i < 64; i++ {
		s.Events = append(s.Events, Event{At: now, Node: "deskb1x", Kind: "node", Message: strings.Repeat("x", 256)})
	}
	p := panelSnapshot(s, members, now)
	if p.State != "ready" || p.Protocol != panelProtocol || len(p.Nodes) != 3 || len(p.Events) <= 3 || len(p.Events) > 12 || *p.Owners["dns"].Node != "deskb2x" {
		t.Fatalf("invalid compact projection: %+v", p)
	}
	if *p.Nodes[0].CPU != 11.1 || *p.Nodes[0].Jobs.TTS != 1 {
		t.Fatal("metrics or actual job count lost")
	}
	raw, e := json.Marshal(p)
	if e != nil || len(raw) > panelMaxBytes {
		t.Fatal("panel exceeds device buffer")
	}
	for _, secret := range []string{"not-for-panel", "history_since", "observer", "worker_revision", "private", "client_url"} {
		if bytes.Contains(raw, []byte(secret)) {
			t.Fatalf("unnecessary private metadata %s", secret)
		}
	}
	// No HTTP client is provided: endpoint must not launch probes or peer reads.
	d := &Dashboard{config: Config{Members: members}, snapshot: s}
	r := httptest.NewRequest("GET", "/api/cluster/panel", nil)
	r.RemoteAddr = "127.0.0.1:1"
	w := httptest.NewRecorder()
	d.handle(w, r)
	if w.Code != 200 || w.Header().Get("Content-Type") != "application/json" || w.Header().Get("Cache-Control") != "no-store" || len(w.Body.Bytes()) > panelMaxBytes {
		t.Fatal("invalid cached panel response")
	}
}
func TestPanelStaleSnapshotClearsAllLiveClaims(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now.Add(-21 * time.Second))
	p := panelSnapshot(s, members, now)
	if p.State != "unavailable" || p.Owners["dns"].Node != nil || len(p.DNS.Eligible) != 0 || len(p.Events) != 0 {
		t.Fatal("stale global snapshot claims routing")
	}
	for _, n := range p.Nodes {
		if n.Online || n.CPU != nil || n.Jobs.TTS != nil || n.DNS != nil || n.VIP["xiaozhi"] != nil {
			t.Fatal("stale node values retained")
		}
	}
	d := &Dashboard{config: Config{Members: members}, snapshot: s}
	r := httptest.NewRequest("GET", "/api/cluster/panel", nil)
	r.RemoteAddr = "127.0.0.1:1"
	w := httptest.NewRecorder()
	d.handle(w, r)
	if w.Code != 503 || !strings.Contains(w.Body.String(), panelProtocol) {
		t.Fatal("stale response must be structured 503")
	}
}
func TestPanelPartialFailureAndConflictDoNotInventOwners(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	s.Nodes[1].At = now.Add(-21 * time.Second)
	p := panelSnapshot(s, members, now)
	if p.State != "degraded" || p.Nodes[1].Online || p.Nodes[1].DNS != nil || p.Owners["dns"].State != "unknown" || p.DNS.Mode != "unknown" {
		t.Fatal("unavailable DNS owner retained")
	}
	s, members = panelFixture(now)
	yes := true
	s.Nodes[2].VIP["dns"] = &yes
	p = panelSnapshot(s, members, now)
	if p.Owners["dns"].State != "conflict" || p.Owners["dns"].Node != nil || len(p.DNS.Eligible) != 0 {
		t.Fatal("duplicate owners silently selected")
	}
}
func TestPanelDNSFallbackAndStaleHealth(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	s.Nodes[1].DNSHealth.Mode = "fallback"
	s.Nodes[1].DNSHealth.Resolver = "1.1.1.1"
	p := panelSnapshot(s, members, now)
	if p.DNS.Mode != "fallback" || p.State != "degraded" || len(p.DNS.Eligible) != 0 || p.DNS.Resolver == nil {
		t.Fatal("fallback not explicit")
	}
	for _, n := range p.Nodes {
		if n.DNS == nil || *n.DNS {
			t.Fatal("fallback falsely shows filtering backends")
		}
	}
	s.Nodes[1].DNSHealth.At = now.Add(-31 * time.Second)
	p = panelSnapshot(s, members, now)
	if p.DNS.Mode != "unknown" || p.DNS.Resolver != nil {
		t.Fatal("stale DNS health retained")
	}
}
func TestPanelRouteRejectsWritesQueriesAndOtherClients(t *testing.T) {
	d := &Dashboard{}
	for _, f := range []struct {
		method, path, remote string
		code                 int
	}{{"POST", "/api/cluster/panel", "127.0.0.1:1", 405}, {"GET", "/api/cluster/panel?node=deskb1x", "127.0.0.1:1", 400}, {"GET", "/api/cluster/panel", "192.168.1.23:1", 403}, {"GET", "/api/cluster/panel/extra", "127.0.0.1:1", 404}} {
		r := httptest.NewRequest(f.method, f.path, nil)
		r.RemoteAddr = f.remote
		w := httptest.NewRecorder()
		d.handle(w, r)
		if w.Code != f.code {
			t.Fatalf("%s %s got %d", f.method, f.path, w.Code)
		}
	}
}

func TestPanelMetricRoundingCannotOverflow(t *testing.T) {
	value := math.MaxFloat64
	got := panelMetric(&value)
	if got == nil || math.IsInf(*got, 0) || math.IsNaN(*got) {
		t.Fatal("finite source must remain serializable")
	}
}

func TestTimelineSuppressesTransientPendingAndServiceFlaps(t *testing.T) {
	now := time.Now()
	s, _ := panelFixture(now)
	a := s.Nodes[0]
	revision := 11
	a.Config["xiaozhi"] = SyncStatus{State: "synced", Revision: &revision}
	d := &Dashboard{config: Config{Node: a.ID}, started: now}
	b := a
	b.At = now.Add(5 * time.Second)
	b.Config = map[string]SyncStatus{"xiaozhi": {State: "pending", Revision: &revision}}
	b.Components = map[string]string{"worker": "unavailable"}
	d.observe(a, b)
	c := a
	c.At = now.Add(10 * time.Second)
	d.observe(b, c)
	if len(d.events) != 0 {
		t.Fatalf("transient refresh/health created noise: %+v", d.events)
	}
	b.At = now.Add(15 * time.Second)
	d.observe(c, b)
	b.At = now.Add(45 * time.Second)
	d.observe(b, b)
	if len(d.events) != 2 {
		t.Fatalf("persistent failures must be logged: %+v", d.events)
	}
	for _, e := range d.events {
		if e.From == "" || e.To == "" || e.Subject == "" {
			t.Fatal("transition missing context")
		}
	}
	c.At = now.Add(50 * time.Second)
	d.observe(b, c)
	if len(d.events) != 4 {
		t.Fatal("recovery must follow published failures")
	}
}
func TestTimelineNewRevisionAndFailureAreImmediate(t *testing.T) {
	now := time.Now()
	s, _ := panelFixture(now)
	a := s.Nodes[0]
	one, two := 11, 12
	a.Config["xiaozhi"] = SyncStatus{State: "synced", Revision: &one}
	b := a
	b.Config = map[string]SyncStatus{"xiaozhi": {State: "pending", Revision: &two}}
	d := &Dashboard{config: Config{Node: a.ID}, started: now}
	d.observe(a, b)
	if len(d.events) != 1 || !strings.Contains(d.events[0].From, "revision 11") || !strings.Contains(d.events[0].To, "revision 12") {
		t.Fatal("new revision missing")
	}
	c := b
	c.Config = map[string]SyncStatus{"xiaozhi": {State: "failed", Revision: &two}}
	d.observe(b, c)
	if len(d.events) != 2 {
		t.Fatal("explicit apply failure must be immediate")
	}
}
func TestTimelineDetectsRebootAfterUnavailableSample(t *testing.T) {
	now := time.Now()
	s, m := panelFixture(now)
	a := s.Nodes[0]
	d := &Dashboard{config: Config{Node: a.ID}, started: now}
	d.observe(Node{}, a)
	offline := unknown(m[0])
	d.observe(a, offline)
	b := a
	b.Boot = "different-boot"
	d.observe(offline, b)
	reboot := 0
	for _, e := range d.events {
		if e.Message == "Node reboot detected" {
			reboot++
			if strings.Contains(e.From, a.Boot) || strings.Contains(e.To, b.Boot) {
				t.Fatal("boot identities leaked")
			}
		}
	}
	if reboot != 1 {
		t.Fatal("reboot lost across telemetry interruption")
	}
}

func TestTelemetryEventDebounceUsesObserverTime(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	a := s.Nodes[0]
	offline := unknown(members[0])
	offline.At = now.Add(-time.Hour) // Retained stale time must not short-circuit debounce.
	d := &Dashboard{config: Config{Node: "deskb2x"}, started: now}
	d.observeAt(a, offline, now)
	d.observeAt(offline, offline, now.Add(25*time.Second))
	if len(d.events) != 0 || offline.Online {
		t.Fatal("brief loss logged, or health made falsely available")
	}
	d.observeAt(offline, a, now.Add(26*time.Second))
	if len(d.events) != 0 {
		t.Fatal("unpublished dip emitted recovery")
	}
	// A new loss starts its own window, rather than accumulating separate dips.
	d.observeAt(a, offline, now.Add(35*time.Second))
	d.observeAt(offline, offline, now.Add(60*time.Second))
	if len(d.events) != 0 {
		t.Fatal("debounce did not reset after healthy sample")
	}
	d.observeAt(offline, offline, now.Add(65*time.Second))
	d.observeAt(offline, offline, now.Add(70*time.Second))
	if len(d.events) != 1 || d.events[0].From != "Online" || d.events[0].To != "Unavailable" {
		t.Fatalf("persistent loss not logged exactly once: %+v", d.events)
	}
	d.observeAt(offline, a, now.Add(75*time.Second))
	d.observeAt(a, a, now.Add(80*time.Second))
	if len(d.events) != 2 || d.events[1].Message != "Node telemetry restored" {
		t.Fatal("confirmed recovery not logged exactly once")
	}
}
func TestInitialDiscoveryDoesNotCreateTelemetryRecovery(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	a := s.Nodes[0]
	d := &Dashboard{config: Config{Node: "deskb2x"}, started: now}
	u := unknown(members[0])
	d.observeAt(Node{}, u, now)
	d.observeAt(u, u, now.Add(time.Minute))
	d.observeAt(u, a, now.Add(2*time.Minute))
	if len(d.events) != 0 {
		t.Fatalf("initial discovery created false recovery: %+v", d.events)
	}
}
func TestCollectorRestartDistinguishedFromNodeReboot(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	a := s.Nodes[0]
	first, second, third := now.Add(-time.Hour), now.Add(-time.Minute), now
	a.CollectorStarted = &first
	d := &Dashboard{config: Config{Node: "deskb2x"}, started: now}
	d.observeAt(Node{}, a, now)
	u := unknown(members[0])
	d.observeAt(a, u, now.Add(5*time.Second))
	b := a
	b.CollectorStarted = &second
	d.observeAt(u, b, now.Add(25*time.Second))
	d.observeAt(b, b, now.Add(26*time.Second))
	if len(d.events) != 1 || d.events[0].Subject != "telemetry_collector" || d.events[0].Message != "Telemetry collector restarted" {
		t.Fatalf("brief collector restart mislabeled: %+v", d.events)
	}
	c := b
	c.Boot = "new-boot"
	c.CollectorStarted = &third
	d.observeAt(b, c, now.Add(time.Minute))
	if len(d.events) != 2 || d.events[1].Message != "Node reboot detected" {
		t.Fatalf("node reboot mislabeled as collector restart: %+v", d.events)
	}
}
func TestCollectorMetadataValidationAndLegacyCompatibility(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	n := s.Nodes[0]
	if !validateNode(n, members[0], now) {
		t.Fatal("legacy node without collector timestamp rejected")
	}
	storage := 42.0
	n.Storage = &storage
	if !validateNode(n, members[0], now) {
		t.Fatal("valid storage percentage rejected")
	}
	for _, invalid := range []float64{-1, 101, math.NaN(), math.Inf(1)} {
		n.Storage = &invalid
		if validateNode(n, members[0], now) {
			t.Fatalf("invalid storage percentage accepted: %v", invalid)
		}
	}
	n.Storage = nil
	started := now.Add(-24 * time.Hour)
	n.CollectorStarted = &started
	if !validateNode(n, members[0], now) {
		t.Fatal("valid long-running collector rejected")
	}
	future := now.Add(time.Minute)
	n.CollectorStarted = &future
	if validateNode(n, members[0], now) {
		t.Fatal("future collector timestamp accepted")
	}
	zero := time.Time{}
	n.CollectorStarted = &zero
	if validateNode(n, members[0], now) {
		t.Fatal("invalid zero collector timestamp accepted")
	}
}

type unavailableTelemetryTransport struct{}

func (unavailableTelemetryTransport) RoundTrip(*http.Request) (*http.Response, error) {
	return nil, errors.New("simulated peer telemetry timeout")
}
func TestTelemetryDebounceDoesNotRetainStaleOwnerOrActivity(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	d := &Dashboard{config: Config{Node: members[2].ID, Members: members, Port: 8010},
		started: now, local: s.Nodes[2], snapshot: s,
		client: &http.Client{Transport: unavailableTelemetryTransport{}}}
	d.aggregate(context.Background())
	for _, n := range d.snapshot.Nodes[:2] {
		if n.Online || n.VIP["dns"] != nil || n.VIP["xiaozhi"] != nil || n.Activity["tts"] != nil {
			t.Fatalf("failed peer still claims live state during debounce: %+v", n)
		}
	}
	if len(d.snapshot.Events) != 0 {
		t.Fatal("first failed read created timeline noise")
	}
	p := panelSnapshot(d.snapshot, members, time.Now())
	if p.Owners["dns"].Node != nil || p.Owners["xiaozhi"].Node != nil || p.State != "degraded" {
		t.Fatal("compact API retained stale ownership during debounce")
	}
}

func TestVPNReadinessRejectsStaleWrongBootAndMalformedSnapshots(t *testing.T) {
	now := time.Now()
	v := map[string]any{"protocol": "desk-vpn-status-v1", "node": "deskb1x", "boot_id": "boot", "observed_at": now.Format(time.RFC3339Nano), "ready": true}
	if r := vpnReadiness(v, "boot", "deskb1x", now); r == nil || !*r {
		t.Fatal("fresh probe missing")
	}
	for key, bad := range map[string]any{"node": "deskb2x", "boot_id": "old", "protocol": "other", "ready": "true", "observed_at": now.Add(-21 * time.Second).Format(time.RFC3339Nano)} {
		original := v[key]
		v[key] = bad
		if vpnReadiness(v, "boot", "deskb1x", now) != nil {
			t.Fatalf("accepted invalid %s", key)
		}
		v[key] = original
	}
	v["ready"] = false
	if r := vpnReadiness(v, "boot", "deskb1x", now); r == nil || *r {
		t.Fatal("failed probe became ready")
	}
}
func TestPanelVPNOwnerProjectionAndConflict(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	yes, no := true, false
	for i := range s.Nodes {
		s.Nodes[i].VIP["vpn"] = &no
		s.Nodes[i].VPNReady = &yes
	}
	s.Nodes[2].VIP["vpn"] = &yes
	p := panelSnapshot(s, members, now)
	if p.Owners["vpn"].Node == nil || *p.Owners["vpn"].Node != "deskb3x" || p.Nodes[2].VPNReady == nil || !*p.Nodes[2].VPNReady {
		t.Fatal("VPN owner lost")
	}
	s.Nodes[0].VIP["vpn"] = &yes
	if panelSnapshot(s, members, now).Owners["vpn"].State != "conflict" {
		t.Fatal("duplicate VPN owner hidden")
	}
}

func TestPanelMonitoringPreferenceUsesFreshUIOwnerAndReadyTarget(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	s.Nodes[0].MonitoringPreferred = "deskb3x"
	s.Nodes[1].MonitoringPreferred = "deskb2x"
	s.Nodes[2].MonitoringReady = true
	p := panelSnapshot(s, members, now)
	if p.MonitoringPreferred == nil || *p.MonitoringPreferred != "deskb3x" || p.Nodes[2].MonitoringReady == nil || !*p.Nodes[2].MonitoringReady {
		t.Fatal("Monitoring preference must come from the current UI owner")
	}
	s.Nodes[2].MonitoringReady = false
	if panelSnapshot(s, members, now).MonitoringPreferred != nil {
		t.Fatal("Unavailable hub advertised as preferred")
	}
	s.Nodes[2].MonitoringReady = true
	s.Nodes[0].At = now.Add(-time.Minute)
	if panelSnapshot(s, members, now).MonitoringPreferred != nil {
		t.Fatal("Stale UI owner retained monitoring preference")
	}
	s.Nodes[0].At = now
	s.Nodes[2].At = now.Add(-time.Minute)
	if panelSnapshot(s, members, now).MonitoringPreferred != nil {
		t.Fatal("Stale target advertised as preferred")
	}
	s.Nodes[2].At = now
	yes := true
	s.Nodes[1].VIP["xiaozhi"] = &yes
	if panelSnapshot(s, members, now).MonitoringPreferred != nil {
		t.Fatal("Conflicting UI owners advertised a monitoring preference")
	}
}

func TestPanelNetworkProjectionKeepsFreshOwnerAndBoundedReplicaMetadata(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	for i := range s.Nodes {
		state := "standby"
		if i == 0 {
			state = "active"
		}
		s.Nodes[i].Network = &NetworkStatus{State: state, Sync: "synced", At: now.Add(-time.Second),
			Subnet: "192.168.1.0/24", ScanMinutes: 1, ScanSchedule: "*/1 * * * *", VoterReady: true,
			Revision: &NetworkRevision{Term: 33, Node: "deskb1x", Sequence: 40}}
	}
	p := panelSnapshot(s, members, now)
	if p.Owners["network"].Node == nil || *p.Owners["network"].Node != "deskb1x" || p.Nodes[1].Network.State != "standby" || *p.Nodes[0].Network.AgeMS != 1000 {
		t.Fatalf("Network owner or replica data lost: %+v", p)
	}
	for i := 0; i < 3; i++ {
		s.Events = append(s.Events, Event{At: now, Node: "deskb1x", Kind: "node", Message: strings.Repeat("x", 256)})
		s.Nodes[i].Network.ScanSchedule = strings.Repeat("*", 128)
	}
	raw, err := json.Marshal(panelSnapshot(s, members, now))
	if err != nil || len(raw) > panelMaxBytes {
		t.Fatal("Network exceeded the existing 8 KiB panel budget")
	}
	s.Nodes[1].Network.State = "active"
	if panelSnapshot(s, members, now).Owners["network"].State != "conflict" {
		t.Fatal("Duplicate Network owner hidden")
	}
	s.Nodes[1].Network.State = "standby"
	s.Nodes[0].Network.VoterReady = false
	if panelSnapshot(s, members, now).Owners["network"].State != "unknown" {
		t.Fatal("Warming owner advertised")
	}
	s.Nodes[0].Network.VoterReady = true
	s.Nodes[0].Network.At = now.Add(-15 * time.Second)
	p = panelSnapshot(s, members, now)
	if p.Owners["network"].State != "unknown" || p.Nodes[0].Network != nil || !p.Nodes[0].Online {
		t.Fatal("Stale Network must disappear without hiding healthy node telemetry")
	}
	s.Nodes[0].At = now.Add(-time.Minute)
	s.Nodes[0].Network.At = now
	if panelSnapshot(s, members, now).Nodes[0].Network != nil {
		t.Fatal("Offline node retained Network claims")
	}
}

func TestValidateNodeAcceptsVPNComponentAndRejectsUnknownFields(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	n := s.Nodes[0]
	for _, state := range []string{"ready", "unavailable", "unknown"} {
		n.Components["vpn"] = state
		if !validateNode(n, members[0], now) {
			t.Fatalf("valid VPN component %s rejected", state)
		}
	}
	n.Components["vpn"] = "unvalidated"
	if validateNode(n, members[0], now) {
		t.Fatal("arbitrary VPN state accepted")
	}
	delete(n.Components, "vpn")
	n.Components["unexpected"] = "ready"
	if validateNode(n, members[0], now) {
		t.Fatal("unknown component accepted")
	}
}

func TestHealthRequiresValidLocalSnapshotButSurvivesPeerOutage(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	d := &Dashboard{config: Config{Members: members}, member: members[0], local: s.Nodes[0], snapshot: s}
	d.local.Components["vpn"] = "ready"
	request := func() int {
		r := httptest.NewRequest("GET", "/health", nil)
		r.RemoteAddr = members[0].Private + ":1234"
		w := httptest.NewRecorder()
		d.handle(w, r)
		return w.Code
	}
	if request() != 200 {
		t.Fatal("valid VPN collector not ready")
	}
	d.snapshot.Nodes[1] = unknown(members[1])
	d.snapshot.Nodes[2] = unknown(members[2])
	if request() != 200 {
		t.Fatal("peer outage removed healthy dashboard from HA")
	}
	d.local.Components["vpn"] = "unexpected"
	if request() != 503 {
		t.Fatal("self-rejected telemetry passed rollout health")
	}
}

func TestHomeAssistantMetadata(t *testing.T) {
	now := time.Now()
	meta := map[string]any{"protocol": "desk-homeassistant-v1", "node": "deskb1x", "observed_at": float64(now.Unix()), "checkpoint_at": float64(now.Add(-time.Minute).Unix()), "state": "active", "ready": true, "sync": "synced", "checkpoint_revision": float64(2), "pending_disk_changes": true}
	h := homeAssistantMetadata(meta, "deskb1x", now)
	if h == nil || h.Revision != 2 || !h.Ready || h.Pending == nil || !*h.Pending {
		t.Fatal("valid state lost")
	}
	for _, key := range []string{"protocol", "node", "state", "checkpoint_revision", "observed_at", "ready"} {
		copy := map[string]any{}
		for k, v := range meta {
			copy[k] = v
		}
		copy[key] = "invalid"
		if homeAssistantMetadata(copy, "deskb1x", now) != nil {
			t.Fatal("invalid metadata accepted", key)
		}
	}
	meta["state"] = "standby"
	if homeAssistantMetadata(meta, "deskb1x", now) != nil {
		t.Fatal("standby claimed ready")
	}
	meta["ready"] = false
	meta["observed_at"] = float64(now.Add(-20 * time.Second).Unix())
	if homeAssistantMetadata(meta, "deskb1x", now) != nil {
		t.Fatal("stale metadata accepted")
	}
}

func TestPanelHomeAssistantProjectionFreshnessConflictAndBudget(t *testing.T) {
	now := time.Now()
	s, members := panelFixture(now)
	pending := true
	for i := range s.Nodes {
		s.Nodes[i].HomeAssistant = &HomeAssistantStatus{State: "standby", Sync: "synced", Revision: 9, At: now, CheckpointAt: now.Add(-time.Minute)}
	}
	s.Nodes[2].HomeAssistant.State = "active"
	s.Nodes[2].HomeAssistant.Ready = true
	s.Nodes[2].HomeAssistant.Pending = &pending
	p := panelSnapshot(s, members, now)
	if p.Owners["homeassistant"].Node == nil || *p.Owners["homeassistant"].Node != "deskb3x" || p.Nodes[2].HomeAssistant.Pending == nil || !*p.Nodes[2].HomeAssistant.Pending {
		t.Fatal("HA owner/pending lost")
	}
	raw, err := json.Marshal(p)
	if err != nil || len(raw) > panelMaxBytes {
		t.Fatal("HA projection exceeds bounded API")
	}
	s.Nodes[1].HomeAssistant.State = "starting"
	if panelSnapshot(s, members, now).Owners["homeassistant"].State != "conflict" {
		t.Fatal("Conflicting HA ownership hidden")
	}
	s.Nodes[1].HomeAssistant.State = "standby"
	s.Nodes[2].HomeAssistant.At = now.Add(-15 * time.Second)
	p = panelSnapshot(s, members, now)
	if p.Nodes[2].HomeAssistant != nil || p.Owners["homeassistant"].State != "unknown" || !p.Nodes[2].Online {
		t.Fatal("HA freshness must expire independently")
	}
	s.Nodes[2].HomeAssistant.At = now
	s.Nodes[2].At = now.Add(-time.Minute)
	if panelSnapshot(s, members, now).Nodes[2].HomeAssistant != nil {
		t.Fatal("Offline node retained HA claim")
	}
}

// No external device is contacted; exercise real HTTP/JSON handling and scheduling.
type firmwareTransport struct {
	calls int
	body  string
	code  int
	err   error
}

func (f *firmwareTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	f.calls++
	if req.URL.String() != "http://192.168.1.128:8080/api/status/system" {
		return nil, errors.New("unexpected firmware URL")
	}
	if f.err != nil {
		return nil, f.err
	}
	return &http.Response{StatusCode: f.code, Body: io.NopCloser(strings.NewReader(f.body)), Header: http.Header{}}, nil
}
func TestFirmwareBackoffAndMQTTWake(t *testing.T) {
	now := time.Now().UTC()
	transport := &firmwareTransport{code: 503}
	d := &Dashboard{config: Config{ClientURL: "http://192.168.1.128:8080/"}, client: &http.Client{Transport: transport}}
	probe := func(seconds int, count int) {
		at := now.Add(time.Duration(seconds) * time.Second)
		d.probeFirmware(context.Background(), []Node{{ID: "deskb2x", Online: true, At: at, MQTT: &count}}, at)
	}
	probe(0, 0)
	probe(14, 0)
	if transport.calls != 1 {
		t.Fatal("first retry was not delayed", transport.calls)
	}
	probe(15, 0)
	probe(30, 0)
	if transport.calls != 3 || d.firmware.State != "offline" || !d.firmwareNext.Equal(now.Add(3630*time.Second)) {
		t.Fatal("three failures did not back off for an hour", transport.calls, d.firmwareNext)
	}
	probe(60, 0)
	probe(3629, 0)
	if transport.calls != 3 {
		t.Fatal("offline device still polled", transport.calls)
	}
	probe(3630, 0)
	if transport.calls != 4 {
		t.Fatal("hourly fallback missing", transport.calls)
	}
	// Peer MQTT count rising wakes a probe before the deadline; a sustained count
	// must not cause repeated probes. This also works while admission is paused.
	probe(3635, 1)
	probe(3640, 1)
	if transport.calls != 5 {
		t.Fatal("MQTT edge was missed or treated as a level", transport.calls)
	}
	// A brief invalid peer sample must not reset the last valid connection count.
	at := now.Add(3645 * time.Second)
	count := 2
	d.probeFirmware(context.Background(), []Node{{ID: "deskb2x", Online: true, At: now, MQTT: &count}}, at)
	d.probeFirmware(context.Background(), []Node{{ID: "deskb2x", Online: false, At: at, MQTT: &count}}, at)
	d.probeFirmware(context.Background(), []Node{{ID: "deskb2x", Online: true, At: at}}, at)
	if transport.calls != 5 {
		t.Fatal("invalid peer woke probe")
	}
	transport.code = 200
	transport.body = `{"version":"1.2","ip":"192.168.1.128","uptime_sec":4,"server_connected":false}`
	probe(3650, 2)
	if transport.calls != 6 || d.firmware.State != "online" || d.firmware.Connected == nil || *d.firmware.Connected || d.firmwareFailures != 0 {
		t.Fatal("successful reconnect did not reset backoff", d.firmware)
	}
	probe(3664, 2)
	probe(3665, 2)
	if transport.calls != 7 {
		t.Fatal("successful device lost 15s cadence", transport.calls)
	}
	probe(3666, 0) // Observe a disconnect.
	probe(3667, 1) // Another connect wakes even while health was online.
	if transport.calls != 8 {
		t.Fatal("second MQTT edge missed")
	}
}
func TestFirmwareFailuresAndDisabledProbe(t *testing.T) {
	for _, f := range []firmwareTransport{
		{code: 200, body: `{"version":"1","ip":"192.168.1.129","uptime_sec":3}`},
		{code: 200, body: `{"version":"1","ip":"192.168.1.128","uptime_sec":-1}`},
		{code: 200, body: `{"ip":"192.168.1.128","uptime_sec":3}`},
		{code: 200, body: `not json`}, {err: errors.New("timeout")},
	} {
		d := &Dashboard{config: Config{ClientURL: "http://192.168.1.128:8080/"}, client: &http.Client{Transport: &f}}
		at := time.Now().UTC()
		for i := 0; i < 4; i++ {
			d.probeFirmware(context.Background(), nil, at.Add(time.Duration(i)*15*time.Second))
		}
		if f.calls != 3 || d.firmware.State != "offline" || d.firmwareFailures != 3 {
			t.Fatal("invalid response bypassed backoff", f.calls, d.firmware)
		}
	}
	f := &firmwareTransport{}
	d := &Dashboard{client: &http.Client{Transport: f}}
	d.probeFirmware(context.Background(), nil, time.Now())
	if f.calls != 0 {
		t.Fatal("disabled probe issued HTTP request")
	}
}

// collect must actually use both fresh local MQTT and the cached peer sample.
type firmwareCollectorTransport struct {
	firmware firmwareTransport
	mqtt     int
}

func (f *firmwareCollectorTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.URL.Hostname() == "192.168.1.128" {
		return f.firmware.RoundTrip(req)
	}
	body := `{}`
	if req.URL.Host == "10.10.10.11:8007" {
		body = fmt.Sprintf(`{"gateway_id":"deskb1x","status":"ready","active_mqtt_connections":%d}`, f.mqtt)
	}
	return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(body)), Header: http.Header{}}, nil
}
func TestCollectorWiresFirmwareWakeFromLocalAndPeerMQTT(t *testing.T) {
	f := &firmwareCollectorTransport{firmware: firmwareTransport{code: 503}}
	d := &Dashboard{member: Member{ID: "deskb1x", Private: "10.10.10.11"}, config: Config{Node: "deskb1x", ClientURL: "http://192.168.1.128:8080/"}, client: &http.Client{Transport: f}, slowAt: time.Now(), firmwareNext: time.Now().Add(time.Hour), firmwareFailures: 3}
	d.collect(context.Background())
	if f.firmware.calls != 0 {
		t.Fatal("collector ignored backoff")
	}
	f.mqtt = 1
	d.collect(context.Background())
	if f.firmware.calls != 1 {
		t.Fatal("local MQTT did not wake probe")
	}
	d.collect(context.Background())
	if f.firmware.calls != 1 {
		t.Fatal("same local count kept waking probe")
	}
	count := 1
	d.snapshot.Nodes = []Node{{ID: "deskb2x", Online: true, At: time.Now(), MQTT: &count}}
	d.collect(context.Background())
	if f.firmware.calls != 2 {
		t.Fatal("peer MQTT did not wake probe")
	}
	d.collect(context.Background())
	if f.firmware.calls != 2 {
		t.Fatal("same peer count kept waking probe")
	}
}

func TestPanelOmitsLegacyAquariumOwnership(t *testing.T) {
	now := time.Now()
	snapshot, members := panelFixture(now)
	yes := true
	snapshot.Nodes[0].VIP["aquarium"] = &yes
	snapshot.Events = mergeEvents([]Event{{ID: "legacy", Kind: "ownership", Subject: "aquarium", At: now}}, now)
	raw, err := json.Marshal(panelSnapshot(snapshot, members, now))
	if err != nil || len(raw) > panelMaxBytes || bytes.Contains(raw, []byte("aquarium")) || len(snapshot.Events) != 0 {
		t.Fatalf("invalid panel projection: %v %s", err, raw)
	}
}

type aquariumTransport func(*http.Request) (*http.Response, error)

func (transport aquariumTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	return transport(req)
}

func TestAquariumCacheSharesConcurrentViewsAndExpires(t *testing.T) {
	var calls atomic.Int32
	started, release := make(chan struct{}), make(chan struct{})
	d := Dashboard{member: Member{ID: "deskb1x", Private: "10.1.0.1"}}
	d.client = &http.Client{Transport: aquariumTransport(func(req *http.Request) (*http.Response, error) {
		if calls.Add(1) == 1 {
			close(started)
			<-release
		}
		raw := fmt.Sprintf(`{"devices":[{"device":"bar_light","area":"aquarium","available":true,"state":"available","observed_at":%d,"observed":{"light":{"on":true}}}]}`, time.Now().Unix())
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(raw))}, nil
	})}
	read := func(view string) float64 {
		path := aquariumPath
		if view != "" {
			path += "?view=" + view
		}
		req := httptest.NewRequest(http.MethodGet, path, nil)
		req.RemoteAddr = "127.0.0.1:1234"
		w := httptest.NewRecorder()
		d.handle(w, req)
		var data struct {
			ObservedAt float64 `json:"observed_at"`
		}
		if err := json.Unmarshal(w.Body.Bytes(), &data); err != nil || w.Code != http.StatusOK ||
			w.Header().Get("Cache-Control") != "no-store" || data.ObservedAt == 0 {
			t.Errorf("view %q: status %d, headers %v, JSON error %v", view, w.Code, w.Header(), err)
		}
		return data.ObservedAt
	}
	observations := make(chan float64, 1)
	go func() { observations <- read("devices") }()
	<-started
	var peers sync.WaitGroup
	other := make(chan float64, 9)
	for _, view := range []string{"today", "devices", "schedules", "", "today", "schedules", "devices", "", "today"} {
		peers.Add(1)
		go func() {
			defer peers.Done()
			other <- read(view)
		}()
	}
	close(release)
	first := <-observations
	peers.Wait()
	close(other)
	for got := range other {
		if got != first {
			t.Fatalf("mixed observations within one cache entry: %v and %v", first, got)
		}
	}
	if calls.Load() != 1 {
		t.Fatalf("concurrent views performed %d probes", calls.Load())
	}
	time.Sleep(2 * time.Second)
	if next := read("devices"); next <= first || calls.Load() != 2 {
		t.Fatalf("stale observation after 2 seconds: %v after %v (%d calls)", next, first, calls.Load())
	}
}

func TestAquariumCacheInvalidatesPeersWithInflightRead(t *testing.T) {
	writer := Member{ID: "deskb1x", Private: "10.1.0.1"}
	peer := Member{ID: "deskb2x", Private: "10.1.0.2"}
	members := []Member{writer, peer}
	started, release := make(chan struct{}), make(chan struct{})
	peerDashboard := Dashboard{config: Config{Node: peer.ID, Members: members}, member: peer}
	var calls atomic.Int32
	peerDashboard.client = &http.Client{Transport: aquariumTransport(func(req *http.Request) (*http.Response, error) {
		if calls.Add(1) == 1 {
			close(started)
			<-release
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"devices":[{"device":"bar_light","area":"aquarium"}]}`))}, nil
	})}
	writerDashboard := Dashboard{config: Config{Node: writer.ID, Members: members, Port: 8010}, aquariumRead: &aquariumRead{}}
	writerDashboard.client = &http.Client{Transport: aquariumTransport(func(req *http.Request) (*http.Response, error) {
		if req.URL.Host != "10.1.0.2:8010" || req.URL.Path != aquariumInvalidatePath || req.Method != http.MethodPost {
			t.Errorf("unexpected peer request %s %s", req.Method, req.URL)
		}
		req.RemoteAddr = writer.Private + ":1234"
		w := httptest.NewRecorder()
		peerDashboard.handle(w, req)
		if w.Code != http.StatusNoContent {
			t.Errorf("peer invalidation failed: %d", w.Code)
		}
		return w.Result(), nil
	})}
	inflight := peerDashboard.readAquarium()
	<-started
	peerDashboard.aquariumMu.Lock()
	inflight.expires = time.Now().Add(-time.Millisecond)
	peerDashboard.aquariumMu.Unlock()
	if peerDashboard.readAquarium() != inflight {
		t.Fatal("an expired in-flight cache entry spawned a duplicate owner probe")
	}
	writerDashboard.invalidateAquariumPeers(context.Background())
	close(release)
	<-inflight.ready
	newRead := peerDashboard.readAquarium()
	<-newRead.ready
	if writerDashboard.aquariumRead != nil || inflight == newRead || calls.Load() != 2 {
		t.Fatal("invalidation reused an old observation")
	}
}

func TestAquariumEndpointReadsLocalThenFallsBack(t *testing.T) {
	_, members := panelFixture(time.Now())
	for i := range members {
		members[i].Private = fmt.Sprintf("10.1.0.%d", i+1)
	}
	for _, tc := range []struct {
		name   string
		status int
		calls  []string
	}{
		{"local", http.StatusOK, []string{"10.1.0.2"}},
		{"fallback", http.StatusOK, []string{"10.1.0.2", "10.1.0.1", "10.1.0.3"}},
		{"unavailable", http.StatusServiceUnavailable, []string{"10.1.0.2", "10.1.0.1", "10.1.0.3"}},
		{"peer schedules", http.StatusOK, []string{"10.1.0.2", "10.1.0.3"}},
		{"fresh owner power", http.StatusOK, []string{"10.1.0.2", "10.1.0.3"}},
		{"owner recovers unknown", http.StatusOK, []string{"10.1.0.2", "10.1.0.3"}},
		{"older owner power", http.StatusOK, []string{"10.1.0.2", "10.1.0.3"}},
		{"changed lease", http.StatusOK, []string{"10.1.0.2", "10.1.0.3"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var calls []string
			sampleTime := time.Now().Unix()
			d := Dashboard{config: Config{Members: members}, member: members[1]}
			d.client = &http.Client{Transport: aquariumTransport(func(req *http.Request) (*http.Response, error) {
				deadline, ok := req.Context().Deadline()
				if !ok || time.Until(deadline) > aquariumProbeTimeout || req.URL.Port() != "20227" ||
					req.URL.Path != "/status" || req.Method != http.MethodGet {
					t.Fatalf("unexpected probe: %s %s with deadline %v", req.Method, req.URL, deadline)
				}
				host := req.URL.Hostname()
				calls = append(calls, host)
				if len(calls) > len(tc.calls) {
					t.Fatalf("unexpected probe %s after %v", host, tc.calls)
				}
				if tc.name == "unavailable" || tc.name == "fallback" && host == members[1].Private {
					return nil, context.DeadlineExceeded
				}
				payload := `{"devices":[]}`
				if tc.name != "fallback" || host == members[2].Private {
					owner := members[1].ID
					if tc.name != "local" {
						owner = members[2].ID
					}
					generation := "private-lease"
					metadata := `,"metadata":{"power":{"schedule_status":"local_fields","timers":[{"enabled":true,"at":"21:00","action":"off"}]}}`
					if host == members[1].Private && owner != members[1].ID {
						metadata = ""
					} else if tc.name == "changed lease" {
						generation = "replacement-lease"
					}
					stamp, on := sampleTime, true
					if host == members[2].Private && (tc.name == "fresh owner power" || tc.name == "older owner power") {
						on = false
						if tc.name == "older owner power" {
							stamp -= 5
						}
					}
					payload = fmt.Sprintf(`{"devices":[{"device":"bar_light","area":"aquarium","owner":%q,"generation":%q,"state":"available","available":true,"observed_at":%d,"observed":{"light":{"on":%t}}%s}]}`,
						owner, generation, stamp, on, metadata)
					if tc.name == "owner recovers unknown" && host == members[1].Private {
						payload = fmt.Sprintf(`{"devices":[{"device":"bar_light","area":"aquarium","owner":%q,"generation":%q,"state":"unknown","available":false}]}`, owner, generation)
					}
				}
				return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader(payload))}, nil
			})}
			req := httptest.NewRequest("GET", "/api/cluster/aquarium", nil)
			req.RemoteAddr = "127.0.0.1:1234"
			response := httptest.NewRecorder()
			d.handle(response, req)
			if response.Code != tc.status || strings.Join(calls, ",") != strings.Join(tc.calls, ",") ||
				response.Header().Get("Cache-Control") != "no-store" {
				t.Fatalf("status=%d calls=%v headers=%v", response.Code, calls, response.Header())
			}
			var snapshot AquariumSnapshot
			raw := response.Body.Bytes()
			if err := json.Unmarshal(raw, &snapshot); err != nil || len(snapshot.Devices) != 5 ||
				bytes.Contains(raw, []byte("private-lease")) || bytes.Contains(raw, []byte("owner")) {
				t.Fatalf("invalid public snapshot %v: %s", err, raw)
			}
			device := snapshot.Devices[0]
			wantState := "On"
			if tc.status == http.StatusServiceUnavailable {
				wantState = "Unavailable"
			} else if tc.name == "fresh owner power" {
				wantState = "Off"
			}
			if device.State != wantState {
				t.Fatalf("unexpected observation %+v", device)
			}
			wantTimers := 1
			if tc.status == http.StatusServiceUnavailable || tc.name == "changed lease" {
				wantTimers = 0
			}
			if len(device.Timers) != wantTimers {
				t.Fatalf("unexpected schedule %+v", device)
			}
		})
	}
}

func TestAquariumProjectionFreshnessAndScheduleAllowlist(t *testing.T) {
	const now = 1800.0
	var payload map[string]any
	err := json.Unmarshal([]byte(`{"devices":[
		{"device":"bar_light","area":"aquarium","owner":"private","observed_at":1785.01,"available":true,"state":"available","observed":{"light":{"on":false,"color":"#112233"}},"metadata":{"light":{"schedule_status":"local_fields","timers":[{"enabled":false,"at":"08:00","color":"#112233","brightness":0,"deviceid":"secret"},{"enabled":true,"color":"red","brightness":101},{"enabled":1}]}}},
		{"device":"biotope_leds","area":"aquarium","observed_at":1785,"available":true,"state":"available","observed":{"power":true}},
		{"device":"aquarium_uv","area":"aquarium","observed_at":1799,"available":true,"state":"available","observed":{"power":true},"metadata":{"power":{"schedule_status":"cloud","schedule_updated_at":1169,"timers":[{"enabled":true}]}}},
		{"device":"dosing","area":"aquarium","observed_at":1799,"available":true,"state":"available","observed":{"channel_1":false,"channel_2":true},"metadata":{"channel_1":{"schedule_status":"local_fields","timers":[{"enabled":true}]},"channel_2":{"schedule_status":"cloud","schedule_updated_at":1170,"timers":[{"enabled":true,"channel":"channel_2","at":"30 20 * * *","repeat":"cron","timezone":"UTC","action":"on"}]}}},
		{"device":"co2_reactor","area":"workshop","observed_at":1799,"available":true,"state":"available","observed":{"power":true}},
		{"device":"printer_3d","area":"aquarium","observed_at":1799,"available":true,"state":"available","observed":{"power":true}}
	]}`), &payload)
	if err != nil {
		t.Fatal(err)
	}
	devices := projectAquarium(aquariumRows(payload), now).Devices
	for i, want := range []string{"Off", "Stale", "On", "On", "Unavailable"} {
		if devices[i].State != want {
			t.Errorf("%s state = %s, want %s", devices[i].ID, devices[i].State, want)
		}
	}
	if channels := devices[3].Channels; len(channels) != 4 || channels["channel_1"] != "Off" ||
		channels["channel_2"] != "On" || channels["channel_3"] != "Unknown" || channels["channel_4"] != "Unknown" {
		t.Errorf("unexpected dosing state: %v", channels)
	}
	light := devices[0].Timers
	if len(light) != 2 || light[0].Enabled || light[0].Brightness == nil || *light[0].Brightness != 0 ||
		light[0].Color != "#112233" || light[1].Color != "" || light[1].Brightness != nil {
		t.Fatalf("invalid light schedule: %+v", light)
	}
	if len(devices[2].Timers) != 1 || devices[2].ScheduleStatus != "cloud_stale" ||
		len(devices[3].Timers) != 1 || devices[3].Timers[0].Channel != "channel_2" {
		t.Fatal("wrong cloud schedule freshness or selection", devices)
	}
	raw, _ := json.Marshal(devices)
	for _, key := range []string{"owner", "deviceid", "secret", "private", "printer_3d"} {
		if bytes.Contains(raw, []byte(key)) {
			t.Errorf("%q escaped the allowlist: %s", key, raw)
		}
	}
}

func TestAquariumKeepsStaleTimersOnlyInSchedulesView(t *testing.T) {
	for _, stamp := range []float64{1199, 0, 1201} {
		device := AquariumDevice{ID: "aquarium_uv", State: "On"}
		device.setSchedule(map[string]any{"metadata": map[string]any{"power": map[string]any{
			"schedule_status": "cloud_stale", "schedule_updated_at": stamp,
			"timers": []any{map[string]any{"at": "06:00", "action": "off", "enabled": true}},
		}}}, 1200)
		snapshot := AquariumSnapshot{Devices: []AquariumDevice{device}}
		schedule := filterAquariumView(snapshot, "schedules")["devices"].([]map[string]any)[0]
		timers := schedule["timers"].([]AquariumTimer)
		if schedule["schedule_status"] != "cloud_stale" || schedule["schedule_state"] != "Schedule stale" ||
			(stamp == 1199 && (len(timers) != 1 || timers[0].At != "06:00")) ||
			(stamp != 1199 && len(timers) != 0) {
			t.Fatalf("wrong stale schedule for stamp %v: %#v", stamp, schedule)
		}
		for _, view := range []string{"today", "devices"} {
			row := filterAquariumView(snapshot, view)["devices"].([]map[string]any)[0]
			if row["timers"] != nil || row["state"] != "On" {
				t.Fatalf("%s used a stale timer or changed live power: %#v", view, row)
			}
		}
	}
}

func aquariumToggleRequest(body string) *http.Request {
	r := httptest.NewRequest(http.MethodPost, "http://192.168.1.186"+aquariumTogglePath, strings.NewReader(body))
	r.RemoteAddr = "127.0.0.1:1234"
	r.Header.Set("Origin", "http://192.168.1.186")
	r.Header.Set("Content-Type", "application/json")
	return r
}

func TestAquariumToggleRejectsUnexpectedRequestsBeforeDial(t *testing.T) {
	const valid = `{"device":"aquarium_uv","on":true}`
	for _, tc := range []struct {
		name   string
		body   string
		edit   func(*http.Request)
		status int
	}{
		{"get", valid, func(r *http.Request) { r.Method = http.MethodGet }, 405},
		{"source", valid, func(r *http.Request) { r.RemoteAddr = "192.168.1.42:1234" }, 403},
		{"no origin", valid, func(r *http.Request) { r.Header.Del("Origin") }, 403},
		{"null origin", valid, func(r *http.Request) { r.Header.Set("Origin", "null") }, 403},
		{"external origin", valid, func(r *http.Request) { r.Header.Set("Origin", "https://example.com") }, 403},
		{"rebound host", valid, func(r *http.Request) { r.Host = "example.com"; r.Header.Set("Origin", "http://example.com") }, 403},
		{"duplicate origin", valid, func(r *http.Request) { r.Header.Add("Origin", "http://192.168.1.186") }, 403},
		{"cross-site", valid, func(r *http.Request) { r.Header.Set("Sec-Fetch-Site", "cross-site") }, 403},
		{"same-site", valid, func(r *http.Request) { r.Header.Set("Sec-Fetch-Site", "same-site") }, 403},
		{"form", valid, func(r *http.Request) { r.Header.Set("Content-Type", "application/x-www-form-urlencoded") }, 415},
		{"duplicate content type", valid, func(r *http.Request) { r.Header.Add("Content-Type", "text/plain") }, 415},
		{"query", valid, func(r *http.Request) { r.URL.RawQuery = "on=1" }, 400},
		{"workshop", `{"device":"printer_3d","on":true}`, nil, 400},
		{"colour", `{"device":"bar_light","on":true,"color":"#aabbcc"}`, nil, 400},
		{"bad channel", `{"device":"dosing","channel":"channel_5","on":true}`, nil, 400},
		{"missing channel", `{"device":"dosing","on":true}`, nil, 400},
		{"extra channel", `{"device":"co2_reactor","channel":"power","on":true}`, nil, 400},
		{"null channel", `{"device":"co2_reactor","channel":null,"on":true}`, nil, 400},
		{"nonboolean", `{"device":"aquarium_uv","on":1}`, nil, 400},
		{"null", `{"device":"aquarium_uv","on":null}`, nil, 400},
		{"duplicate field", `{"device":"aquarium_uv","on":true,"on":false}`, nil, 400},
		{"trailing object", valid + " {}", nil, 400},
		{"oversized", valid + strings.Repeat(" ", 512), nil, 400},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := aquariumToggleRequest(tc.body)
			if tc.edit != nil {
				tc.edit(r)
			}
			response := httptest.NewRecorder()
			(&Dashboard{}).handle(response, r)
			if response.Code != tc.status || response.Header().Get("Cache-Control") != "no-store" {
				t.Fatalf("response status=%d headers=%v body=%s", response.Code, response.Header(), response.Body)
			}
			if tc.status == 405 && response.Header().Get("Allow") != "POST" {
				t.Fatalf("wrong Allow header: %v", response.Header())
			}
		})
	}
}

func TestAquariumToggleUsesOneLocalSubmissionAndRequiresMatchingReadBack(t *testing.T) {
	path := filepath.Join(t.TempDir(), "submit.sock")
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	d := Dashboard{aquariumSocket: path}
	for _, tc := range []struct {
		reply     string
		wantState string
		status    int
	}{
		{`{"state":"confirmed","on":false,"error":"private"}`, "confirmed", 200},
		{`{"state":"confirmed","on":true}`, "unknown", 504},
		{`{"state":"mismatch"}`, "mismatch", 409},
		{`{"state":"writes_disabled"}`, "writes_disabled", 503},
	} {
		_ = listener.SetDeadline(time.Now().Add(time.Second))
		posted := make(chan string, 1)
		go func() {
			conn, err := listener.AcceptUnix()
			if err != nil {
				posted <- err.Error()
				return
			}
			defer conn.Close()
			_ = conn.SetDeadline(time.Now().Add(time.Second))
			var body json.RawMessage
			if err := json.NewDecoder(conn).Decode(&body); err != nil {
				posted <- err.Error()
				return
			}
			posted <- string(body)
			_, _ = io.WriteString(conn, tc.reply)
		}()
		body := `{"device":"dosing","channel":"channel_4","on":false}`
		r := aquariumToggleRequest(body)
		r.Host = "cluster.huynm.dev"
		r.Header.Set("Origin", "https://cluster.huynm.dev")
		r.Header.Set("X-Forwarded-Proto", "https")
		r.Header.Set("Sec-Fetch-Site", "same-origin")
		response := httptest.NewRecorder()
		cache := &aquariumRead{}
		d.aquariumRead = cache
		d.handle(response, r)
		if got := <-posted; got != body {
			t.Fatalf("unexpected local submission: %s", got)
		}
		var result aquariumToggleResult
		if err := json.Unmarshal(response.Body.Bytes(), &result); err != nil || response.Code != tc.status ||
			result.State != tc.wantState || strings.Contains(response.Body.String(), "private") {
			t.Fatalf("unexpected response %d: %s (%v)", response.Code, response.Body, err)
		}
		if tc.status == 200 && (result.On == nil || *result.On) || tc.status != 200 && (result.On != nil || result.Error == "") {
			t.Fatalf("unexpected read-back result %+v", result)
		}
		invalidated := tc.wantState == "confirmed" || tc.wantState == "unknown" || tc.wantState == "mismatch"
		if invalidated && d.aquariumRead != nil || !invalidated && d.aquariumRead != cache {
			t.Fatalf("unexpected cache state after toggle returned %d", tc.status)
		}
	}
	_ = listener.SetDeadline(time.Now().Add(20 * time.Millisecond))
	if extra, err := listener.AcceptUnix(); err == nil {
		extra.Close()
		t.Fatal("unexpected second local submission")
	}
}

func TestAquariumReusesMetadataForSameOwnerGeneration(t *testing.T) {
	d := &Dashboard{}
	start := time.Unix(1000, 0)
	meta := map[string]any{"power": map[string]any{"schedule_status": "cloud"}}
	row := func(gen string, m any) map[string]map[string]any {
		r := map[string]any{"owner": "deskb3x", "generation": gen, "available": true}
		if m != nil {
			r["metadata"] = m
		}
		return map[string]map[string]any{"aquarium_uv": r}
	}
	d.reuseAquariumMetadata(row("g1", meta), start)
	rows := row("g1", nil)
	d.reuseAquariumMetadata(rows, start.Add(time.Minute))
	if rows["aquarium_uv"]["metadata"] == nil {
		t.Fatal("metadata not reused for same owner and generation")
	}
	rows = row("g2", nil)
	d.reuseAquariumMetadata(rows, start.Add(time.Minute))
	if rows["aquarium_uv"]["metadata"] != nil {
		t.Fatal("metadata reused across generations")
	}
	rows = row("g1", nil)
	d.reuseAquariumMetadata(rows, start.Add(aquariumMetaTTL+time.Second))
	if rows["aquarium_uv"]["metadata"] != nil {
		t.Fatal("metadata reused after TTL")
	}
}

func TestAquariumViewFields(t *testing.T) {
	snapshot := AquariumSnapshot{Version: 1, ObservedAt: 123, WriteEnabled: true, Devices: []AquariumDevice{
		{ID: "dosing", State: "On", Channels: map[string]string{"channel_1": "Off"}, ScheduleStatus: "fresh"},
		{ID: "co2_reactor", State: "On"},
	}}
	for _, view := range []string{"today", "devices", "schedules"} {
		t.Run(view, func(t *testing.T) {
			data := filterAquariumView(snapshot, view)
			rows := data["devices"].([]map[string]any)
			if len(rows) != 1 || rows[0]["id"] != "dosing" || data["observed_at"] != float64(123) {
				t.Fatal(data)
			}
			if (data["write_enabled"] != nil) != (view == "devices") ||
				(rows[0]["channels"] != nil) != (view == "devices") ||
				(rows[0]["state"] != nil) == (view == "schedules") ||
				(rows[0]["schedule_status"] != nil) != (view == "schedules") {
				t.Fatal(data)
			}
		})
	}
	for _, query := range []string{"view=feeding", "view=today&view=devices", "days=30"} {
		r := httptest.NewRequest(http.MethodGet, aquariumPath+"?"+query, nil)
		r.RemoteAddr = "127.0.0.1:1234"
		w := httptest.NewRecorder()
		(&Dashboard{}).handle(w, r)
		if w.Code != 400 {
			t.Fatal(query, w.Code)
		}
	}
}

func TestAquariumLogValidationAndOrigin(t *testing.T) {
	for _, tc := range []struct {
		method, suffix, body, origin, site string
		status                             int
	}{
		{"PUT", "/feeder", `{"feeds":{}}`, "http://192.168.1.186", "same-origin", 400},
		{"PUT", "/feeder", `{"feeds":[],"extra":true}`, "http://192.168.1.186", "same-origin", 400},
		{"PUT", "/feeder", `{"feeds":[]}`, "https://other.example", "same-origin", 403},
		{"POST", "/water", `{}`, "http://192.168.1.186", "same-site", 403},
		{"POST", "/water", `null`, "http://192.168.1.186", "same-origin", 400},
		{"DELETE", "/water/invalid", "", "http://192.168.1.186", "same-origin", 400},
		{"GET", "/water?days=2", "", "", "", 400},
		{"GET", "/water?days=1&days=7", "", "", "", 400},
		{"POST", "/feeder", `{}`, "http://192.168.1.186", "same-origin", 405},
		{"DELETE", "/water/0123456789abcdef0123456789abcdef", "", "http://192.168.1.186", "same-origin", 503},
	} {
		r := aquariumToggleRequest(tc.body)
		r.Method = tc.method
		r.URL, _ = r.URL.Parse(aquariumPath + tc.suffix)
		r.Header.Set("Origin", tc.origin)
		r.Header.Set("Sec-Fetch-Site", tc.site)
		w := httptest.NewRecorder()
		(&Dashboard{}).handle(w, r)
		if w.Code != tc.status || w.Header().Get("Cache-Control") != "no-store" {
			t.Errorf("%s %s: got %d, want %d (%s)", tc.method, tc.suffix, w.Code, tc.status, w.Body)
		}
	}
}

func TestAquariumLogSocketValidationAndQuorum(t *testing.T) {
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: filepath.Join(t.TempDir(), "aquarium.sock"), Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	dashboard := Dashboard{aquariumSocket: listener.Addr().String()}
	for _, tc := range []struct {
		method, suffix, body, command, reply string
		status                               int
	}{
		{"PUT", "/feeder", `{"feeds":[{"time":"12:30"}]}`, "feeder put", `{"state":"rejected","status":400,"error":"Invalid feed."}`, 400},
		{"PUT", "/feeder", `{"feeds":[]}`, "feeder put", `{"state":"ok","data":{"feeds":[]},"replicas":1}`, 503},
		{"PUT", "/feeder", `{"feeds":[]}`, "feeder put", `{"state":"rejected","status":503,"error":"Aquarium needs two nodes to save."}`, 503},
		{"PUT", "/feeder", `{"feeds":[]}`, "feeder put", `{"state":"ok","data":{"feeds":[]},"replicas":2}`, 200},
		{"POST", "/water", `{"date":"2026-12-04","ph":11}`, "water add", `{"state":"rejected","status":400,"error":"Enter a valid ph measurement."}`, 400},
		{"POST", "/water", `{"date":"2026-12-04","ph":null}`, "water add", `{"state":"ok","data":{"date":"2026-12-04"},"replicas":2}`, 201},
		{"PUT", "/water/0123456789abcdef0123456789abcdef", `{"date":"2026-12-04","ph":null}`, "water update", `{"state":"ok","data":{},"replicas":2}`, 200},
		{"DELETE", "/water/0123456789abcdef0123456789abcdef", "", "water delete", `{"state":"ok","data":{},"replicas":2}`, 200},
		{"GET", "/water?days=7", "", "water list", `{"state":"ok","data":[]}`, 200},
	} {
		_ = listener.SetDeadline(time.Now().Add(2 * time.Second))
		received := make(chan string, 1)
		go func() {
			conn, err := listener.AcceptUnix()
			if err != nil {
				received <- err.Error()
				return
			}
			defer conn.Close()
			_ = conn.SetDeadline(time.Now().Add(time.Second))
			var body json.RawMessage
			if err := json.NewDecoder(conn).Decode(&body); err != nil {
				received <- err.Error()
				return
			}
			received <- string(body)
			_, _ = io.WriteString(conn, tc.reply)
		}()
		r := aquariumToggleRequest(tc.body)
		r.Method = tc.method
		r.URL, _ = r.URL.Parse(aquariumPath + tc.suffix)
		w := httptest.NewRecorder()
		cache := &aquariumRead{}
		dashboard.aquariumRead = cache
		dashboard.handle(w, r)
		body := <-received
		if w.Code != tc.status || !strings.Contains(body, `"command":"`+tc.command+`"`) ||
			(tc.method == http.MethodGet && !strings.Contains(body, `"days":7`)) {
			t.Errorf("%s %s: command %s, response %d %s", tc.method, tc.suffix, body, w.Code, w.Body)
		}
		invalidated := tc.method != http.MethodGet && tc.status < 300
		if invalidated && dashboard.aquariumRead != nil || !invalidated && dashboard.aquariumRead != cache {
			t.Errorf("unexpected cache state after %s %s returned %d", tc.method, tc.suffix, w.Code)
		}
	}
}

func TestAquariumConfirmedReadUsesOwnerOrShortLivedOverlay(t *testing.T) {
	writer := Member{ID: "deskb1x", Private: "10.1.0.1"}
	owner := Member{ID: "deskb2x", Private: "10.1.0.2"}
	for _, tc := range []struct {
		name, want                        string
		ownerOn, newer, timedOut, expired bool
	}{
		{name: "older owner sample", want: "On"},
		{name: "probe timeout", want: "On", timedOut: true},
		{name: "owner caught up", want: "On", ownerOn: true},
		{name: "owner changed again", want: "Off", newer: true},
		{name: "confirmation expired", want: "Off", expired: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			d := Dashboard{config: Config{Node: writer.ID, Members: []Member{writer, owner}}, member: writer}
			confirmed := time.Now().Add(-time.Second)
			if tc.expired {
				confirmed = confirmed.Add(-aquariumConfirmWindow)
			}
			on, channel := true, "channel_3"
			entry := aquariumExpectation{
				aquariumToggle: aquariumToggle{Device: "dosing", Channel: &channel, On: &on},
				ConfirmedAt:    confirmed, Until: confirmed.Add(aquariumConfirmWindow),
			}
			var ownerProbes int
			d.client = &http.Client{Transport: aquariumTransport(func(req *http.Request) (*http.Response, error) {
				power := false
				stamp := aquariumTimestamp(confirmed.Add(-time.Second))
				channelStamp := stamp
				if req.URL.Hostname() == owner.Private {
					ownerProbes++
					if tc.timedOut {
						return nil, context.DeadlineExceeded
					}
					power = tc.ownerOn
					if tc.newer {
						channelStamp = aquariumTimestamp(confirmed.Add(time.Millisecond))
					}
				}
				// Regular reads would skip the direct probe because metadata is present.
				raw := fmt.Sprintf(`{"write_enabled":true,"devices":[{"device":"dosing","area":"aquarium",
					"owner":%q,"generation":"gen","available":true,"state":"available","observed_at":%f,
					"observed_at_by_capability":{"channel_3":%f},"observed":{"channel_3":%t,"channel_4":false},"metadata":{}}]}`,
					owner.ID, stamp, channelStamp, power)
				return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(raw))}, nil
			})}
			d.invalidateAquarium(&entry)
			start := time.Now()
			read := d.readAquarium()
			<-read.ready
			for _, dev := range read.snapshot.Devices {
				if dev.ID == "dosing" {
					if dev.Channels["channel_3"] != tc.want || dev.Channels["channel_4"] != "Off" {
						t.Fatalf("wanted %s for channel_3 only: %+v", tc.want, dev.Channels)
					}
				}
			}
			if tc.expired {
				if ownerProbes != 0 {
					t.Fatal("expired confirmation forced a probe")
				}
			} else if ownerProbes != 1 || read.expires.After(start.Add(310*time.Millisecond)) {
				t.Fatalf("owner probes=%d, cache duration=%v", ownerProbes, read.expires.Sub(start))
			}
			if tc.newer && d.hasAquariumExpectation(entry) {
				t.Fatal("newer contrary sample did not retire the overlay")
			}
		})
	}
}

func TestAquariumConfirmationReplicatesWithBoundedBudget(t *testing.T) {
	writer := Member{ID: "deskb1x", Private: "10.1.0.1"}
	peer := Member{ID: "deskb2x", Private: "10.1.0.2"}
	members := []Member{writer, peer}
	d := Dashboard{config: Config{Node: writer.ID, Members: members, Port: 8010}}
	p := Dashboard{config: Config{Node: peer.ID, Members: members}, aquariumRead: &aquariumRead{}}
	on := false
	now := time.Now()
	entry := aquariumExpectation{aquariumToggle: aquariumToggle{Device: "aquarium_uv", On: &on}, ConfirmedAt: now, Until: now.Add(aquariumConfirmWindow)}
	d.client = &http.Client{Transport: aquariumTransport(func(req *http.Request) (*http.Response, error) {
		deadline, ok := req.Context().Deadline()
		if !ok || time.Until(deadline) > 150*time.Millisecond || req.URL.Path != aquariumInvalidatePath ||
			req.Header.Get("Content-Type") != "application/json" {
			t.Error("unexpected peer request or deadline")
		}
		req.RemoteAddr = writer.Private + ":4321"
		w := httptest.NewRecorder()
		p.handle(w, req)
		if w.Code != http.StatusNoContent {
			t.Errorf("peer replied %d: %s", w.Code, w.Body)
		}
		return w.Result(), nil
	})}
	d.invalidateAquariumPeers(context.Background(), &entry)
	if !d.hasAquariumExpectation(entry) || !p.hasAquariumExpectation(entry) || p.aquariumRead != nil {
		t.Fatal("confirmation was not installed and cached peer read removed")
	}
	raw, _ := json.Marshal(entry)
	for _, bad := range []struct {
		address, body string
		code          int
	}{
		{"127.0.0.1:4321", string(raw), http.StatusForbidden},
		{writer.Private + ":4321", string(raw) + " {}", http.StatusBadRequest},
	} {
		req := httptest.NewRequest(http.MethodPost, aquariumInvalidatePath, strings.NewReader(bad.body))
		req.RemoteAddr = bad.address
		w := httptest.NewRecorder()
		p.handle(w, req)
		if w.Code != bad.code {
			t.Errorf("request from %s returned %d, want %d", bad.address, w.Code, bad.code)
		}
	}
}
