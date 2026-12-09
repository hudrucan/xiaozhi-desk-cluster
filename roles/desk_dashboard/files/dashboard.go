// Cluster overview, aquarium power controls and cameras. Standard library only.
package main

import (
	"bufio"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"mime"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const protocol = "desk-cluster-status-v1"
const interval = 5 * time.Second
const staleAfter = 20 * time.Second

type Member struct {
	ID         string `json:"id"`
	Private    string `json:"private"`
	Management string `json:"management"`
}
type Config struct {
	Node                string   `json:"node"`
	Port                int      `json:"port"`
	Members             []Member `json:"members"`
	ClientURL           string   `json:"client_url,omitempty"`
	MonitoringPlacement bool     `json:"monitoring_placement,omitempty"`
}
type Firmware struct {
	URL       string    `json:"url"`
	State     string    `json:"state"`
	At        time.Time `json:"observed_at"`
	Connected *bool     `json:"server_connected,omitempty"`
}
type SyncStatus struct {
	State          string `json:"state"`
	Revision       *int   `json:"revision"`
	WorkerRevision *int   `json:"worker_revision,omitempty"`
	CoreRevision   *int   `json:"core_revision,omitempty"`
}
type NetworkRevision struct {
	Term     int    `json:"term"`
	Node     string `json:"node"`
	Sequence int    `json:"sequence"`
}
type NetworkStatus struct {
	State        string           `json:"state"`
	Sync         string           `json:"sync"`
	Revision     *NetworkRevision `json:"revision,omitempty"`
	At           time.Time        `json:"observed_at"`
	Subnet       string           `json:"subnet"`
	ScanMinutes  int              `json:"scan_minutes"`
	ScanSchedule string           `json:"scan_schedule,omitempty"`
	VoterReady   bool             `json:"voter_ready"`
}

func validNetwork(n *NetworkStatus) bool {
	if n == nil {
		return true
	}
	if n.State != "active" && n.State != "starting" && n.State != "standby" {
		return false
	}
	if n.Sync != "synced" && n.Sync != "pending" {
		return false
	}
	if n.At.IsZero() || n.Subnet != "192.168.1.0/24" || n.ScanMinutes < 0 || n.ScanMinutes > 60 || len(n.ScanSchedule) > 128 || strings.ContainsAny(n.ScanSchedule, "\r\n\x00") {
		return false
	}
	r := n.Revision
	return r == nil || (r.Term >= 0 && r.Term <= 1000000000 && r.Sequence >= 0 && r.Sequence <= 1000000000 && (r.Node == "deskb1x" || r.Node == "deskb2x" || r.Node == "deskb3x"))
}

// Only bounded public metadata is read; stale Network state does not hide node telemetry.
func networkMetadata(meta map[string]any, node string, now time.Time) *NetworkStatus {
	stamp, ok := meta["observed_at"].(float64)
	if !ok || math.IsNaN(stamp) || math.IsInf(stamp, 0) || meta["protocol"] != "desk-network-v1" || meta["node"] != node {
		return nil
	}
	age := float64(now.UnixNano())/1e9 - stamp
	if age < -5 || age >= 15 {
		return nil
	}
	ready, ok := meta["voter_ready"].(bool)
	if !ok {
		return nil
	}
	state, _ := meta["state"].(string)
	sync, _ := meta["sync"].(string)
	subnet, _ := meta["subnet"].(string)
	scan := number(meta["scan_minutes"])
	schedule, _ := meta["scan_schedule"].(string)
	if scan == nil {
		return nil
	}
	result := &NetworkStatus{State: state, Sync: sync, At: time.Unix(0, int64(stamp*1e9)).UTC(), Subnet: subnet, ScanMinutes: *scan, ScanSchedule: schedule, VoterReady: ready}
	if meta["revision"] != nil {
		r, ok := meta["revision"].([]any)
		if !ok || len(r) != 3 {
			return nil
		}
		term, seq := number(r[0]), number(r[2])
		owner, ok := r[1].(string)
		if term == nil || seq == nil || !ok {
			return nil
		}
		result.Revision = &NetworkRevision{Term: *term, Node: owner, Sequence: *seq}
	}
	if !validNetwork(result) {
		return nil
	}
	return result
}

type HomeAssistantStatus struct {
	State        string    `json:"state"`
	Sync         string    `json:"sync"`
	Ready        bool      `json:"ready"`
	Revision     int       `json:"checkpoint_revision"`
	CheckpointAt time.Time `json:"checkpoint_at"`
	Pending      *bool     `json:"pending_disk_changes"`
	At           time.Time `json:"observed_at"`
}

func validHomeAssistant(h *HomeAssistantStatus) bool {
	if h == nil {
		return true
	}
	if h.State != "active" && h.State != "starting" && h.State != "checkpointing" && h.State != "standby" {
		return false
	}
	return (h.Sync == "synced" || h.Sync == "pending") && h.Revision >= 0 && h.Revision <= 1000000000 && !h.At.IsZero() && !h.CheckpointAt.IsZero() && (!h.Ready || h.State == "active")
}
func homeAssistantMetadata(meta map[string]any, node string, now time.Time) *HomeAssistantStatus {
	stamp, ok := meta["observed_at"].(float64)
	if !ok || math.IsNaN(stamp) || math.IsInf(stamp, 0) || meta["protocol"] != "desk-homeassistant-v1" || meta["node"] != node {
		return nil
	}
	age := float64(now.UnixNano())/1e9 - stamp
	if age < -5 || age >= 15 {
		return nil
	}
	revision := number(meta["checkpoint_revision"])
	checkpoint, ok := meta["checkpoint_at"].(float64)
	if !ok || math.IsNaN(checkpoint) || math.IsInf(checkpoint, 0) || checkpoint <= 0 || checkpoint > stamp+5 || revision == nil {
		return nil
	}
	state, _ := meta["state"].(string)
	syncState, _ := meta["sync"].(string)
	ready, ok := meta["ready"].(bool)
	if !ok {
		return nil
	}
	var pending *bool
	if v, ok := meta["pending_disk_changes"].(bool); ok {
		pending = &v
	}
	h := &HomeAssistantStatus{State: state, Sync: syncState, Ready: ready, Revision: *revision, CheckpointAt: time.Unix(0, int64(checkpoint*1e9)).UTC(), Pending: pending, At: time.Unix(0, int64(stamp*1e9)).UTC()}
	if !validHomeAssistant(h) {
		return nil
	}
	return h
}

type Node struct {
	HomeAssistant        *HomeAssistantStatus  `json:"homeassistant,omitempty"`
	Protocol             string                `json:"protocol"`
	ID                   string                `json:"id"`
	IP                   string                `json:"ip"`
	Boot                 string                `json:"boot_id"`
	At                   time.Time             `json:"observed_at"`
	CollectorStarted     *time.Time            `json:"collector_started_at,omitempty"`
	Online               bool                  `json:"online"`
	VIP                  map[string]*bool      `json:"vip"`
	VPNReady             *bool                 `json:"vpn_ready"`
	MQTT                 *int                  `json:"mqtt"`
	Core                 *int                  `json:"core"`
	Sessions             map[string]int        `json:"sessions"`
	Activity             map[string]*int       `json:"activity"`
	CPU                  *float64              `json:"cpu"`
	Memory               *float64              `json:"memory"`
	Storage              *float64              `json:"storage,omitempty"`
	Temp                 *float64              `json:"temperature"`
	Uptime               *float64              `json:"uptime_seconds"`
	DNSHealth            DNSHealth             `json:"dns_health"`
	MaintenanceSupported bool                  `json:"maintenance_supported"`
	Admission            map[string]*bool      `json:"admission"`
	Connections          map[string]*int       `json:"connections"`
	DNSRate              *float64              `json:"dns_queries_per_second"`
	Protection           *bool                 `json:"dns_protection"`
	Components           map[string]string     `json:"components"`
	Config               map[string]SyncStatus `json:"configuration"`
	Events               []Event               `json:"events,omitempty"`
	ServiceRoles         map[string]string     `json:"service_roles,omitempty"`
	MonitoringPreferred  string                `json:"monitoring_preferred,omitempty"`
	MonitoringReady      bool                  `json:"monitoring_ready,omitempty"`
	Network              *NetworkStatus        `json:"network,omitempty"`
}
type DNSProbe struct {
	State   string    `json:"state"`
	Latency *float64  `json:"probe_latency_ms,omitempty"`
	At      time.Time `json:"observed_at"`
}
type DNSHealth struct {
	At       time.Time `json:"observed_at"`
	Mode     string    `json:"mode"`
	Backends []string  `json:"eligible_backends"`
	Resolver string    `json:"fallback_resolver,omitempty"`
	Local    DNSProbe  `json:"local"`
	IPv4     DNSProbe  `json:"ipv4"`
	IPv6     DNSProbe  `json:"ipv6"`
}

func dnsSkip(data []byte, offset int) (int, error) {
	for labels := 0; labels < 128; labels++ {
		if offset >= len(data) {
			return 0, errors.New("short DNS name")
		}
		size := int(data[offset])
		offset++
		if size == 0 {
			return offset, nil
		}
		if size&0xc0 == 0xc0 {
			if offset >= len(data) {
				break
			}
			return offset + 1, nil
		}
		if size > 63 || offset+size > len(data) {
			break
		}
		offset += size
	}
	return 0, errors.New("invalid DNS name")
}
func dnsMetadata(data, query []byte) (int, error) {
	if len(data) < 12 || len(data) > 4096 || !bytes.Equal(data[:2], query[:2]) {
		return 0, errors.New("invalid DNS reply")
	}
	flags := binary.BigEndian.Uint16(data[2:4])
	if flags&0x8000 == 0 || flags&0x7a0f != 0 || binary.BigEndian.Uint16(data[4:6]) != 1 {
		return 0, errors.New("DNS not successful")
	}
	pos, e := dnsSkip(data, 12)
	if e != nil || pos+4 > len(data) || !bytes.Equal(data[12:pos+4], query[12:]) {
		return 0, errors.New("DNS question mismatch")
	}
	pos += 4
	count := int(binary.BigEndian.Uint16(data[6:8]))
	if count > 16 {
		return 0, errors.New("oversize DNS answers")
	}
	for i := 0; i < count; i++ {
		pos, e = dnsSkip(data, pos)
		if e != nil || pos+10 > len(data) {
			break
		}
		kind, cls, length := binary.BigEndian.Uint16(data[pos:pos+2]), binary.BigEndian.Uint16(data[pos+2:pos+4]), int(binary.BigEndian.Uint16(data[pos+8:pos+10]))
		pos += 10
		if pos+length > len(data) {
			break
		}
		if kind == 16 && cls == 1 && length > 0 && int(data[pos]) == length-1 {
			text := string(data[pos+1 : pos+length])
			if strings.HasPrefix(text, "desk-dns-v1:") {
				mask, err := strconv.Atoi(strings.TrimPrefix(text, "desk-dns-v1:"))
				if err == nil && mask >= 0 && mask <= 15 {
					return mask, nil
				}
			}
		}
		pos += length
	}
	return 0, errors.New("DNS metadata missing")
}
func probeDNS(ctx context.Context, address, network string) (DNSProbe, int) {
	result := DNSProbe{State: "unavailable", At: time.Now().UTC()}
	query := make([]byte, 12)
	if _, e := rand.Read(query[:2]); e != nil {
		return result, 0
	}
	binary.BigEndian.PutUint16(query[2:4], 0x100)
	binary.BigEndian.PutUint16(query[4:6], 1)
	for _, label := range strings.Split("status.desk-dns.test", ".") {
		query = append(query, byte(len(label)))
		query = append(query, []byte(label)...)
	}
	query = append(query, 0, 0, 16, 0, 1)
	started := time.Now()
	dialer := net.Dialer{Timeout: 800 * time.Millisecond}
	conn, e := dialer.DialContext(ctx, network, address)
	if e != nil {
		return result, 0
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(800 * time.Millisecond))
	if _, e = conn.Write(query); e != nil {
		return result, 0
	}
	data := make([]byte, 4096)
	n, e := conn.Read(data)
	if e != nil {
		return result, 0
	}
	mask, e := dnsMetadata(data[:n], query)
	if e != nil {
		return result, 0
	}
	ms := float64(time.Since(started).Microseconds()) / 1000
	result.State = "ready"
	result.Latency = &ms
	return result, mask
}
func (d *Dashboard) collectDNS(ctx context.Context, node Node) DNSHealth {
	if time.Since(d.dnsHealth.At) < 15*time.Second {
		return d.dnsHealth
	}
	value := DNSHealth{At: time.Now().UTC(), Mode: "unknown", Backends: []string{}, IPv4: DNSProbe{State: "standby"}, IPv6: DNSProbe{State: "standby"}}
	value.Local, _ = probeDNS(ctx, net.JoinHostPort(d.member.Management, "5353"), "udp4")
	config := readJSON("/etc/desk-dns/vip.json", 65536)
	vip, _ := config["vip"].(string)
	if ip := net.ParseIP(vip); ip != nil && ip.To4() != nil && ip.IsPrivate() {
		var mask int
		value.IPv4, mask = probeDNS(ctx, net.JoinHostPort(vip, "53"), "udp4")
		if value.IPv4.State == "ready" {
			value.Mode = "unavailable"
			for i, m := range d.config.Members {
				if mask&(1<<i) != 0 {
					value.Backends = append(value.Backends, m.ID)
				}
			}
			if len(value.Backends) > 0 {
				value.Mode = "adguard"
			} else if mask&8 != 0 {
				value.Mode = "fallback"
				value.Resolver = "1.1.1.1"
			}
		}
		if interfaces, e := net.Interfaces(); e == nil {
			for _, iface := range interfaces {
				addresses, _ := iface.Addrs()
				for _, a := range addresses {
					ip, _, _ := net.ParseCIDR(a.String())
					if ip != nil && ip.Equal(net.ParseIP(d.member.Management)) {
						value.IPv6, _ = probeDNS(ctx, net.JoinHostPort("fe80::250%"+iface.Name, "53"), "udp6")
					}
				}
			}
		}
	}
	d.dnsHealth = value
	return value
}

type Event struct {
	ID      string    `json:"id"`
	At      time.Time `json:"at"`
	Node    string    `json:"node"`
	Kind    string    `json:"kind"`
	Message string    `json:"message"`
	Subject string    `json:"subject,omitempty"`
	From    string    `json:"from,omitempty"`
	To      string    `json:"to,omitempty"`
}

func notificationEvents(meta map[string]any, node string, now time.Time) []Event {
	var value struct {
		ObservedAt int64 `json:"observed_at"`
		Events     []struct {
			ID      string `json:"id"`
			Time    int64  `json:"time"`
			Message string `json:"message"`
		} `json:"events"`
	}
	raw, err := json.Marshal(meta)
	if err != nil || len(raw) > 16384 || json.Unmarshal(raw, &value) != nil || !panelFresh(time.Unix(value.ObservedAt, 0), now, 20*time.Second) || len(value.Events) > 16 {
		return nil
	}
	result := []Event{}
	for _, event := range value.Events {
		if len(event.ID) != 12 || strings.IndexFunc(event.ID, func(c rune) bool { return !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9') }) >= 0 || len(event.Message) > 256 || !panelFresh(time.Unix(event.Time, 0), now, 6*time.Hour) {
			continue
		}
		result = append(result, Event{ID: "ntfy-" + event.ID, At: time.Unix(event.Time, 0).UTC(), Node: node, Kind: "notification", Message: event.Message})
	}
	return result
}

type Snapshot struct {
	Protocol     string    `json:"protocol"`
	At           time.Time `json:"observed_at"`
	Nodes        []Node    `json:"nodes"`
	Events       []Event   `json:"events"`
	Observer     string    `json:"observer"`
	HistorySince time.Time `json:"history_since"`
	Firmware     Firmware  `json:"firmware"`
}
type cpuSample struct{ total, idle uint64 }
type Dashboard struct {
	config           Config
	member           Member
	client           *http.Client
	mu               sync.RWMutex
	local            Node
	snapshot         Snapshot
	cpu              cpuSample
	dnsHealth        DNSHealth
	dnsInstance      string
	dnsCount         int64
	dnsAt            float64
	slowAt           time.Time
	slowConfig       map[string]SyncStatus
	slowXiaozhi      SyncStatus
	events           []Event
	sequence         int
	started          time.Time
	transitions      map[string]eventTransition
	boots            map[string]string
	collectors       map[string]time.Time
	telemetry        map[string]eventTransition
	firmwareFailures int
	firmwareNext     time.Time
	firmwareMQTT     map[string]int
	firmware         Firmware
	monitorHealthy   bool
	preferredMonitor string
	preferredSince   time.Time
	monitorCandidate string
	candidateSince   time.Time
	aquariumSocket   string
	aquariumMu       sync.Mutex
	aquariumMeta     map[string]aquariumMetaEntry
	aquariumRead     *aquariumRead
	aquariumExpected map[string]aquariumExpectation
	aquariumDebug    bool
	aquariumDebugAt  time.Time
	uiScripts        uiScripts
	cameras          cameraService
}

func unknown(member Member) Node {
	return Node{Protocol: protocol, ID: member.ID, IP: member.Management, VIP: map[string]*bool{"xiaozhi": nil, "dns": nil, "vpn": nil}, Activity: map[string]*int{"asr": nil, "llm": nil, "tts": nil}, Components: map[string]string{}, Config: map[string]SyncStatus{}, Sessions: map[string]int{}}
}
func number(v any) *int {
	n, ok := v.(float64)
	if !ok || math.IsNaN(n) || math.IsInf(n, 0) || n < 0 || n > 1e9 || n != math.Trunc(n) {
		return nil
	}
	p := int(n)
	return &p
}
func boolean(v any) *bool {
	b, ok := v.(bool)
	if !ok {
		return nil
	}
	return &b
}
func object(v any) map[string]any { m, _ := v.(map[string]any); return m }
func listHas(v any, id string) bool {
	a, _ := v.([]any)
	for _, x := range a {
		if x == id {
			return true
		}
	}
	return false
}
func readJSON(path string, limit int64) map[string]any {
	f, e := os.Open(path)
	if e != nil {
		return nil
	}
	defer f.Close()
	raw, e := io.ReadAll(io.LimitReader(f, limit+1))
	if e != nil || int64(len(raw)) > limit {
		return nil
	}
	var value map[string]any
	if json.Unmarshal(raw, &value) != nil {
		return nil
	}
	return value
}
func (d *Dashboard) getJSON(ctx context.Context, url string, value any) bool {
	req, e := http.NewRequestWithContext(ctx, "GET", url, nil)
	if e != nil {
		return false
	}
	res, e := d.client.Do(req)
	if e != nil {
		return false
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return false
	}
	raw, e := io.ReadAll(io.LimitReader(res.Body, 65537))
	if e != nil || len(raw) > 65536 {
		return false
	}
	return json.Unmarshal(raw, value) == nil
}

func (d *Dashboard) get(ctx context.Context, url string) map[string]any {
	var value map[string]any
	if !d.getJSON(ctx, url, &value) {
		return nil
	}
	return value
}
func parallelGets(ctx context.Context, d *Dashboard, urls []string) []map[string]any {
	result := make([]map[string]any, len(urls))
	var wg sync.WaitGroup
	for i, url := range urls {
		wg.Add(1)
		go func(i int, url string) { defer wg.Done(); result[i] = d.get(ctx, url) }(i, url)
	}
	wg.Wait()
	return result
}
func vipOwner(path string, addresses map[string]bool) *bool {
	v := readJSON(path, 65536)
	ip, _ := v["vip"].(string)
	if net.ParseIP(ip) == nil || addresses == nil {
		return nil
	}
	owned := addresses[ip]
	return &owned
}
func vpnReadiness(v map[string]any, boot, node string, now time.Time) *bool {
	if boot == "" || v["protocol"] != "desk-vpn-status-v1" || v["boot_id"] != boot || v["node"] != node {
		return nil
	}
	stamp, ok := v["observed_at"].(string)
	at, e := time.Parse(time.RFC3339Nano, stamp)
	if !ok || e != nil || !panelFresh(at, now, 20*time.Second) {
		return nil
	}
	return boolean(v["ready"])
}
func localAddresses() map[string]bool {
	addresses, e := net.InterfaceAddrs()
	if e != nil {
		return nil
	}
	result := map[string]bool{}
	for _, a := range addresses {
		ip, _, e := net.ParseCIDR(a.String())
		if e == nil {
			result[ip.String()] = true
		}
	}
	return result
}
func uptime() float64 {
	raw, _ := os.ReadFile("/proc/uptime")
	f := strings.Fields(string(raw))
	if len(f) == 0 {
		return -1
	}
	v, e := strconv.ParseFloat(f[0], 64)
	if e != nil {
		return -1
	}
	return v
}
func parseCPU(raw string) cpuSample {
	var s cpuSample
	lines := strings.Split(raw, "\n")
	if len(lines) == 0 {
		return s
	}
	f := strings.Fields(lines[0])
	if len(f) < 9 || f[0] != "cpu" {
		return s
	}
	for i := 1; i <= 8; i++ {
		v, e := strconv.ParseUint(f[i], 10, 64)
		if e != nil {
			return cpuSample{}
		}
		s.total += v
		if i == 4 || i == 5 {
			s.idle += v
		}
	}
	return s
}
func cpuPercent(previous, current cpuSample) *float64 {
	if previous.total == 0 || current.total <= previous.total || current.idle < previous.idle {
		return nil
	}
	total := current.total - previous.total
	idle := current.idle - previous.idle
	if idle > total {
		return nil
	}
	v := math.Round((1-float64(idle)/float64(total))*1000) / 10
	return &v
}
func memoryPercent(raw string) *float64 {
	values := map[string]float64{}
	for _, line := range strings.Split(raw, "\n") {
		f := strings.Fields(line)
		if len(f) > 1 {
			v, e := strconv.ParseFloat(f[1], 64)
			if e == nil {
				values[strings.TrimSuffix(f[0], ":")] = v
			}
		}
	}
	total, avail := values["MemTotal"], values["MemAvailable"]
	if total <= 0 || avail <= 0 || avail > total {
		return nil
	}
	v := math.Round((1-avail/total)*1000) / 10
	return &v
}
func storagePercent(stat syscall.Statfs_t) *float64 {
	if stat.Blocks == 0 || stat.Bfree > stat.Blocks || stat.Bavail > stat.Bfree {
		return nil
	}
	used := stat.Blocks - stat.Bfree
	total := used + stat.Bavail
	if total == 0 {
		return nil
	}
	v := math.Round(float64(used)/float64(total)*1000) / 10
	return &v
}
func temperature() *float64 {
	paths, _ := filepath.Glob("/sys/class/thermal/thermal_zone*/temp")
	for _, p := range paths {
		raw, e := os.ReadFile(p)
		if e != nil {
			continue
		}
		v, e := strconv.ParseFloat(strings.TrimSpace(string(raw)), 64)
		if e == nil && v > 0 && v < 150000 {
			v = math.Round(v/100) / 10
			return &v
		}
	}
	return nil
}
func freshActivity(v map[string]any, boot, node, p string, maxAge, now float64) bool {
	stamp, ok := v["monotonic"].(float64)
	instance, _ := v["instance"].(string)
	idKey := "worker_id"
	if p == "desk-dns-activity-v1" {
		idKey = "node_id"
	}
	return ok && boot != "" && v["boot_id"] == boot && v[idKey] == node && v["protocol"] == p && len(instance) == 32 && now+0.1 >= stamp && now-stamp <= maxAge
}
func desiredSync(cp map[string]any, node string) SyncStatus {
	state := SyncStatus{State: "unknown"}
	if cp["protocol"] != "xiaozhi-control-plane-v1" || cp["node_id"] != node {
		return state
	}
	source, reconciliation := object(cp["configuration"]), object(cp["reconciliation"])
	state.Revision, state.State = number(source["desired_revision"]), "pending"
	ready := reconciliation["state"] == "ready"
	// A refresh retains the last validated snapshot. Applied runtime revisions
	// are still checked separately; new desired revisions remain pending.
	if reconciliation["state"] == "refreshing" && reconciliation["error_code"] == nil {
		last, ok := reconciliation["last_success_at"].(string)
		at, err := time.Parse(time.RFC3339Nano, last)
		ready = ok && err == nil && time.Since(at) >= 0 && time.Since(at) < 5*time.Minute
	}
	if ready && state.Revision != nil && source["sync_status"] == "synced" && reconciliation["error_code"] == nil {
		state.State = "synced"
	} else if reconciliation["error_code"] != nil {
		state.State = "failed"
	}
	return state
}
func (d *Dashboard) slow(ctx context.Context) {
	if time.Since(d.slowAt) < 30*time.Second {
		return
	}
	d.slowAt = time.Now()
	ip := d.member.Private
	values := parallelGets(ctx, d, []string{"http://" + ip + ":8004/api/cluster", "http://127.0.0.1:3003/control/desk_policy", "http://" + ip + ":8092/api/desk-config/status", "http://" + ip + ":8004/api/settings/runtime", "http://" + ip + ":8091/api/health"})
	d.monitorHealthy = values[4]["code"] == float64(200)
	result := map[string]SyncStatus{}
	state := desiredSync(values[0], d.config.Node)
	d.slowXiaozhi = state
	result["xiaozhi"] = state
	if values[3]["protocol"] == "xiaozhi-runtime-apply-v1" {
		rows, _ := values[3]["nodes"].([]any)
		for _, item := range rows {
			row := object(item)
			if row["node_id"] == d.config.Node {
				s := result["xiaozhi"]
				s.WorkerRevision, s.CoreRevision = number(row["worker_revision"]), number(row["core_revision"])
				if s.State == "synced" && row["ready"] != true {
					s.State = "pending"
				}
				result["xiaozhi"] = s
			}
		}
	}
	dns := values[1]
	state = SyncStatus{State: "unknown"}
	if rev := number(dns["revision"]); rev != nil {
		state.Revision = rev
		state.State = "pending"
		if listHas(dns["ready"], d.config.Node) {
			state.State = "synced"
		}
		if dns["error"] != nil {
			state.State = "failed"
		}
	}
	result["dns"] = state
	monitor := values[2]
	state = SyncStatus{State: "unknown"}
	if rev := number(monitor["revision"]); rev != nil {
		state.Revision = rev
		state.State = "pending"
		applied := number(monitor["applied_revision"])
		if applied != nil && *applied == *rev && listHas(monitor["ready_nodes"], d.config.Node) {
			state.State = "synced"
		}
		if monitor["apply_error"] != nil {
			state.State = "failed"
		}
	}
	result["monitoring"] = state
	d.slowConfig = result
}

// Only the collector calls this method; browser requests cannot trigger probes.
func (d *Dashboard) probeFirmware(ctx context.Context, nodes []Node, now time.Time) {
	if d.config.ClientURL == "" {
		return
	}
	if d.firmwareMQTT == nil {
		d.firmwareMQTT = map[string]int{}
	}
	wake := false
	for _, node := range nodes {
		if !node.Online || node.MQTT == nil || !panelFresh(node.At, now, staleAfter) {
			continue
		}
		if *node.MQTT > d.firmwareMQTT[node.ID] {
			wake = true
		}
		d.firmwareMQTT[node.ID] = *node.MQTT
	}
	if !wake && now.Before(d.firmwareNext) {
		return
	}
	status := Firmware{URL: d.config.ClientURL, State: "offline", At: now}
	value := d.get(ctx, status.URL+"api/status/system")
	parsed, _ := url.Parse(status.URL) // Validated at configuration load.
	version, ok := value["version"].(string)
	if ok && len(version) > 0 && len(version) <= 128 && value["ip"] == parsed.Hostname() && number(value["uptime_sec"]) != nil {
		status.State = "online"
		status.Connected = boolean(value["server_connected"])
		d.firmwareFailures = 0
	} else if d.firmwareFailures < 3 {
		d.firmwareFailures++
	}
	delay := 15 * time.Second
	if d.firmwareFailures >= 3 {
		delay = time.Hour
	}
	d.firmwareNext = now.Add(delay)
	d.firmware = status
}

func (d *Dashboard) collect(ctx context.Context) {
	n := unknown(d.member)
	n.Online = true
	n.At = time.Now().UTC()
	n.CollectorStarted = &d.started
	boot, _ := os.ReadFile("/proc/sys/kernel/random/boot_id")
	n.Boot = strings.TrimSpace(string(boot))
	up := uptime()
	if up >= 0 {
		n.Uptime = &up
	}
	addresses := localAddresses()
	n.VIP["xiaozhi"] = vipOwner("/etc/xiaozhi-ingress.json", addresses)
	n.VIP["dns"] = vipOwner("/etc/desk-dns/vip.json", addresses)
	n.VIP["vpn"] = vipOwner("/etc/desk-vpn/public.json", addresses)
	n.VPNReady = vpnReadiness(readJSON("/run/desk-vpn-vip/status.json", 4096), n.Boot, n.ID, time.Now())
	n.Components["vpn"] = "unknown"
	if n.VPNReady != nil {
		n.Components["vpn"] = "unavailable"
		if *n.VPNReady {
			n.Components["vpn"] = "ready"
		}
	}
	raw, _ := os.ReadFile("/proc/stat")
	current := parseCPU(string(raw))
	n.CPU = cpuPercent(d.cpu, current)
	d.cpu = current
	raw, _ = os.ReadFile("/proc/meminfo")
	n.Memory = memoryPercent(string(raw))
	var rootFS syscall.Statfs_t
	if syscall.Statfs("/", &rootFS) == nil {
		n.Storage = storagePercent(rootFS)
	}
	n.Temp = temperature()
	activity := readJSON("/run/xiaozhi-worker/activity.json", 65536)
	if freshActivity(activity, n.Boot, n.ID, "xiaozhi-worker-activity-v1", 3, uptime()) {
		for _, key := range []string{"asr", "llm", "tts"} {
			v := number(activity[key])
			if v != nil && *v <= 2 {
				n.Activity[key] = v
			}
		}
		n.Components["worker"] = "ready"
		n.Admission = map[string]*bool{"worker": boolean(activity["admission_paused"])}
		n.MaintenanceSupported = activity["maintenance_supported"] == true
	} else {
		n.Components["worker"] = "unavailable"
	}
	dns := readJSON("/run/desk-dns/activity.json", 65536)
	if freshActivity(dns, n.Boot, n.ID, "desk-dns-activity-v1", 3, uptime()) {
		count, ok := dns["queries"].(float64)
		stamp, _ := dns["monotonic"].(float64)
		instance, _ := dns["instance"].(string)
		if ok && count >= 0 && count < 1<<53 {
			if instance == d.dnsInstance && stamp > d.dnsAt && int64(count) >= d.dnsCount {
				rate := math.Round((count-float64(d.dnsCount))/(stamp-d.dnsAt)*10) / 10
				n.DNSRate = &rate
			}
			d.dnsCount, d.dnsInstance, d.dnsAt = int64(count), instance, stamp
		}
	} else {
		d.dnsInstance = ""
	}
	ip := d.member.Private
	urls := []string{"http://" + ip + ":8007/status", "http://" + ip + ":8000/status", "http://" + ip + ":8000/diagnostics", "http://127.0.0.1:3001/control/status", "http://127.0.0.1:2590/ready"}
	values := parallelGets(ctx, d, urls)
	gateway, core, voice, adguard := values[0], values[1], values[2], values[3]
	// Probe only the public readiness bit; the collector never reads auth state.
	n.Components["ntfy"] = "unavailable"
	if values[4]["ready"] == true {
		n.Components["ntfy"] = "ready"
	}
	if n.Admission == nil {
		n.Admission = map[string]*bool{}
	}
	n.Admission["core"], n.Admission["mqtt"] = boolean(core["admission_paused"]), boolean(gateway["admission_paused"])
	n.Connections = map[string]*int{"core": number(core["active_connections"]), "mqtt": number(gateway["open_mqtt_connections"])}
	dnsMaintenance := readJSON("/etc/desk-dns/maintenance.json", 2048)
	n.MaintenanceSupported = n.MaintenanceSupported && core["maintenance_supported"] == true && gateway["maintenance_supported"] == true && dnsMaintenance["protocol"] == "desk-dns-maintenance-v1" && dnsMaintenance["node"] == n.ID
	n.Components["mqtt"] = "unavailable"
	if gateway["gateway_id"] == n.ID && (gateway["status"] == "ready" || (gateway["admission_paused"] == true && gateway["mqtt_listening"] == true && gateway["udp_listening"] == true)) {
		n.MQTT = number(gateway["active_mqtt_connections"])
		if n.MQTT != nil {
			n.Components["mqtt"] = "ready"
		}
	}
	// Reuse the previous peer sample plus this node's current MQTT count. No extra
	// gateway polling or device identifiers are needed for the reconnect hint.
	d.mu.RLock()
	nodes := append([]Node{}, d.snapshot.Nodes...)
	d.mu.RUnlock()
	peers := nodes[:0]
	for _, peer := range nodes {
		if peer.ID != n.ID {
			peers = append(peers, peer)
		}
	}
	nodes = append(peers, n)
	// DNS and firmware share the collection deadline without delaying each other.
	var probes sync.WaitGroup
	probes.Add(1)
	go func() {
		defer probes.Done()
		d.probeFirmware(ctx, nodes, time.Now().UTC())
	}()
	n.DNSHealth = d.collectDNS(ctx, n)
	probes.Wait()

	n.Components["core"] = "unavailable"
	if core["protocol"] == "xiaozhi-core-transport-v1" && core["core_id"] == n.ID && core["status"] == "ready" {
		n.Core = number(core["active_sessions"])
		if n.Core != nil {
			n.Components["core"] = "ready"
		}
	}
	if voice["protocol"] == "xiaozhi-voice-diagnostics-v1" && voice["node_id"] == n.ID {
		for _, key := range []string{"idle", "asr", "asr_restarting", "llm", "tts", "done", "error", "aborted"} {
			if count := number(object(voice["sessions"])[key]); count != nil && *count <= 128 {
				n.Sessions[key] = *count
			}
		}
	}
	n.Components["dns"] = "unavailable"
	n.Protection = boolean(adguard["protection_enabled"])
	if n.Protection != nil {
		n.Components["dns"] = "ready"
	}
	d.slow(ctx)

	for key, s := range d.slowConfig {
		n.Config[key] = s
	}
	if _, err := os.Stat("/run/desk-node-maintenance/xiaozhi-power-paused"); err == nil {
		applyXiaozhiPause(&n, d.slowXiaozhi,
			dnsMaintenance["protocol"] == "desk-dns-maintenance-v1" && dnsMaintenance["node"] == n.ID,
			maintenanceDraining(readJSON("/run/desk-node-maintenance/state.json", 2048), n.ID, n.Boot, time.Now()))
	} else {
		s := n.Config["xiaozhi"]
		if n.Components["worker"] != "ready" {
			s.WorkerRevision = nil
		}
		if n.Components["core"] == "ready" {
			s.CoreRevision = number(object(core["tts"])["revision"])
		}
		if s.State == "synced" && (s.Revision == nil || s.WorkerRevision == nil || s.CoreRevision == nil || *s.Revision != *s.WorkerRevision || *s.Revision != *s.CoreRevision) {
			s.State = "pending"
		}
		n.Config["xiaozhi"] = s
	}
	n.ServiceRoles = map[string]string{}
	n.MonitoringReady = d.monitorHealthy
	n.HomeAssistant = homeAssistantMetadata(readJSON("/run/desk-homeassistant/public.json", 4096), d.config.Node, time.Now())
	n.Network = networkMetadata(readJSON("/run/desk-network/public.json", 2048), d.config.Node, time.Now())
	if n.Network != nil && n.Network.State == "active" {
		n.ServiceRoles["network"] = "active"
	}
	d.mu.Lock()
	n.Events = append([]Event{}, d.local.Events...)
	n.Events = mergeEvents(append(n.Events, notificationEvents(readJSON("/run/desk-ntfy/events.json", 16384), d.config.Node, time.Now())...), time.Now())
	d.local = n
	d.mu.Unlock()
}

func maintenanceDraining(marker map[string]any, node, boot string, now time.Time) bool {
	expires, ok := marker["expires"].(float64)
	return ok && expires > float64(now.Unix()) && boot != "" &&
		marker["protocol"] == "desk-node-maintenance-v1" && marker["node"] == node && marker["boot_id"] == boot
}

// The power marker confirms voice is stopped. Only the separate maintenance
// lease can close node admission while the voice services are off.
func applyXiaozhiPause(node *Node, config SyncStatus, dnsMaintenance, draining bool) {
	zero := 0
	node.Core, node.MQTT = &zero, &zero
	node.Sessions = map[string]int{}
	node.Activity = map[string]*int{"asr": &zero, "llm": &zero, "tts": &zero}
	node.Connections = map[string]*int{"core": &zero, "mqtt": &zero}
	for _, key := range []string{"worker", "core", "mqtt"} {
		node.Components[key] = "paused"
		node.Admission[key] = &draining
	}
	node.MaintenanceSupported = dnsMaintenance
	node.Config["xiaozhi"] = config
}

func (d *Dashboard) event(n Node, kind, message string) {
	d.sequence++
	d.events = append(d.events, Event{ID: fmt.Sprintf("%s-%d-%d", d.config.Node, d.started.UnixNano(), d.sequence), At: time.Now().UTC(), Node: n.ID, Kind: kind, Message: message})
	if len(d.events) > 64 {
		d.events = d.events[len(d.events)-64:]
	}
}

type eventTransition struct {
	confirmed string
	candidate string
	since     time.Time
}

func (d *Dashboard) change(n Node, kind, subject, before, after, message string) {
	d.event(n, kind, message)
	i := len(d.events) - 1
	d.events[i].Subject = subject
	d.events[i].From = before
	d.events[i].To = after
}
func (d *Dashboard) transition(n Node, kind, subject, before, after, message string, delay time.Duration) {
	if d.transitions == nil {
		d.transitions = map[string]eventTransition{}
	}
	t, ok := d.transitions[subject]
	if !ok {
		if before == "" || before == "unknown" {
			d.transitions[subject] = eventTransition{confirmed: after}
			return
		}
		t.confirmed = before
	}
	if after == t.confirmed {
		t.candidate = ""
		d.transitions[subject] = t
		return
	}
	now := n.At
	if now.IsZero() {
		now = time.Now()
	}
	if t.candidate != after {
		t.candidate = after
		t.since = now
	}
	if now.Sub(t.since) >= delay {
		d.change(n, kind, subject, t.confirmed, after, message)
		t.confirmed = after
		t.candidate = ""
	}
	d.transitions[subject] = t
}
func (d *Dashboard) resetCandidate(subject string) {
	if t, ok := d.transitions[subject]; ok {
		t.candidate = ""
		d.transitions[subject] = t
	}
}
func configEventValue(s SyncStatus) string {
	if s.State == "" || s.State == "unknown" {
		return "unknown"
	}
	value := s.State
	if s.Revision != nil {
		value += fmt.Sprintf(" · revision %d", *s.Revision)
	}
	return value
}

// Only timeline emission is debounced. The snapshot remains unavailable on the
// first failed sample; stale ownership or activity must never look healthy.
const telemetryEventDelay = 30 * time.Second

func (d *Dashboard) observeTelemetry(previous, current Node, now time.Time) {
	if d.telemetry == nil {
		d.telemetry = map[string]eventTransition{}
	}
	t := d.telemetry[current.ID]
	if t.confirmed == "" {
		if previous.Online {
			t.confirmed = "Online"
		} else if current.Online {
			d.telemetry[current.ID] = eventTransition{confirmed: "Online"}
			return // Initial discovery is not recovery from a published outage.
		} else {
			return
		}
	}
	after := "Unavailable"
	if current.Online {
		after = "Online"
	}
	if after == t.confirmed {
		t.candidate = ""
	} else if current.Online {
		d.change(current, "node", "node", t.confirmed, after, "Node telemetry restored")
		t.confirmed, t.candidate = after, ""
	} else {
		if t.candidate != after {
			t.candidate, t.since = after, now
		}
		// Use observer time: unavailable nodes carry the last sample timestamp.
		if now.Sub(t.since) >= telemetryEventDelay {
			d.change(current, "node", "node", t.confirmed, after, "Node telemetry unavailable")
			t.confirmed, t.candidate = after, ""
		}
	}
	d.telemetry[current.ID] = t
}

func (d *Dashboard) observe(previous, current Node) {
	d.observeAt(previous, current, time.Now())
}
func (d *Dashboard) observeAt(previous, current Node, now time.Time) {
	// Retain only three safe boot identities in RAM so reboot detection survives
	// an intervening unavailable sample. Never publish the boot identities.
	if d.boots == nil {
		d.boots = map[string]string{}
	}
	bootChanged := false
	if current.Online && current.Boot != "" {
		old := d.boots[current.ID]
		if old == "" {
			old = previous.Boot
		}
		if old != "" && old != current.Boot {
			bootChanged = true
			d.change(current, "node", "node", "Previous boot", "New boot", "Node reboot detected")
		}
		d.boots[current.ID] = current.Boot
	}
	if current.Online && current.CollectorStarted != nil && !current.CollectorStarted.IsZero() {
		if d.collectors == nil {
			d.collectors = map[string]time.Time{}
		}
		old := d.collectors[current.ID]
		if old.IsZero() && previous.CollectorStarted != nil {
			old = *previous.CollectorStarted
		}
		if !old.IsZero() && !old.Equal(*current.CollectorStarted) && !bootChanged {
			d.change(current, "node", "telemetry_collector", "Previous collector", "New collector", "Telemetry collector restarted")
		}
		d.collectors[current.ID] = *current.CollectorStarted
	}
	d.observeTelemetry(previous, current, now)
	if previous.ID == "" {
		return
	}
	if !previous.Online || !current.Online {
		if current.ID == d.config.Node {
			for key := range d.transitions {
				d.resetCandidate(key)
			}
		}
		return
	}
	// Local state changes are emitted by their owning observer only.
	if current.ID != d.config.Node {
		return
	}
	mode := current.DNSHealth.Mode
	if mode == "adguard" || mode == "fallback" || mode == "unavailable" {
		d.transition(current, "service", "dns_routing", previous.DNSHealth.Mode, mode, "DNS routing "+mode, 0)
	} else {
		d.resetCandidate("dns_routing")
	}
	for _, key := range []string{"xiaozhi", "dns", "vpn"} {
		a, b := previous.VIP[key], current.VIP[key]
		if a != nil && b != nil && *a != *b {
			label := "Xiaozhi VIP"
			if key == "dns" {
				label = "DNS VIP"
			} else if key == "vpn" {
				label = "VPN VIP"
			}
			verb, from, to := "released", "Owner", "Standby"
			if *b {
				verb, from, to = "acquired", "Standby", "Owner"
			}
			d.change(current, "ownership", key, from, to, label+" "+verb)
		}
	}
	for _, key := range []string{"xiaozhi", "dns", "monitoring"} {
		a, b := previous.Config[key], current.Config[key]
		subject := "config_" + key
		if b.State == "" || b.State == "unknown" {
			d.resetCandidate(subject)
			continue
		}
		delay := time.Duration(0)
		// A new revision or explicit failure is useful immediately. Same-revision
		// pending must persist for 30 seconds; transient refreshes stay quiet.
		if b.State == "pending" && (a.Revision == nil || b.Revision == nil || *a.Revision == *b.Revision) {
			delay = 30 * time.Second
		}
		d.transition(current, "configuration", subject, configEventValue(a), configEventValue(b), key+" config "+configEventValue(b), delay)
	}
	for _, key := range []string{"mqtt", "core", "worker", "dns"} {
		a, b := previous.Components[key], current.Components[key]
		subject := "service_" + key
		if b != "ready" && b != "unavailable" {
			d.resetCandidate(subject)
			continue
		}
		delay := time.Duration(0)
		if b == "unavailable" {
			delay = 15 * time.Second
		}
		d.transition(current, "service", subject, a, b, key+" service "+b, delay)
	}
}

func validateNode(n Node, m Member, now time.Time) bool {
	if n.CollectorStarted != nil && (n.CollectorStarted.IsZero() || n.CollectorStarted.After(n.At.Add(5*time.Second))) {
		return false
	}
	if n.Protocol != protocol || n.ID != m.ID || n.IP != m.Management || !n.Online || n.At.IsZero() || now.Sub(n.At) > staleAfter || n.At.Sub(now) > 5*time.Second {
		return false
	}
	for _, v := range []*float64{n.CPU, n.Memory, n.Storage, n.Temp, n.DNSRate, n.Uptime} {
		if v != nil && (math.IsNaN(*v) || math.IsInf(*v, 0) || *v < 0) {
			return false
		}
	}
	if n.CPU != nil && *n.CPU > 100 || n.Memory != nil && *n.Memory > 100 || n.Storage != nil && *n.Storage > 100 {
		return false
	}
	for _, v := range []*int{n.MQTT, n.Core} {
		if v != nil && (*v < 0 || *v > 1024) {
			return false
		}
	}
	if n.DNSHealth.Mode != "" && n.DNSHealth.Mode != "unknown" && n.DNSHealth.Mode != "adguard" && n.DNSHealth.Mode != "fallback" && n.DNSHealth.Mode != "unavailable" {
		return false
	}
	if len(n.DNSHealth.Backends) > 3 {
		return false
	}
	seen := map[string]bool{}
	for _, id := range n.DNSHealth.Backends {
		if (id != "deskb1x" && id != "deskb2x" && id != "deskb3x") || seen[id] {
			return false
		}
		seen[id] = true
	}
	if n.DNSHealth.Resolver != "" && n.DNSHealth.Resolver != "1.1.1.1" {
		return false
	}
	for _, probe := range []DNSProbe{n.DNSHealth.Local, n.DNSHealth.IPv4, n.DNSHealth.IPv6} {
		if probe.State != "" && probe.State != "ready" && probe.State != "standby" && probe.State != "unavailable" {
			return false
		}
		if probe.Latency != nil && (math.IsNaN(*probe.Latency) || math.IsInf(*probe.Latency, 0) || *probe.Latency < 0 || *probe.Latency > 10000) {
			return false
		}
	}
	for key, v := range n.Connections {
		if (key != "core" && key != "mqtt") || v != nil && (*v < 0 || *v > 1024) {
			return false
		}
	}
	for key := range n.Admission {
		if key != "core" && key != "mqtt" && key != "worker" {
			return false
		}
	}
	for key, v := range n.Activity {
		if key != "asr" && key != "llm" && key != "tts" || v != nil && (*v < 0 || *v > 2) {
			return false
		}
	}
	for key, value := range n.Config {
		if key != "xiaozhi" && key != "dns" && key != "monitoring" {
			return false
		}
		if value.State != "synced" && value.State != "pending" && value.State != "failed" && value.State != "unknown" {
			return false
		}
	}
	for key, value := range n.Components {
		if key != "mqtt" && key != "core" && key != "worker" && key != "dns" && key != "vpn" && key != "ntfy" {
			return false
		}
		if value != "ready" && value != "unavailable" && !(key == "vpn" && value == "unknown") &&
			!(value == "paused" && (key == "worker" || key == "core" || key == "mqtt")) {
			return false
		}
	}
	if n.MonitoringPreferred != "" && n.MonitoringPreferred != "deskb1x" && n.MonitoringPreferred != "deskb2x" && n.MonitoringPreferred != "deskb3x" {
		return false
	}
	if !validHomeAssistant(n.HomeAssistant) || !validNetwork(n.Network) {
		return false
	}
	for key, value := range n.ServiceRoles {
		if key != "network" || value != "trial" && value != "active" {
			return false
		}
	}
	for key, count := range n.Sessions {
		switch key {
		case "idle", "asr", "asr_restarting", "llm", "tts", "done", "error", "aborted":
		default:
			return false
		}
		if count < 0 || count > 128 {
			return false
		}
	}
	if len(n.Events) > 64 {
		return false
	}
	for _, event := range n.Events {
		if len(event.ID) > 192 || len(event.Message) > 256 || len(event.Node) > 32 || event.At.IsZero() || len(event.Subject) > 32 || len(event.From) > 96 || len(event.To) > 96 {
			return false
		}
	}
	return true
}
func (d *Dashboard) aggregate(ctx context.Context) {
	d.mu.RLock()
	local, previous := d.local, d.snapshot
	d.mu.RUnlock()
	nodes := make([]Node, len(d.config.Members))
	var wg sync.WaitGroup
	for i, m := range d.config.Members {
		wg.Add(1)
		go func(i int, m Member) {
			defer wg.Done()
			n := unknown(m)
			ok := true
			if m.ID == d.config.Node {
				n = local
			} else {
				ok = d.getJSON(ctx, "http://"+net.JoinHostPort(m.Private, strconv.Itoa(d.config.Port))+"/local", &n)
				delete(n.VIP, "aquarium") // Discard legacy telemetry during a rolling upgrade.
			}
			if !ok || !validateNode(n, m, time.Now()) {
				n = unknown(m)
				for _, old := range previous.Nodes {
					if old.ID == m.ID {
						n.At = old.At
						break
					}
				}
			}
			nodes[i] = n
		}(i, m)
	}
	wg.Wait()
	d.mu.Lock()
	if d.config.MonitoringPlacement {
		d.selectMonitoring(nodes, time.Now())
	}
	if d.local.VIP["xiaozhi"] != nil && *d.local.VIP["xiaozhi"] {
		d.local.MonitoringPreferred = d.preferredMonitor
	} else {
		d.local.MonitoringPreferred = ""
	}
	for i := range nodes {
		if nodes[i].ID == d.config.Node {
			nodes[i].MonitoringPreferred = d.local.MonitoringPreferred
		}
	}
	d.mu.Unlock()
	old := map[string]Node{}
	for _, n := range previous.Nodes {
		old[n.ID] = n
	}
	for _, n := range nodes {
		d.observe(old[n.ID], n)
	}
	events := append(append([]Event{}, previous.Events...), d.events...)
	for i, node := range nodes {
		events = append(events, node.Events...)
		nodes[i].Events = nil
	}
	events = mergeEvents(events, time.Now())
	d.mu.Lock()
	d.local.Events = append([]Event{}, events...)
	d.snapshot = Snapshot{Protocol: protocol, At: time.Now().UTC(), Nodes: nodes, Events: events, Observer: d.config.Node, HistorySince: d.started, Firmware: d.firmware}
	d.mu.Unlock()
}
func mergeEvents(events []Event, now time.Time) []Event {
	sort.Slice(events, func(i, j int) bool {
		if events[i].At.Equal(events[j].At) {
			return events[i].ID > events[j].ID
		}
		return events[i].At.After(events[j].At)
	})
	seen := map[string]bool{}
	result := []Event{}
	for _, event := range events {
		if event.Kind == "ownership" && event.Subject == "aquarium" || seen[event.ID] || now.Sub(event.At) > 6*time.Hour || event.At.Sub(now) > 5*time.Second {
			continue
		}
		seen[event.ID] = true
		duplicate := false
		if event.Kind == "node" {
			for _, kept := range result {
				if kept.Kind == event.Kind && kept.Node == event.Node && kept.Message == event.Message && kept.At.Sub(event.At) < 15*time.Second {
					duplicate = true
					break
				}
			}
		}
		if !duplicate {
			result = append(result, event)
		}
		if len(result) == 64 {
			break
		}
	}
	return result
}

// Panel is a bounded projection of cached telemetry for small touch displays.
// It never performs probes, exposes peer endpoints, or accepts control actions.
const panelProtocol = "desk-cluster-panel-v1"
const panelMaxBytes = 8192

type PanelOwner struct {
	State string  `json:"state"`
	Node  *string `json:"node"`
}
type PanelJobs struct {
	ASR    *int `json:"asr"`
	LLMVLM *int `json:"llm_vlm"`
	TTS    *int `json:"tts"`
}
type PanelSync struct {
	State    string `json:"state"`
	Revision *int   `json:"revision"`
}
type PanelNetwork struct {
	State        string           `json:"state"`
	Sync         string           `json:"sync"`
	Revision     *NetworkRevision `json:"revision"`
	AgeMS        *int64           `json:"age_ms"`
	Subnet       string           `json:"subnet"`
	ScanMinutes  int              `json:"scan_minutes"`
	ScanSchedule string           `json:"scan_schedule,omitempty"`
	VoterReady   bool             `json:"voter_ready"`
}
type PanelHomeAssistant struct {
	State           string `json:"state"`
	Sync            string `json:"sync"`
	Ready           bool   `json:"ready"`
	Revision        int    `json:"checkpoint_revision"`
	Pending         *bool  `json:"pending_disk_changes"`
	AgeMS           *int64 `json:"age_ms"`
	CheckpointAgeMS *int64 `json:"checkpoint_age_ms"`
}
type PanelNode struct {
	ID              string               `json:"id"`
	IP              string               `json:"ip"`
	Online          bool                 `json:"online"`
	AgeMS           *int64               `json:"age_ms"`
	CPU             *float64             `json:"cpu_percent"`
	Memory          *float64             `json:"memory_percent"`
	Temperature     *float64             `json:"temperature_c"`
	VIP             map[string]*bool     `json:"vip"`
	VPNReady        *bool                `json:"vpn_ready"`
	MonitoringReady *bool                `json:"monitoring_ready,omitempty"`
	Jobs            PanelJobs            `json:"jobs"`
	MQTT            *int                 `json:"mqtt_clients"`
	Core            *int                 `json:"conversations"`
	DNS             *bool                `json:"dns_eligible"`
	DNSRate         *float64             `json:"dns_queries_per_second"`
	Admission       map[string]*bool     `json:"admission_paused"`
	Components      map[string]string    `json:"components"`
	Config          map[string]PanelSync `json:"configuration"`
	Network         *PanelNetwork        `json:"network,omitempty"`
	HomeAssistant   *PanelHomeAssistant  `json:"homeassistant,omitempty"`
}
type PanelDNS struct {
	Mode     string   `json:"mode"`
	Eligible []string `json:"eligible"`
	Resolver *string  `json:"fallback_resolver"`
}
type PanelEvent struct {
	ID      string    `json:"id,omitempty"`
	At      time.Time `json:"at"`
	Node    string    `json:"node"`
	Kind    string    `json:"kind"`
	Message string    `json:"message"`
}
type PanelClient struct {
	State     string `json:"state"`
	Connected *bool  `json:"server_connected"`
}
type Panel struct {
	Protocol            string                `json:"protocol"`
	State               string                `json:"state"`
	At                  *time.Time            `json:"observed_at"`
	AgeMS               *int64                `json:"age_ms"`
	PollMS              int                   `json:"poll_after_ms"`
	StaleMS             int                   `json:"stale_after_ms"`
	Owners              map[string]PanelOwner `json:"owners"`
	DNS                 PanelDNS              `json:"dns"`
	Nodes               []PanelNode           `json:"nodes"`
	Client              PanelClient           `json:"client"`
	Events              []PanelEvent          `json:"events"`
	MonitoringPreferred *string               `json:"monitoring_preferred"`
}

func panelAge(at, now time.Time) *int64 {
	if at.IsZero() {
		return nil
	}
	age := now.Sub(at).Milliseconds()
	if age < 0 {
		age = 0
	}
	return &age
}
func panelFresh(at, now time.Time, maximum time.Duration) bool {
	return !at.IsZero() && now.Sub(at) <= maximum && at.Sub(now) <= 5*time.Second
}
func panelMetric(value *float64) *float64 {
	if value == nil {
		return nil
	}
	v := *value
	if math.Abs(v) <= math.MaxFloat64/10 {
		v = math.Round(v*10) / 10
	}
	return &v
}
func panelNetwork(value *NetworkStatus, now time.Time) *PanelNetwork {
	if value == nil || !validNetwork(value) || !panelFresh(value.At, now, 15*time.Second) || now.Sub(value.At) >= 15*time.Second {
		return nil
	}
	return &PanelNetwork{State: value.State, Sync: value.Sync, Revision: value.Revision,
		AgeMS: panelAge(value.At, now), Subnet: value.Subnet, ScanMinutes: value.ScanMinutes,
		ScanSchedule: value.ScanSchedule, VoterReady: value.VoterReady}
}
func panelHomeAssistant(h *HomeAssistantStatus, now time.Time) *PanelHomeAssistant {
	if h == nil || !validHomeAssistant(h) || !panelFresh(h.At, now, 15*time.Second) || now.Sub(h.At) >= 15*time.Second {
		return nil
	}
	return &PanelHomeAssistant{State: h.State, Sync: h.Sync, Ready: h.Ready, Revision: h.Revision, Pending: h.Pending, AgeMS: panelAge(h.At, now), CheckpointAgeMS: panelAge(h.CheckpointAt, now)}
}
func panelSnapshot(snapshot Snapshot, members []Member, now time.Time) Panel {
	p := Panel{Protocol: panelProtocol, State: "unavailable", AgeMS: panelAge(snapshot.At, now), PollMS: int(interval / time.Millisecond), StaleMS: int(staleAfter / time.Millisecond),
		Owners: map[string]PanelOwner{"xiaozhi": {State: "unknown"}, "dns": {State: "unknown"}, "vpn": {State: "unknown"}, "network": {State: "unknown"}, "homeassistant": {State: "unknown"}}, DNS: PanelDNS{Mode: "unknown", Eligible: []string{}}, Nodes: []PanelNode{}, Client: PanelClient{State: "unknown"}, Events: []PanelEvent{}}
	if !snapshot.At.IsZero() {
		at := snapshot.At
		p.At = &at
	}
	current := snapshot.Protocol == protocol && panelFresh(snapshot.At, now, staleAfter) && len(snapshot.Nodes) == len(members)
	fresh := map[string]Node{}
	if current {
		for _, m := range members {
			for _, n := range snapshot.Nodes {
				if validateNode(n, m, now) {
					fresh[m.ID] = n
					break
				}
			}
		}
	}
	if current {
		p.State = "degraded"
		if len(fresh) == len(members) {
			p.State = "ready"
		}
	}
	for _, key := range []string{"xiaozhi", "dns", "vpn"} {
		owners := []string{}
		for _, m := range members {
			if n, ok := fresh[m.ID]; ok && n.VIP[key] != nil && *n.VIP[key] {
				owners = append(owners, m.ID)
			}
		}
		if len(owners) == 1 {
			id := owners[0]
			p.Owners[key] = PanelOwner{State: "known", Node: &id}
		} else if len(owners) > 1 {
			p.Owners[key] = PanelOwner{State: "conflict"}
			p.State = "degraded"
		}
		if len(owners) == 0 && current && key != "vpn" {
			p.State = "degraded"
		}
	}
	for _, m := range members {
		if value, ok := fresh[m.ID]; ok {
			info := panelNetwork(value.Network, now)
			if info == nil || info.State != "active" || !info.VoterReady {
				continue
			}
			if p.Owners["network"].State == "unknown" {
				id := m.ID
				p.Owners["network"] = PanelOwner{State: "known", Node: &id}
			} else {
				p.Owners["network"] = PanelOwner{State: "conflict"}
			}
		}
	}
	for _, m := range members {
		if n, ok := fresh[m.ID]; ok {
			h := panelHomeAssistant(n.HomeAssistant, now)
			if h == nil || h.State == "standby" {
				continue
			}
			if p.Owners["homeassistant"].State == "unknown" {
				id := m.ID
				p.Owners["homeassistant"] = PanelOwner{State: "known", Node: &id}
			} else {
				p.Owners["homeassistant"] = PanelOwner{State: "conflict"}
				p.State = "degraded"
			}
		}
	}
	if owner := p.Owners["xiaozhi"]; owner.Node != nil {
		preferred := fresh[*owner.Node].MonitoringPreferred
		if target, ok := fresh[preferred]; ok && target.MonitoringReady {
			id := preferred
			p.MonitoringPreferred = &id
		}
	}
	if owner := p.Owners["dns"]; owner.Node != nil {
		health := fresh[*owner.Node].DNSHealth
		if panelFresh(health.At, now, 30*time.Second) {
			switch health.Mode {
			case "adguard":
				p.DNS.Mode = "adguard"
				for _, m := range members {
					for _, id := range health.Backends {
						if id == m.ID {
							if _, ok := fresh[id]; ok {
								p.DNS.Eligible = append(p.DNS.Eligible, id)
							}
							break
						}
					}
				}
			case "fallback":
				p.DNS.Mode = "fallback"
				if health.Resolver == "1.1.1.1" {
					value := health.Resolver
					p.DNS.Resolver = &value
				}
			case "unavailable":
				p.DNS.Mode = "unavailable"
			}
		}
	}
	if current && (p.DNS.Mode != "adguard" || len(p.DNS.Eligible) != len(members)) {
		p.State = "degraded"
	}
	for _, m := range members {
		n := PanelNode{ID: m.ID, IP: m.Management, VIP: map[string]*bool{"xiaozhi": nil, "dns": nil, "vpn": nil}, Admission: map[string]*bool{"worker": nil, "core": nil, "mqtt": nil}, Components: map[string]string{}, Config: map[string]PanelSync{}}
		for _, old := range snapshot.Nodes {
			if old.ID == m.ID {
				n.AgeMS = panelAge(old.At, now)
				break
			}
		}
		for _, key := range []string{"worker", "core", "mqtt", "dns"} {
			n.Components[key] = "unknown"
		}
		n.Components["ntfy"] = "unknown"
		for _, key := range []string{"xiaozhi", "dns", "monitoring"} {
			n.Config[key] = PanelSync{State: "unknown"}
		}
		if value, ok := fresh[m.ID]; ok {
			if s := value.Components["ntfy"]; s == "ready" || s == "unavailable" {
				n.Components["ntfy"] = s
			}
			n.Online = true
			n.CPU = panelMetric(value.CPU)
			n.Memory = panelMetric(value.Memory)
			n.Temperature = panelMetric(value.Temp)
			n.DNSRate = panelMetric(value.DNSRate)
			n.Jobs = PanelJobs{ASR: value.Activity["asr"], LLMVLM: value.Activity["llm"], TTS: value.Activity["tts"]}
			n.MQTT = value.MQTT
			n.Core = value.Core
			n.VPNReady = value.VPNReady
			monitorReady := value.MonitoringReady
			n.MonitoringReady = &monitorReady
			n.Network = panelNetwork(value.Network, now)
			n.HomeAssistant = panelHomeAssistant(value.HomeAssistant, now)
			n.Components["vpn"] = value.Components["vpn"]
			for _, key := range []string{"xiaozhi", "dns", "vpn"} {
				n.VIP[key] = value.VIP[key]
			}
			for _, key := range []string{"worker", "core", "mqtt"} {
				n.Admission[key] = value.Admission[key]
			}
			for _, key := range []string{"worker", "core", "mqtt", "dns"} {
				if s := value.Components[key]; s != "" {
					n.Components[key] = s
				}
				if n.Components[key] != "ready" && n.Components[key] != "paused" && current {
					p.State = "degraded"
				}
			}
			for _, key := range []string{"xiaozhi", "dns", "monitoring"} {
				if s, ok := value.Config[key]; ok {
					n.Config[key] = PanelSync{State: s.State, Revision: s.Revision}
				}
			}
			if p.DNS.Mode != "unknown" {
				eligible := false
				for _, id := range p.DNS.Eligible {
					if id == m.ID {
						eligible = true
					}
				}
				n.DNS = &eligible
			}
		}
		p.Nodes = append(p.Nodes, n)
	}
	if current && panelFresh(snapshot.Firmware.At, now, 30*time.Second) {
		p.Client = PanelClient{State: snapshot.Firmware.State, Connected: snapshot.Firmware.Connected}
	}
	if current {
		for _, event := range snapshot.Events {
			if len(p.Events) == 12 {
				break
			}
			if !panelFresh(event.At, now, 6*time.Hour) || len(event.Message) > 256 || len(event.Node) > 32 {
				continue
			}
			switch event.Kind {
			case "ownership", "configuration", "node", "service", "notification":
			default:
				continue
			}
			p.Events = append(p.Events, PanelEvent{ID: event.ID, At: event.At, Node: event.Node, Kind: event.Kind, Message: event.Message})
			// Events share the existing byte budget with node telemetry.
			if raw, err := json.Marshal(p); err != nil || len(raw) > panelMaxBytes {
				p.Events = p.Events[:len(p.Events)-1]
				break
			}
		}
	}
	return p
}

func (d *Dashboard) allowed(req *http.Request) bool {
	host, _, e := net.SplitHostPort(req.RemoteAddr)
	if e != nil {
		return false
	}
	if host == "127.0.0.1" {
		return true
	}
	for _, m := range d.config.Members {
		if host == m.Private {
			return true
		}
	}
	return false
}

// Only public, fixed UI assets are served; other paths never become file paths.
func serveUIAsset(w http.ResponseWriter, r *http.Request, directory string) bool {
	contentType := ""
	cache := "public, max-age=86400"
	switch r.URL.Path {
	case "/manifest.webmanifest":
		contentType = "application/manifest+json"
		cache = "public, max-age=300"
	case "/favicon.svg", "/favicon-aqua.svg", "/icon-square.svg":
		contentType = "image/svg+xml"
	case "/favicon.ico":
		contentType = "image/vnd.microsoft.icon"
	case "/apple-touch-icon.png", "/icon-192.png", "/icon-512.png":
		contentType = "image/png"
	default:
		return false
	}
	w.Header().Set("Content-Type", contentType)
	w.Header().Set("Cache-Control", cache)
	http.ServeFile(w, r, filepath.Join(directory, r.URL.Path[1:]))
	return true
}

type uiScript struct {
	info              os.FileInfo
	raw, gzip         []byte
	rawETag, gzipETag string
}

type uiScripts struct {
	mu    sync.Mutex
	files map[string]uiScript
}

func (s *uiScripts) load(path string) (uiScript, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	file, err := os.Open(path)
	if err != nil {
		return uiScript{}, err
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil {
		return uiScript{}, err
	}
	if cached, ok := s.files[path]; ok && os.SameFile(cached.info, info) &&
		cached.info.Size() == info.Size() && cached.info.ModTime().Equal(info.ModTime()) {
		return cached, nil
	}
	raw, err := io.ReadAll(file)
	if err != nil {
		return uiScript{}, err
	}
	var compressed bytes.Buffer
	writer := gzip.NewWriter(&compressed)
	// Writes to bytes.Buffer cannot fail.
	_, _ = writer.Write(raw)
	_ = writer.Close()
	asset := uiScript{
		info: info, raw: raw, gzip: compressed.Bytes(),
		rawETag: fmt.Sprintf("%x", sha256.Sum256(raw)), gzipETag: fmt.Sprintf("%x", sha256.Sum256(compressed.Bytes())),
	}
	if s.files == nil {
		s.files = make(map[string]uiScript, 2)
	}
	s.files[path] = asset
	return asset, nil
}

func acceptsGzip(header http.Header) bool {
	var gzipOK, explicit, wildcard bool
	for _, line := range header.Values("Accept-Encoding") {
		for _, encoding := range strings.Split(line, ",") {
			name, weight, _ := strings.Cut(encoding, ";")
			name = strings.ToLower(strings.TrimSpace(name))
			if name != "gzip" && name != "*" {
				continue
			}
			allowed := true
			if weight != "" {
				key, value, found := strings.Cut(strings.TrimSpace(weight), "=")
				q, err := strconv.ParseFloat(strings.TrimSpace(value), 64)
				allowed = found && strings.EqualFold(strings.TrimSpace(key), "q") && err == nil && q > 0 && q <= 1
			}
			if name == "gzip" {
				explicit, gzipOK = true, gzipOK || allowed
			} else {
				wildcard = wildcard || allowed
			}
		}
	}
	return gzipOK || !explicit && wildcard
}

func (s *uiScripts) serve(w http.ResponseWriter, r *http.Request, path string) {
	asset, err := s.load(path)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Type", "application/javascript")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Add("Vary", "Accept-Encoding")
	data, etag := asset.raw, asset.rawETag
	if acceptsGzip(r.Header) {
		data, etag = asset.gzip, asset.gzipETag
		w.Header().Set("Content-Encoding", "gzip")
	}
	w.Header().Set("ETag", strconv.Quote(etag))
	http.ServeContent(w, r, filepath.Base(path), asset.info.ModTime(), bytes.NewReader(data))
}

const aquariumProbeTimeout = 350 * time.Millisecond
const aquariumTogglePath = "/api/cluster/aquarium/toggle"
const aquariumSubmitTimeout = 4400 * time.Millisecond
const aquariumReadTTL = 2 * time.Second
const aquariumConfirmWindow = 5 * time.Second
const aquariumConfirmReadTTL = 300 * time.Millisecond
const aquariumInvalidatePath = "/internal/aquarium/invalidate"

var aquariumDosingChannels = [...]string{"channel_1", "channel_2", "channel_3", "channel_4"}

var aquariumDevices = []struct{ id, name string }{
	{"bar_light", "Bar light"},
	{"biotope_leds", "Biotope LEDs"},
	{"aquarium_uv", "Aquarium UV"},
	{"dosing", "Dosing"},
	{"co2_reactor", "CO2 reactor"},
}

type AquariumTimer struct {
	Type       string `json:"type,omitempty"`
	At         string `json:"at,omitempty"`
	Repeat     string `json:"repeat,omitempty"`
	Action     string `json:"action,omitempty"`
	Channel    string `json:"channel,omitempty"`
	Timezone   string `json:"timezone,omitempty"`
	Color      string `json:"color,omitempty"`
	Brightness *int   `json:"brightness,omitempty"`
	Enabled    bool   `json:"enabled"`
}

type AquariumDevice struct {
	ID                string            `json:"id"`
	Name              string            `json:"name"`
	State             string            `json:"state"`
	Channels          map[string]string `json:"channels,omitempty"`
	Timers            []AquariumTimer   `json:"timers"`
	ScheduleStatus    string            `json:"schedule_status,omitempty"`
	ScheduleState     string            `json:"schedule_state,omitempty"`
	ScheduleUpdatedAt *float64          `json:"schedule_updated_at"`
}

type AquariumSnapshot struct {
	Version      int              `json:"version"`
	ObservedAt   float64          `json:"observed_at"`
	WriteEnabled bool             `json:"write_enabled"`
	Devices      []AquariumDevice `json:"devices"`
}

func aquariumRows(payload map[string]any) map[string]map[string]any {
	rows, _ := payload["devices"].([]any)
	result := make(map[string]map[string]any, len(aquariumDevices))
	for _, raw := range rows {
		row, _ := raw.(map[string]any)
		if row["area"] != "aquarium" {
			continue
		}
		for _, device := range aquariumDevices {
			if row["device"] == device.id {
				result[device.id] = row
				break
			}
		}
	}
	return result
}

func aquariumFresh(row map[string]any, now float64) bool {
	stamp, ok := row["observed_at"].(float64)
	return ok && stamp <= now && now-stamp < 15
}

// Schedules change rarely, but a single slow owner read (seen up to ~2 s) would
// otherwise blank them for one poll. Reuse the last schedule metadata seen for
// the same owner and lease generation for a bounded time.
const aquariumMetaTTL = 5 * time.Minute

type aquariumMetaEntry struct {
	owner      string
	generation string
	metadata   any
	at         time.Time
}

func (d *Dashboard) reuseAquariumMetadata(rows map[string]map[string]any, now time.Time) {
	d.aquariumMu.Lock()
	defer d.aquariumMu.Unlock()
	if d.aquariumMeta == nil {
		d.aquariumMeta = map[string]aquariumMetaEntry{}
	}
	for id, row := range rows {
		owner, _ := row["owner"].(string)
		generation, _ := row["generation"].(string)
		if owner == "" || generation == "" || row["available"] != true {
			continue
		}
		if row["metadata"] != nil {
			d.aquariumMeta[id] = aquariumMetaEntry{owner, generation, row["metadata"], now}
			continue
		}
		cached, ok := d.aquariumMeta[id]
		if ok && cached.owner == owner && cached.generation == generation && now.Sub(cached.at) < aquariumMetaTTL {
			row["metadata"] = cached.metadata
		}
	}
}

func (d *Dashboard) aquarium(ctx context.Context, expected []aquariumExpectation) (AquariumSnapshot, bool) {
	members := []Member{d.member}
	for _, m := range d.config.Members {
		if m.ID != d.member.ID {
			members = append(members, m)
		}
	}
	rows := make(map[string]map[string]any)
	var writeEnabled bool
	probes := make(map[string]map[string]map[string]any, len(members))
	probe := func(m Member) map[string]map[string]any {
		if result, ok := probes[m.ID]; ok {
			return result
		}
		request, cancel := context.WithTimeout(ctx, aquariumProbeTimeout)
		payload := d.get(request, "http://"+net.JoinHostPort(m.Private, "20227")+"/status")
		timedOut := request.Err() == context.DeadlineExceeded
		cancel()
		if m.ID == d.member.ID {
			writeEnabled = payload["write_enabled"] == true
		}
		if payload == nil && m.ID != d.member.ID {
			for _, row := range rows {
				if row["owner"] == m.ID {
					d.aquariumProbeFallback(m.ID, timedOut)
					break
				}
			}
		}
		result := aquariumRows(payload)
		probes[m.ID] = result
		return result
	}
	for _, m := range members {
		if ctx.Err() != nil {
			break
		}
		// Prefer the local fleet snapshot. When we already need the owner's
		// snapshot for schedules, use its newer power samples too.
		var missing []string
		for id, row := range rows {
			generation, _ := row["generation"].(string)
			if row["metadata"] == nil && row["owner"] == m.ID && generation != "" {
				missing = append(missing, id)
			}
		}
		if len(rows) != 0 && len(missing) == 0 {
			continue
		}
		candidate := probe(m)
		if len(rows) == 0 {
			if candidate != nil {
				rows = candidate
			}
			continue
		}
		now := float64(time.Now().UnixNano()) / 1e9
		for _, id := range missing {
			row := candidate[id]
			generation, _ := rows[id]["generation"].(string)
			if generation != "" && row["generation"] == generation && row["owner"] == m.ID &&
				row["available"] == true && row["state"] == "available" && aquariumFresh(row, now) {
				old := rows[id]
				oldStamp, _ := old["observed_at"].(float64)
				ownerStamp, _ := row["observed_at"].(float64)
				if old["available"] != true || !aquariumFresh(old, now) || ownerStamp >= oldStamp {
					rows[id] = row
				} else {
					old["metadata"] = row["metadata"]
				}
			}
		}
	}
	// A recent successful write can race a replica snapshot. Compare the
	// owner directly even when schedule metadata was already available.
	var overlays []aquariumExpectation
	for _, entry := range expected {
		if !time.Now().Before(entry.Until) {
			continue
		}
		old := rows[entry.Device]
		now := aquariumTimestamp(time.Now())
		state, stamp := entry.sample(old, now)
		confirmedAt := aquariumTimestamp(entry.ConfirmedAt)
		if state != entry.state() {
			for _, member := range members {
				if owner, _ := old["owner"].(string); owner != "" && owner != member.ID {
					continue
				}
				row := probe(member)[entry.Device]
				if row["owner"] != member.ID {
					continue
				}
				ownerState, ownerStamp := entry.sample(row, aquariumTimestamp(time.Now()))
				if ownerState == "Unknown" || ownerStamp < stamp {
					continue
				}
				if ownerState == entry.state() || ownerStamp > confirmedAt {
					rows[entry.Device] = row
					break
				}
			}
		}
		state, stamp = entry.sample(rows[entry.Device], aquariumTimestamp(time.Now()))
		if state != entry.state() && time.Now().Before(entry.Until) {
			if state != "Unknown" && stamp > confirmedAt {
				d.retireAquariumExpectation(entry)
			} else {
				overlays = append(overlays, entry)
			}
		}
	}
	d.reuseAquariumMetadata(rows, time.Now())
	now := float64(time.Now().UnixNano()) / 1e9
	snapshot := projectAquarium(rows, now)
	snapshot.WriteEnabled = writeEnabled
	ok := len(rows) != 0
	for _, entry := range overlays {
		if time.Now().Before(entry.Until) && d.hasAquariumExpectation(entry) {
			entry.overlay(&snapshot)
			ok = true
		}
	}
	return snapshot, ok
}

func projectAquarium(rows map[string]map[string]any, now float64) AquariumSnapshot {
	out := AquariumSnapshot{Version: 1, ObservedAt: now, Devices: make([]AquariumDevice, 0, len(aquariumDevices))}
	for _, definition := range aquariumDevices {
		row := rows[definition.id]
		device := AquariumDevice{ID: definition.id, Name: definition.name, State: "Unavailable", Timers: []AquariumTimer{}}
		switch {
		case row == nil:
		case !aquariumFresh(row, now) && (row["observed_at"] != nil || row["available"] == true):
			device.State = "Stale"
		default:
			device.State = "Unknown"
			if row["available"] == true && row["state"] == "available" {
				observed, _ := row["observed"].(map[string]any)
				if device.ID == "dosing" {
					device.Channels = make(map[string]string, len(aquariumDosingChannels))
					for _, channel := range aquariumDosingChannels {
						state := aquariumPowerState(observed[channel])
						device.Channels[channel] = state
						if state == "On" || state == "Off" && device.State == "Unknown" {
							device.State = state
						}
					}
				} else {
					value := observed["power"]
					if device.ID == "bar_light" {
						if value == nil {
							value = observed["light"]
						}
						if light, ok := value.(map[string]any); ok {
							value = light["on"]
						}
					}
					device.State = aquariumPowerState(value)
				}
				device.setSchedule(row, now)
			}
		}
		out.Devices = append(out.Devices, device)
	}
	return out
}

func aquariumPowerState(value any) string {
	if on, ok := value.(bool); ok {
		if on {
			return "On"
		}
		return "Off"
	}
	return "Unknown"
}

type aquariumToggle struct {
	Device  string  `json:"device"`
	Channel *string `json:"channel,omitempty"`
	On      *bool   `json:"on"`
}

// A confirmation covers only one power capability and stays private to the mesh.
type aquariumExpectation struct {
	aquariumToggle
	ConfirmedAt time.Time `json:"confirmed_at"`
	Until       time.Time `json:"until"`
	retired     bool
}

func (e aquariumExpectation) key() string {
	if e.Channel != nil {
		return e.Device + "/" + *e.Channel
	}
	return e.Device
}

func (e aquariumExpectation) state() string { return aquariumPowerState(*e.On) }

func aquariumTimestamp(t time.Time) float64 { return float64(t.UnixNano()) / 1e9 }

func (e aquariumExpectation) sample(row map[string]any, now float64) (string, float64) {
	if row["available"] != true || row["state"] != "available" || !aquariumFresh(row, now) {
		return "Unknown", 0
	}
	capability := "power"
	if e.Channel != nil {
		capability = *e.Channel
	}
	observed, _ := row["observed"].(map[string]any)
	value := observed[capability]
	if e.Device == "bar_light" {
		if value == nil {
			capability = "light"
			value = observed[capability]
		}
		if light, ok := value.(map[string]any); ok {
			value = light["on"]
		}
	}
	stamp, _ := row["observed_at"].(float64)
	if stamps, ok := row["observed_at_by_capability"].(map[string]any); ok {
		if at, ok := stamps[capability].(float64); ok && at >= stamp && at <= now {
			stamp = at
		}
	}
	return aquariumPowerState(value), stamp
}

func (e aquariumExpectation) overlay(snapshot *AquariumSnapshot) {
	for i := range snapshot.Devices {
		device := &snapshot.Devices[i]
		if device.ID != e.Device {
			continue
		}
		if e.Channel == nil {
			device.State = e.state()
			return
		}
		if device.Channels == nil {
			device.Channels = make(map[string]string, len(aquariumDosingChannels))
		}
		device.Channels[*e.Channel] = e.state()
		device.State = "Unknown"
		for _, value := range device.Channels {
			if value == "On" || value == "Off" && device.State == "Unknown" {
				device.State = value
			}
		}
		return
	}
}

func (d *Dashboard) hasAquariumExpectation(e aquariumExpectation) bool {
	d.aquariumMu.Lock()
	defer d.aquariumMu.Unlock()
	current := d.aquariumExpected[e.key()]
	return !current.retired && current.ConfirmedAt.Equal(e.ConfirmedAt)
}

func (d *Dashboard) retireAquariumExpectation(e aquariumExpectation) {
	d.aquariumMu.Lock()
	defer d.aquariumMu.Unlock()
	if current := d.aquariumExpected[e.key()]; current.ConfirmedAt.Equal(e.ConfirmedAt) {
		current.retired = true
		d.aquariumExpected[e.key()] = current
	}
}

func (d *Dashboard) aquariumProbeFallback(node string, timedOut bool) {
	if !d.aquariumDebug {
		return
	}
	d.aquariumMu.Lock()
	now := time.Now()
	if now.Sub(d.aquariumDebugAt) < time.Minute {
		d.aquariumMu.Unlock()
		return
	}
	d.aquariumDebugAt = now
	d.aquariumMu.Unlock()
	reason := "status unavailable"
	if timedOut {
		reason = "probe timeout"
	}
	fmt.Fprintf(os.Stderr, "DEBUG Aquarium using local fleet snapshot: owner %s %s\n", node, reason)
}

func decodeAquariumToggle(body io.Reader) (aquariumToggle, error) {
	var toggle aquariumToggle
	decoder := json.NewDecoder(body)
	invalid := errors.New("Expected a known aquarium power control and a boolean on value")
	start, err := decoder.Token()
	if err != nil || start != json.Delim('{') {
		return toggle, invalid
	}
	seen := make(map[string]bool, 3)
	for decoder.More() {
		token, err := decoder.Token()
		key, ok := token.(string)
		if err != nil || !ok || seen[key] {
			return toggle, invalid
		}
		seen[key] = true
		var field any
		switch key {
		case "device":
			field = &toggle.Device
		case "channel":
			field = &toggle.Channel
		case "on":
			field = &toggle.On
		default:
			return toggle, invalid
		}
		if decoder.Decode(field) != nil {
			return toggle, invalid
		}
	}
	if end, err := decoder.Token(); err != nil || end != json.Delim('}') {
		return toggle, invalid
	}
	if _, err := decoder.Token(); err != io.EOF || toggle.On == nil || seen["channel"] && toggle.Channel == nil {
		return toggle, invalid
	}
	if toggle.Device == "dosing" && toggle.Channel != nil {
		for _, channel := range aquariumDosingChannels {
			if *toggle.Channel == channel {
				return toggle, nil
			}
		}
	}
	if toggle.Device != "dosing" && toggle.Channel == nil {
		for _, device := range aquariumDevices {
			if toggle.Device == device.id {
				return toggle, nil
			}
		}
	}
	return toggle, invalid
}

func dashboardSameOrigin(r *http.Request) bool {
	origins := r.Header.Values("Origin")
	site := r.Header.Values("Sec-Fetch-Site")
	forwarded := r.Header.Values("X-Forwarded-Proto")
	if len(origins) != 1 || len(site) > 1 || len(site) == 1 && site[0] != "same-origin" {
		return false
	}
	// HAProxy removes client-supplied X-Forwarded-Proto on HTTP and sets it
	// only for the trusted HTTPS ingress. Check both approved public hosts.
	switch r.Host {
	case "192.168.1.186":
		return len(forwarded) == 0 && origins[0] == "http://192.168.1.186"
	case "cluster.huynm.dev":
		return len(forwarded) == 1 && forwarded[0] == "https" && origins[0] == "https://cluster.huynm.dev"
	}
	return false
}

type aquariumToggleResult struct {
	State string `json:"state"`
	On    *bool  `json:"on,omitempty"`
	Error string `json:"error,omitempty"`
}

func (d *Dashboard) submitAquariumToggle(ctx context.Context, toggle aquariumToggle) aquariumToggleResult {
	unknown := aquariumToggleResult{State: "unknown", Error: "Aquarium did not confirm the switch state."}
	ctx, cancel := context.WithTimeout(ctx, aquariumSubmitTimeout)
	defer cancel()
	dialer := net.Dialer{}
	conn, err := dialer.DialContext(ctx, "unix", d.aquariumSocket)
	if err != nil {
		return aquariumToggleResult{State: "unavailable", Error: "Aquarium power controls are unavailable."}
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	if json.NewEncoder(conn).Encode(toggle) != nil {
		return unknown
	}
	var reply aquariumToggleResult
	if json.NewDecoder(io.LimitReader(conn, 512)).Decode(&reply) != nil {
		return unknown
	}
	switch reply.State {
	case "confirmed":
		if reply.On != nil && *reply.On == *toggle.On {
			return aquariumToggleResult{State: "confirmed", On: reply.On}
		}
	case "busy":
		return aquariumToggleResult{State: reply.State, Error: "The device is busy."}
	case "unavailable":
		return aquariumToggleResult{State: reply.State, Error: "The device owner or switch state is unavailable."}
	case "writes_disabled":
		return aquariumToggleResult{State: reply.State, Error: "Aquarium power controls are disabled."}
	case "rejected":
		return aquariumToggleResult{State: reply.State, Error: "The device owner rejected the request."}
	case "mismatch":
		return aquariumToggleResult{State: reply.State, Error: "Read-back did not match the requested switch state."}
	}
	return unknown
}

func (d *Dashboard) handleAquariumToggle(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	respond := func(status int, result aquariumToggleResult) {
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(result)
	}
	reject := func(status int, reason string) {
		respond(status, aquariumToggleResult{State: "rejected", Error: reason})
	}
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		reject(http.StatusMethodNotAllowed, "Use POST for aquarium power controls.")
		return
	}
	if !dashboardSameOrigin(r) {
		reject(http.StatusForbidden, "Aquarium power controls require a same-origin request.")
		return
	}
	contentType := r.Header.Values("Content-Type")
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if len(contentType) != 1 || err != nil || mediaType != "application/json" {
		reject(http.StatusUnsupportedMediaType, "Send aquarium power controls as application/json.")
		return
	}
	if r.URL.RawQuery != "" || r.URL.ForceQuery {
		reject(http.StatusBadRequest, "Aquarium power controls do not accept query parameters.")
		return
	}
	toggle, err := decodeAquariumToggle(http.MaxBytesReader(w, r.Body, 512))
	if err != nil {
		reject(http.StatusBadRequest, err.Error()+".")
		return
	}
	_ = http.NewResponseController(w).SetWriteDeadline(time.Now().Add(4600 * time.Millisecond))
	result := d.submitAquariumToggle(r.Context(), toggle)
	status := http.StatusServiceUnavailable
	switch result.State {
	case "confirmed":
		confirmed := time.Now()
		d.invalidateAquariumPeers(r.Context(), &aquariumExpectation{
			aquariumToggle: toggle, ConfirmedAt: confirmed, Until: confirmed.Add(aquariumConfirmWindow),
		})
		status = http.StatusOK
	case "busy", "mismatch", "rejected":
		if result.State == "mismatch" {
			d.invalidateAquariumPeers(r.Context())
		}
		status = http.StatusConflict
	case "unknown":
		d.invalidateAquariumPeers(r.Context())
		status = http.StatusGatewayTimeout
	}
	respond(status, result)
}

const aquariumPath = "/api/cluster/aquarium"

type aquariumLogReply struct {
	State    string          `json:"state"`
	Status   int             `json:"status"`
	Data     json.RawMessage `json:"data"`
	Replicas int             `json:"replicas,omitempty"`
	Error    string          `json:"error,omitempty"`
}

func (d *Dashboard) aquariumLog(ctx context.Context, request map[string]any) (reply aquariumLogReply, err error) {
	ctx, cancel := context.WithTimeout(ctx, aquariumSubmitTimeout)
	defer cancel()
	var dialer net.Dialer
	conn, err := dialer.DialContext(ctx, "unix", d.aquariumSocket)
	if err != nil {
		return reply, err
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	if err = json.NewEncoder(conn).Encode(request); err != nil {
		return reply, err
	}
	err = json.NewDecoder(io.LimitReader(conn, 3<<20)).Decode(&reply)
	return reply, err
}

func aquariumQuery(r *http.Request, key string) (string, bool) {
	query, err := url.ParseQuery(r.URL.RawQuery)
	if err != nil {
		return "", false
	}
	if len(query) == 0 && !r.URL.ForceQuery && r.URL.RawQuery == "" {
		return "", true
	}
	values := query[key]
	if len(query) != 1 || len(values) != 1 || values[0] == "" {
		return "", false
	}
	return values[0], true
}

func filterAquariumView(snapshot AquariumSnapshot, view string) map[string]any {
	devices := make([]map[string]any, 0, 4)
	for _, device := range snapshot.Devices {
		if device.ID == "co2_reactor" {
			continue
		}
		row := map[string]any{"id": device.ID, "name": device.Name, "timers": device.Timers}
		if view != "schedules" && device.ScheduleStatus == "cloud_stale" {
			row["timers"] = nil
		}
		if view != "schedules" {
			row["state"] = device.State
		}
		if view == "devices" && device.Channels != nil {
			row["channels"] = device.Channels
		}
		if view == "today" && device.ScheduleState != "" {
			row["schedule_state"] = device.ScheduleState
		}
		if view == "schedules" {
			row["schedule_status"] = device.ScheduleStatus
			row["schedule_state"] = device.ScheduleState
		}
		devices = append(devices, row)
	}
	data := map[string]any{"observed_at": snapshot.ObservedAt, "devices": devices}
	if view == "devices" {
		data["write_enabled"] = snapshot.WriteEnabled
	}
	return data
}

type aquariumRead struct {
	ready    chan struct{}
	expires  time.Time
	snapshot AquariumSnapshot
	ok       bool
	views    map[string]func() []byte
}

func (d *Dashboard) readAquarium() *aquariumRead {
	d.aquariumMu.Lock()
	defer d.aquariumMu.Unlock()
	now := time.Now()
	if cached := d.aquariumRead; cached != nil {
		select {
		case <-cached.ready:
			if now.Before(cached.expires) {
				return cached
			}
		default:
			// A short TTL can elapse during an owner probe. Share the in-flight
			// read instead of starting another probe for each browser request.
			return cached
		}
	}
	expires := now.Add(aquariumReadTTL)
	var expected []aquariumExpectation
	for key, entry := range d.aquariumExpected {
		if !now.Before(entry.Until) {
			delete(d.aquariumExpected, key)
		} else if !entry.retired {
			expected = append(expected, entry)
			if short := now.Add(aquariumConfirmReadTTL); short.Before(expires) {
				expires = short
			}
			if entry.Until.Before(expires) {
				expires = entry.Until
			}
		}
	}
	read := &aquariumRead{
		ready:   make(chan struct{}),
		expires: expires,
		views:   make(map[string]func() []byte, 4),
	}
	loadLog := func(command string) json.RawMessage {
		ctx, cancel := context.WithTimeout(context.Background(), 1600*time.Millisecond)
		defer cancel()
		reply, err := d.aquariumLog(ctx, map[string]any{"command": command})
		if err != nil || reply.State != "ok" {
			return nil
		}
		return reply.Data
	}
	feeder := sync.OnceValue(func() json.RawMessage { return loadLog("feeder get") })
	water := sync.OnceValue(func() json.RawMessage { return loadLog("water list") })
	for _, view := range []string{"", "today", "devices", "schedules"} {
		read.views[view] = sync.OnceValue(func() []byte {
			var feed, tests json.RawMessage
			switch view {
			case "today":
				waterReady := make(chan json.RawMessage, 1)
				go func() { waterReady <- water() }()
				feed, tests = feeder(), <-waterReady
			case "schedules":
				feed = feeder()
			}
			<-read.ready
			var data any = read.snapshot
			if view != "" {
				filtered := filterAquariumView(read.snapshot, view)
				if view == "today" || view == "schedules" {
					filtered["feeder"] = feed
				}
				if view == "today" {
					filtered["water"] = tests
				}
				data = filtered
			}
			var encoded bytes.Buffer
			_ = json.NewEncoder(&encoded).Encode(data)
			return encoded.Bytes()
		})
	}
	d.aquariumRead = read
	go func() {
		// Shared reads have bounded probes and survive the first client's disconnect.
		read.snapshot, read.ok = d.aquarium(context.Background(), expected)
		close(read.ready)
	}()
	return read
}

func (d *Dashboard) invalidateAquarium(expected *aquariumExpectation) {
	d.aquariumMu.Lock()
	if expected != nil && time.Now().Before(expected.Until) {
		if d.aquariumExpected == nil {
			d.aquariumExpected = make(map[string]aquariumExpectation)
		}
		if old := d.aquariumExpected[expected.key()]; expected.ConfirmedAt.After(old.ConfirmedAt) {
			d.aquariumExpected[expected.key()] = *expected
		}
	}
	// Detach in-flight reads so they cannot repopulate the cache after a write.
	d.aquariumRead = nil
	d.aquariumMu.Unlock()
}

func (d *Dashboard) invalidateAquariumPeers(ctx context.Context, entries ...*aquariumExpectation) {
	var expected *aquariumExpectation
	var body []byte
	if len(entries) != 0 {
		expected = entries[0]
		body, _ = json.Marshal(expected)
	}
	d.invalidateAquarium(expected)
	// The VIP can send the immediate read-back to any healthy dashboard.
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 150*time.Millisecond)
	defer cancel()
	var peers sync.WaitGroup
	for _, member := range d.config.Members {
		if member.ID == d.config.Node {
			continue
		}
		peers.Add(1)
		go func() {
			defer peers.Done()
			url := "http://" + net.JoinHostPort(member.Private, strconv.Itoa(d.config.Port)) + aquariumInvalidatePath
			req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
			if err != nil {
				return
			}
			if expected != nil {
				req.Header.Set("Content-Type", "application/json")
			}
			if res, err := d.client.Do(req); err == nil {
				res.Body.Close()
			}
		}()
	}
	peers.Wait()
}

func (d *Dashboard) receiveAquariumInvalidation(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		http.Error(w, "Method not supported.", http.StatusMethodNotAllowed)
		return
	}
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 512))
	decoder.DisallowUnknownFields()
	var entry aquariumExpectation
	err := decoder.Decode(&entry)
	if err == io.EOF {
		d.invalidateAquarium(nil)
		w.WriteHeader(http.StatusNoContent)
		return
	}
	host, _, _ := net.SplitHostPort(r.RemoteAddr)
	meshPeer := false
	for _, member := range d.config.Members {
		meshPeer = meshPeer || host == member.Private
	}
	if !meshPeer {
		http.Error(w, "Peer confirmation requires a mesh address.", http.StatusForbidden)
		return
	}
	var extra any
	toggle, _ := json.Marshal(entry.aquariumToggle)
	_, invalidToggle := decodeAquariumToggle(bytes.NewReader(toggle))
	now := time.Now()
	if err != nil || decoder.Decode(&extra) != io.EOF || invalidToggle != nil ||
		entry.ConfirmedAt.After(now.Add(time.Second)) ||
		!entry.Until.Equal(entry.ConfirmedAt.Add(aquariumConfirmWindow)) {
		http.Error(w, "Invalid peer confirmation.", http.StatusBadRequest)
		return
	}
	d.invalidateAquarium(&entry)
	w.WriteHeader(http.StatusNoContent)
}

func (d *Dashboard) handleAquariumView(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		w.Header().Set("Allow", http.MethodGet)
		http.Error(w, "Read-only API", http.StatusMethodNotAllowed)
		return
	}
	view, valid := aquariumQuery(r, "view")
	if !valid || view != "" && view != "today" && view != "devices" && view != "schedules" {
		http.Error(w, "Invalid aquarium view", http.StatusBadRequest)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	read := d.readAquarium()
	data := read.views[view]()
	if !read.ok {
		w.WriteHeader(http.StatusServiceUnavailable)
	}
	_, _ = w.Write(data)
}

func (d *Dashboard) handleAquariumLog(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	sendError := func(status int, message string) {
		w.WriteHeader(status)
		_ = json.NewEncoder(w).Encode(map[string]string{"error": message})
	}
	request := make(map[string]any)
	var command, allow string
	switch r.URL.Path {
	case aquariumPath + "/feeder":
		allow = "GET, PUT"
		switch r.Method {
		case http.MethodGet:
			command = "feeder get"
		case http.MethodPut:
			command = "feeder put"
		}
	case aquariumPath + "/water":
		allow = "GET, POST"
		switch r.Method {
		case http.MethodGet:
			command = "water list"
		case http.MethodPost:
			command = "water add"
		}
	default:
		id := strings.TrimPrefix(r.URL.Path, aquariumPath+"/water/")
		if len(id) != 32 || strings.Trim(id, "0123456789abcdef") != "" {
			sendError(http.StatusBadRequest, "Invalid water test ID.")
			return
		}
		request["id"] = id
		allow = "PUT, DELETE"
		switch r.Method {
		case http.MethodPut:
			command = "water update"
		case http.MethodDelete:
			command = "water delete"
		}
	}
	if command == "" {
		w.Header().Set("Allow", allow)
		sendError(http.StatusMethodNotAllowed, "Method not supported.")
		return
	}
	request["command"] = command
	write := r.Method != http.MethodGet
	if write && !dashboardSameOrigin(r) {
		sendError(http.StatusForbidden, "Aquarium writes require a same-origin request.")
		return
	}
	query := ""
	if command == "water list" {
		query = "days"
	}
	days, valid := aquariumQuery(r, query)
	if !valid || query == "" && days != "" {
		sendError(http.StatusBadRequest, "Invalid aquarium query.")
		return
	}
	if command == "water list" {
		if days == "" {
			days = "90"
		}
		switch days {
		case "1", "7", "30", "90", "365":
			request["days"], _ = strconv.Atoi(days)
		default:
			sendError(http.StatusBadRequest, "Invalid water history range.")
			return
		}
	}
	if r.Method == http.MethodPut || r.Method == http.MethodPost {
		mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
		if len(r.Header.Values("Content-Type")) != 1 || err != nil || mediaType != "application/json" {
			sendError(http.StatusUnsupportedMediaType, "Send aquarium data as application/json.")
			return
		}
		var body map[string]json.RawMessage
		input := json.NewDecoder(http.MaxBytesReader(w, r.Body, 12288))
		if input.Decode(&body) != nil || body == nil || input.Decode(new(any)) != io.EOF {
			sendError(http.StatusBadRequest, "Invalid aquarium data.")
			return
		}
		if command == "feeder put" {
			if len(body) != 1 || len(body["feeds"]) == 0 || body["feeds"][0] != '[' {
				sendError(http.StatusBadRequest, "Send a list of feeds.")
				return
			}
			request["feeds"] = body["feeds"]
		} else {
			request["test"] = body
		}
	}
	if write {
		_ = http.NewResponseController(w).SetWriteDeadline(time.Now().Add(4600 * time.Millisecond))
	}
	reply, err := d.aquariumLog(r.Context(), request)
	if err != nil || reply.State != "ok" || write && reply.Replicas < 2 {
		if err == nil && (reply.Status == 400 || reply.Status == 404 || reply.Status == 503) {
			sendError(reply.Status, reply.Error)
		} else if write {
			sendError(http.StatusServiceUnavailable, "Aquarium needs two nodes to save.")
		} else {
			sendError(http.StatusServiceUnavailable, "Aquarium log is unavailable.")
		}
		return
	}
	if write {
		d.invalidateAquariumPeers(r.Context())
		if r.Method == http.MethodPost {
			w.WriteHeader(http.StatusCreated)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"data": reply.Data, "replicas": reply.Replicas})
	} else {
		_ = json.NewEncoder(w).Encode(reply.Data)
	}
}

func (device *AquariumDevice) setSchedule(row map[string]any, now float64) {
	metadata, _ := row["metadata"].(map[string]any)
	// Device-wide schedules can be repeated on several capabilities. Prefer
	// the cloud record when present, then one local record with timers.
	keys := make([]string, 0, len(metadata))
	for key := range metadata {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	var selected map[string]any
	for _, key := range keys {
		value, _ := metadata[key].(map[string]any)
		status, _ := value["schedule_status"].(string)
		if strings.HasPrefix(status, "cloud") {
			selected = value
			break
		}
		if selected == nil || selected["timers"] == nil && value["timers"] != nil {
			selected = value
		}
	}
	status, _ := selected["schedule_status"].(string)
	switch status {
	case "cloud", "local_fields", "cloud_auth_expired", "cloud_stale", "cloud_error", "cloud_not_supported":
		device.ScheduleStatus = status
	default:
		device.ScheduleStatus = "unknown"
	}
	updated, hasUpdate := selected["schedule_updated_at"].(float64)
	if hasUpdate {
		device.ScheduleUpdatedAt = &updated
	}
	if status == "cloud_auth_expired" {
		device.ScheduleState = "Cloud auth expired"
	}
	validStamp := hasUpdate && updated > 0 && updated <= now
	if status == "cloud_stale" || (status == "cloud" && validStamp && now-updated > 630) {
		device.ScheduleStatus = "cloud_stale"
		device.ScheduleState = "Schedule stale"
	}
	if status != "local_fields" && !((status == "cloud" || status == "cloud_stale") && validStamp) {
		return
	}
	timers, _ := selected["timers"].([]any)
	for _, raw := range timers[:min(len(timers), 16)] {
		timer, _ := raw.(map[string]any)
		enabled, ok := timer["enabled"].(bool)
		if !ok {
			continue
		}
		field := func(key string) string {
			value, _ := timer[key].(string)
			if len(value) > 80 || strings.IndexFunc(value, func(r rune) bool { return r < 32 }) >= 0 {
				return ""
			}
			return value
		}
		out := AquariumTimer{
			Type: field("type"), At: field("at"), Repeat: field("repeat"), Action: field("action"),
			Channel: field("channel"), Timezone: field("timezone"), Enabled: enabled,
		}
		if color := field("color"); len(color) == 7 && color[0] == '#' &&
			strings.IndexFunc(color[1:], func(r rune) bool { return !strings.ContainsRune("0123456789abcdefABCDEF", r) }) < 0 {
			out.Color = color
		}
		if brightness, ok := timer["brightness"].(float64); ok && brightness >= 0 && brightness <= 100 && math.Trunc(brightness) == brightness {
			value := int(brightness)
			out.Brightness = &value
		}
		device.Timers = append(device.Timers, out)
	}
}

const cameraAPI = "/cameras/api/"
const cameraPTZPath = cameraAPI + "ptz"
const cameraBridgePath = "/run/desk-camera/bridge.sock"

var cameraDefinitions = [...]struct{ id, workload, stream string }{
	{"bed", "tapo_c222_160", "bed"},
	{"living", "tapo_c222_161", "cam161"},
	{"guess", "tapo_c222_163", "cam163"},
}

type cameraStatus struct {
	Online bool   `json:"online"`
	Relay  string `json:"relay,omitempty"`
}

type cameraService struct {
	mu         sync.Mutex
	status     [len(cameraDefinitions)]cameraStatus
	moves      [len(cameraDefinitions)]sync.Mutex
	bridgePath string
	clients    map[netip.Addr]int
	total      int
	snapshots  int
	configPath string
	relay      string
}

type cameraMove struct {
	X int `json:"x"`
	Y int `json:"y"`
}

// The HA bundle's tapo_control/number.py defaults to 15 degrees.
// Its button.py sends positive X for right and positive Y for up.
var cameraDirections = map[string]cameraMove{
	"left": {X: -15}, "right": {X: 15}, "up": {Y: 15}, "down": {Y: -15},
}

type cameraPTZResult struct {
	State  string `json:"state"`
	Reason string `json:"reason"`
}

type cameraCommandBinding struct {
	Version    int    `json:"version"`
	Workload   string `json:"workload"`
	Generation string `json:"generation"`
	RequestID  string `json:"request_id"`
}

type cameraCommandRequest struct {
	cameraCommandBinding
	Operation string      `json:"operation"`
	Command   string      `json:"command,omitempty"`
	Arguments *cameraMove `json:"arguments,omitempty"`
	Deadline  float64     `json:"deadline,omitempty"`
}

type cameraBridgeRequest struct {
	Action   string                `json:"action"`
	Workload string                `json:"workload"`
	Node     string                `json:"node,omitempty"`
	Request  *cameraCommandRequest `json:"request,omitempty"`
}

func (c *cameraService) bridgeRPC(ctx context.Context, request cameraBridgeRequest, reply any) error {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	path := c.bridgePath
	if path == "" {
		path = cameraBridgePath
	}
	conn, err := (&net.Dialer{}).DialContext(ctx, "unix", path)
	if err != nil {
		return err
	}
	defer conn.Close()
	deadline, _ := ctx.Deadline()
	_ = conn.SetDeadline(deadline)
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	if err := json.NewEncoder(conn).Encode(request); err != nil {
		return err
	}
	line, err := bufio.NewReaderSize(conn, 4096).ReadSlice('\n')
	if err != nil {
		return err
	}
	var envelope struct {
		OK    bool            `json:"ok"`
		Value json.RawMessage `json:"value"`
	}
	if json.Unmarshal(line, &envelope) != nil || !envelope.OK {
		return errors.New("camera bridge unavailable")
	}
	return json.Unmarshal(envelope.Value, reply)
}

func (c *cameraService) move(ctx context.Context, workload string, move cameraMove) (int, cameraPTZResult) {
	var owner struct {
		Node       string `json:"node"`
		Generation string `json:"generation"`
	}
	if err := c.bridgeRPC(ctx, cameraBridgeRequest{Action: "command_owner", Workload: workload}, &owner); err != nil ||
		owner.Node == "" || owner.Generation == "" || ctx.Err() != nil {
		return http.StatusServiceUnavailable, cameraPTZResult{"rejected", "no_owner"}
	}
	var id [16]byte
	if _, err := rand.Read(id[:]); err != nil {
		return http.StatusServiceUnavailable, cameraPTZResult{"rejected", "request_unavailable"}
	}

	// Finish polling under the same camera lock if the HTTP client disconnects.
	end := time.Now().Add(18 * time.Second)
	ctx, cancel := context.WithDeadline(context.WithoutCancel(ctx), end)
	defer cancel()
	binding := cameraCommandBinding{1, workload, owner.Generation, fmt.Sprintf("%x", id)}
	call := cameraBridgeRequest{Action: "command", Workload: workload, Node: owner.Node, Request: &cameraCommandRequest{
		cameraCommandBinding: binding, Operation: "submit", Command: "ptz_move", Arguments: &move,
		Deadline: float64(end.UnixNano()) / 1e9,
	}}
	poll := cameraCommandRequest{cameraCommandBinding: binding, Operation: "result"}
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	for {
		var receipt struct {
			cameraCommandBinding
			cameraPTZResult
		}
		err := c.bridgeRPC(ctx, call, &receipt)
		if err == nil && receipt.cameraCommandBinding == binding && receipt.Reason != "" && receipt.Reason != "unknown_request" {
			switch receipt.State {
			case "acknowledged", "reconciled", "unknown", "rejected":
				return http.StatusOK, receipt.cameraPTZResult
			}
		}
		// A lost submit reply or an early unknown_request leaves the outcome open.
		call.Request = &poll
		select {
		case <-ticker.C:
		case <-ctx.Done():
			return http.StatusOK, cameraPTZResult{"unknown", "outcome_unknown"}
		}
	}
}

func decodeCameraPTZ(body io.Reader) (string, string, bool) {
	decoder := json.NewDecoder(body)
	if start, err := decoder.Token(); err != nil || start != json.Delim('{') {
		return "", "", false
	}
	fields := make(map[string]string, 2)
	for decoder.More() {
		key, err := decoder.Token()
		if err != nil || key != "camera" && key != "direction" {
			return "", "", false
		}
		name := key.(string)
		if _, duplicate := fields[name]; duplicate {
			return "", "", false
		}
		var value string
		if decoder.Decode(&value) != nil || value == "" {
			return "", "", false
		}
		fields[name] = value
	}
	if end, err := decoder.Token(); err != nil || end != json.Delim('}') {
		return "", "", false
	}
	_, err := decoder.Token()
	return fields["camera"], fields["direction"], err == io.EOF && len(fields) == 2
}

func (c *cameraService) handlePTZ(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	respond := func(code int, result cameraPTZResult) {
		w.WriteHeader(code)
		_ = json.NewEncoder(w).Encode(result)
	}
	reject := func(code int, reason string) { respond(code, cameraPTZResult{"rejected", reason}) }
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		reject(http.StatusMethodNotAllowed, "method_not_allowed")
		return
	}
	if !dashboardSameOrigin(r) {
		reject(http.StatusForbidden, "same_origin_required")
		return
	}
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if len(r.Header.Values("Content-Type")) != 1 || err != nil || mediaType != "application/json" {
		reject(http.StatusUnsupportedMediaType, "json_required")
		return
	}
	id, direction, valid := decodeCameraPTZ(http.MaxBytesReader(w, r.Body, 256))
	move, cardinal := cameraDirections[direction]
	if !valid || !cardinal || r.URL.RawQuery != "" || r.URL.ForceQuery {
		reject(http.StatusBadRequest, "invalid_request")
		return
	}
	for index, camera := range cameraDefinitions {
		if camera.id != id {
			continue
		}
		if !c.moves[index].TryLock() {
			reject(http.StatusConflict, "busy")
			return
		}
		defer c.moves[index].Unlock()
		_ = http.NewResponseController(w).SetWriteDeadline(time.Now().Add(21 * time.Second))
		respond(c.move(r.Context(), camera.workload, move))
		return
	}
	reject(http.StatusBadRequest, "invalid_request")
}

var cameraTransport = &http.Transport{
	DialContext:           (&net.Dialer{Timeout: 2 * time.Second}).DialContext,
	ResponseHeaderTimeout: 2500 * time.Millisecond,
	IdleConnTimeout:       30 * time.Second,
	MaxIdleConnsPerHost:   2,
}

func (d *Dashboard) collectCameras(ctx context.Context) {
	urls := make([]string, 0, len(d.config.Members))
	for _, member := range d.config.Members {
		urls = append(urls, "http://"+net.JoinHostPort(member.Private, "20226")+"/status")
	}
	var status [len(cameraDefinitions)]cameraStatus
	var owners [len(cameraDefinitions)]int
	for index, reply := range parallelGets(ctx, d, urls) {
		member := d.config.Members[index]
		observedAt, _ := reply["observed_at"].(float64)
		age := float64(time.Now().UnixNano())/1e9 - observedAt
		if reply["node"] != member.ID || age < -3 || age >= 10 {
			continue
		}
		rows, _ := reply["cameras"].([]any)
		for id, camera := range cameraDefinitions {
			for _, entry := range rows {
				row, _ := entry.(map[string]any)
				if row["workload"] == camera.workload && row["local_ready"] == true {
					owners[id]++
					status[id] = cameraStatus{Online: true, Relay: member.ID}
					break
				}
			}
		}
	}
	for id := range status {
		if owners[id] != 1 {
			status[id] = cameraStatus{}
		}
	}
	d.cameras.mu.Lock()
	d.cameras.status = status
	d.cameras.mu.Unlock()
}

func (c *cameraService) reserve(client netip.Addr) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.clients[client] >= 6 || c.total >= 24 {
		return false
	}
	if c.clients == nil {
		c.clients = make(map[netip.Addr]int)
	}
	c.clients[client]++
	c.total++
	return true
}

func (c *cameraService) release(client netip.Addr) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.clients[client]--
	if c.clients[client] == 0 {
		delete(c.clients, client)
	}
	c.total--
}

func cameraSource(query string) string {
	values, err := url.ParseQuery(query)
	if err != nil || len(values) != 1 || len(values["src"]) != 1 {
		return ""
	}
	src := values.Get("src")
	for _, camera := range cameraDefinitions {
		if src == camera.stream+"_hd" || src == camera.stream+"_sd" {
			return src
		}
	}
	return ""
}

func (c *cameraService) handle(w http.ResponseWriter, r *http.Request) {
	endpoint := strings.TrimPrefix(r.URL.Path, cameraAPI)
	switch endpoint {
	case "status":
		if r.URL.RawQuery != "" {
			http.Error(w, "Query not supported", http.StatusBadRequest)
			return
		}
		c.mu.Lock()
		status := c.status
		c.mu.Unlock()
		result := make(map[string]cameraStatus, len(status))
		for id, camera := range cameraDefinitions {
			result[camera.id] = status[id]
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(result)
		return
	case "ws", "frame.jpeg":
	default:
		http.NotFound(w, r)
		return
	}
	src := cameraSource(r.URL.RawQuery)
	if src == "" {
		http.Error(w, "Unknown camera stream", http.StatusBadRequest)
		return
	}
	if endpoint == "ws" {
		if !dashboardSameOrigin(r) {
			http.Error(w, "Camera streams require a same-origin request", http.StatusForbidden)
			return
		}
		if !strings.EqualFold(r.Header.Get("Upgrade"), "websocket") {
			http.Error(w, "WebSocket upgrade required", http.StatusBadRequest)
			return
		}
		client, err := netip.ParseAddr(r.Header.Get("X-Desk-Camera-Client"))
		if err != nil {
			address, _ := netip.ParseAddrPort(r.RemoteAddr)
			client = address.Addr()
		}
		client = client.Unmap()
		if !c.reserve(client) {
			http.Error(w, "Too many camera streams", http.StatusTooManyRequests)
			return
		}
		defer c.release(client)
	} else {
		c.mu.Lock()
		if c.snapshots >= 3 {
			c.mu.Unlock()
			http.Error(w, "Too many camera snapshots", http.StatusTooManyRequests)
			return
		}
		c.snapshots++
		c.mu.Unlock()
		defer func() {
			c.mu.Lock()
			c.snapshots--
			c.mu.Unlock()
		}()
	}
	var config struct {
		Relay struct{ User, Password string }
	}
	raw, err := os.ReadFile(c.configPath)
	if err != nil || json.Unmarshal(raw, &config) != nil || config.Relay.User == "" || config.Relay.Password == "" {
		http.Error(w, "Camera relay unavailable", http.StatusServiceUnavailable)
		return
	}
	target := &url.URL{Scheme: "http", Host: c.relay, Path: "/api/" + endpoint, RawQuery: url.Values{"src": {src}}.Encode()}
	if endpoint == "frame.jpeg" {
		ctx, cancel := context.WithTimeout(r.Context(), 2800*time.Millisecond)
		defer cancel()
		req, _ := http.NewRequestWithContext(ctx, http.MethodGet, target.String(), nil)
		req.SetBasicAuth(config.Relay.User, config.Relay.Password)
		res, err := cameraTransport.RoundTrip(req)
		if err == nil {
			defer res.Body.Close()
			if res.StatusCode == http.StatusOK && res.Header.Get("Content-Type") == "image/jpeg" {
				const maxFrame = 4 << 20
				frame, err := io.ReadAll(io.LimitReader(res.Body, maxFrame+1))
				if err == nil && len(frame) <= maxFrame {
					w.Header().Set("Content-Type", "image/jpeg")
					_, _ = w.Write(frame)
					return
				}
			}
		}
		http.Error(w, "Camera snapshot unavailable", http.StatusBadGateway)
		return
	}
	// ReverseProxy bridges both directions and closes the upstream on a downstream disconnect.
	proxy := httputil.ReverseProxy{
		Transport: cameraTransport,
		Rewrite: func(req *httputil.ProxyRequest) {
			req.Out.URL = target
			req.Out.Host = target.Host
			req.Out.Body = nil
			req.Out.ContentLength = 0
			req.Out.TransferEncoding = nil
			req.Out.Trailer = nil
			req.Out.Header = make(http.Header)
			for _, name := range []string{"Connection", "Upgrade", "Sec-WebSocket-Key", "Sec-WebSocket-Version"} {
				req.Out.Header.Set(name, r.Header.Get(name))
			}
			req.Out.SetBasicAuth(config.Relay.User, config.Relay.Password)
		},
		ModifyResponse: func(res *http.Response) error {
			if res.StatusCode != http.StatusSwitchingProtocols {
				return errors.New("camera relay declined upgrade")
			}
			for name := range res.Header {
				switch name {
				case "Connection", "Upgrade", "Sec-Websocket-Accept":
				default:
					res.Header.Del(name)
				}
			}
			res.Header.Set("Cache-Control", "no-store")
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			http.Error(w, "Camera stream unavailable", http.StatusBadGateway)
		},
	}
	proxy.ServeHTTP(w, r)
}

func (d *Dashboard) handle(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	if !d.allowed(r) {
		http.Error(w, "Forbidden", 403)
		return
	}
	if r.URL.Path == aquariumInvalidatePath {
		d.receiveAquariumInvalidation(w, r)
		return
	}
	if r.URL.Path == aquariumTogglePath {
		d.handleAquariumToggle(w, r)
		return
	}
	if r.URL.Path == aquariumPath {
		d.handleAquariumView(w, r)
		return
	}
	if r.URL.Path == aquariumPath+"/feeder" || r.URL.Path == aquariumPath+"/water" ||
		strings.HasPrefix(r.URL.Path, aquariumPath+"/water/") {
		d.handleAquariumLog(w, r)
		return
	}
	if r.URL.Path == cameraPTZPath {
		d.cameras.handlePTZ(w, r)
		return
	}
	if r.Method != "GET" {
		w.Header().Set("Allow", "GET")
		http.Error(w, "Read-only API", 405)
		return
	}
	if strings.HasPrefix(r.URL.Path, cameraAPI) {
		d.cameras.handle(w, r)
		return
	}
	if r.URL.RawQuery != "" {
		http.Error(w, "Query not supported", 400)
		return
	}
	if serveUIAsset(w, r, "/etc/desk-ui") {
		return
	}
	switch r.URL.Path {
	case "/cameras":
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		http.ServeFile(w, r, "/etc/desk-ui/cameras.html")
		return
	case "/aquarium-view.js", "/cameras-view.js":
		d.uiScripts.serve(w, r, filepath.Join("/etc/desk-ui", r.URL.Path))
		return
	case "/cameras/vendor/video-rtc.js", "/cameras/vendor/video-stream.js":
		w.Header().Set("Content-Type", "application/javascript")
		http.ServeFile(w, r, filepath.Join("/etc/desk-ui", r.URL.Path))
		return
	case "/aquarium":
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		http.ServeFile(w, r, "/etc/desk-ui/aquarium.html")
		return
	case "/":
		// A normal backend response avoids HAProxy's small inline-return buffer.
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		http.ServeFile(w, r, "/etc/desk-ui/index.html")
		return
	}
	d.mu.RLock()
	defer d.mu.RUnlock()
	var value any
	switch r.URL.Path {
	case "/health":
		// Stay available when peers fail, but never admit a collector that rejects its own snapshot.
		ready := len(d.snapshot.Nodes) == len(d.config.Members) && time.Since(d.snapshot.At) < staleAfter && validateNode(d.local, d.member, time.Now())
		if !ready {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
		value = map[string]bool{"ready": ready}
	case "/local":
		value = d.local
	case "/api/cluster/status":
		value = d.snapshot
	case "/api/cluster/panel":
		panel := panelSnapshot(d.snapshot, d.config.Members, time.Now())
		raw, err := json.Marshal(panel)
		if err != nil || len(raw) > panelMaxBytes {
			http.Error(w, "Panel projection unavailable", http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Retry-After", "5")
		w.Header().Set("Content-Length", strconv.Itoa(len(raw)))
		if panel.State == "unavailable" {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
		_, _ = w.Write(raw)
		return
	default:
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(value)
}
func loadConfig(path string) (Config, error) {
	var c Config
	raw, e := os.ReadFile(path)
	if e != nil {
		return c, e
	}
	if len(raw) > 16384 || json.Unmarshal(raw, &c) != nil || c.Port < 1024 || c.Port > 65535 || len(c.Members) != 3 {
		return c, errors.New("invalid configuration")
	}
	ids, ips := map[string]bool{}, map[string]bool{}
	found := false
	for _, m := range c.Members {
		if m.ID != "deskb1x" && m.ID != "deskb2x" && m.ID != "deskb3x" || ids[m.ID] || ips[m.Private] || net.ParseIP(m.Private) == nil || !net.ParseIP(m.Private).IsPrivate() || net.ParseIP(m.Management) == nil || !net.ParseIP(m.Management).IsPrivate() {
			return c, errors.New("invalid member")
		}
		ids[m.ID] = true
		ips[m.Private] = true
		if m.ID == c.Node {
			found = true
		}
	}
	if !found {
		return c, errors.New("invalid local member")
	}
	if c.ClientURL != "" {
		u, e := url.Parse(c.ClientURL)
		if e != nil || u.Scheme != "http" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || u.Path != "/" || u.Port() != "8080" {
			return c, errors.New("invalid client URL")
		}
		ip := net.ParseIP(u.Hostname())
		if ip == nil || !ip.IsPrivate() || ip.To4() == nil {
			return c, errors.New("invalid client address")
		}
	}
	return c, nil
}
func main() {
	path := "/etc/desk-dashboard/config.json"
	if len(os.Args) == 3 && os.Args[1] == "--config" {
		path = os.Args[2]
	}
	config, e := loadConfig(path)
	if e != nil {
		fmt.Fprintln(os.Stderr, "Dashboard configuration unavailable")
		os.Exit(1)
	}
	d := &Dashboard{config: config, started: time.Now().UTC(), slowConfig: map[string]SyncStatus{}, client: &http.Client{Timeout: 1800 * time.Millisecond, Transport: &http.Transport{Proxy: nil, MaxIdleConns: 16, MaxIdleConnsPerHost: 2, IdleConnTimeout: 45 * time.Second}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
	for _, m := range config.Members {
		if m.ID == config.Node {
			d.member = m
		}
	}
	d.aquariumSocket = "/run/desk-smart-devices/aquarium.sock"
	d.aquariumDebug = os.Getenv("DESK_DASHBOARD_AQUARIUM_DEBUG") == "1"
	d.cameras.configPath = "/etc/desk-camera/config.json"
	d.cameras.relay = "127.0.0.1:1986"
	d.local = unknown(d.member)
	d.snapshot = Snapshot{Protocol: protocol, Nodes: []Node{}, Events: []Event{}}
	ctx, cancel := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer cancel()
	go func() {
		ticker := time.NewTicker(interval)
		defer ticker.Stop()
		for {
			d.collectCameras(ctx)
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
			}
		}
	}()
	// One bounded collector per node. Browser polls are cached and cannot multiply probes.
	go func() {
		ticker := time.NewTicker(interval)
		defer ticker.Stop()
		for {
			sample, cancelSample := context.WithTimeout(ctx, 4*time.Second)
			d.collect(sample)
			cancelSample()
			peers, cancelPeers := context.WithTimeout(ctx, 2*time.Second)
			d.aggregate(peers)
			cancelPeers()
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
			}
		}
	}()
	if config.MonitoringPlacement {
		go d.monitorAgent(ctx)
	}
	server := &http.Server{Addr: net.JoinHostPort(d.member.Private, strconv.Itoa(config.Port)), Handler: http.HandlerFunc(d.handle), ReadHeaderTimeout: 2 * time.Second, ReadTimeout: 3 * time.Second, WriteTimeout: 3 * time.Second, IdleTimeout: 15 * time.Second, MaxHeaderBytes: 8192}
	go func() {
		<-ctx.Done()
		stop, finish := context.WithTimeout(context.Background(), 3*time.Second)
		defer finish()
		_ = server.Shutdown(stop)
	}()
	if e := server.ListenAndServe(); e != nil && e != http.ErrServerClosed {
		fmt.Fprintln(os.Stderr, "Dashboard listener unavailable")
		os.Exit(1)
	}
}

// Only initial session weights change; healthy sticky sessions remain on their hub.
func monitorScore(n Node, now time.Time) (float64, bool) {
	if !n.Online || n.At.IsZero() || now.Sub(n.At) > staleAfter || n.At.Sub(now) > 5*time.Second || !n.MonitoringReady || n.CPU == nil || math.IsNaN(*n.CPU) || *n.CPU < 0 || *n.CPU > 100 {
		return 0, false
	}
	for _, paused := range n.Admission {
		if paused != nil && *paused {
			return 0, false
		}
	}
	score := *n.CPU
	owners := 0
	for role, cost := range map[string]float64{"xiaozhi": 20, "dns": 10, "vpn": 5} {
		if n.VIP[role] != nil && *n.VIP[role] {
			score += cost
			owners++
		}
	}
	for _, job := range []string{"asr", "llm", "tts"} {
		if count := n.Activity[job]; count != nil && *count > 0 {
			score += 30
		}
	}
	if n.ServiceRoles["network"] != "" {
		score += 20
		owners++
	}
	if h := panelHomeAssistant(n.HomeAssistant, now); h != nil && h.State != "standby" {
		score += 20
		owners++
	}
	// Spread new monitoring sessions before stacking another role on busy owners.
	// Health/admission still decide eligibility; this changes only the preference.
	if owners > 1 {
		score += float64(owners-1) * 100
	}
	return score, true
}
func (d *Dashboard) selectMonitoring(nodes []Node, now time.Time) {
	best := ""
	lowest := math.MaxFloat64
	current := math.MaxFloat64
	for _, n := range nodes {
		score, ok := monitorScore(n, now)
		if !ok {
			continue
		}
		if n.ID == d.preferredMonitor {
			current = score
		}
		if score < lowest || score == lowest && n.ID < best {
			best = n.ID
			lowest = score
		}
	}
	if best == "" {
		d.preferredMonitor = ""
		d.monitorCandidate = ""
		return
	}
	if current == math.MaxFloat64 {
		d.preferredMonitor = best
		d.preferredSince = now
		d.monitorCandidate = ""
		return
	}
	if best == d.preferredMonitor || current-lowest < 15 {
		d.monitorCandidate = ""
		return
	}
	if d.monitorCandidate != best {
		d.monitorCandidate = best
		d.candidateSince = now
		return
	}
	if now.Sub(d.candidateSince) >= 3*time.Minute && now.Sub(d.preferredSince) >= 3*time.Minute {
		d.preferredMonitor = best
		d.preferredSince = now
		d.monitorCandidate = ""
	}
}
func (d *Dashboard) agentWeight(node string, now time.Time) string {
	d.mu.RLock()
	defer d.mu.RUnlock()
	if d.preferredMonitor == "" || now.Sub(d.snapshot.At) > staleAfter {
		return "100%\n"
	}
	if node == d.preferredMonitor {
		return "100%\n"
	}
	return "10%\n"
}
func (d *Dashboard) monitorAgent(ctx context.Context) {
	listener, err := net.Listen("tcp", net.JoinHostPort(d.member.Private, "8012"))
	if err != nil {
		fmt.Fprintln(os.Stderr, "Monitoring preference agent unavailable")
		return
	}
	defer listener.Close()
	go func() { <-ctx.Done(); listener.Close() }()
	for {
		conn, err := listener.Accept()
		if err != nil {
			return
		}
		func() {
			defer conn.Close()
			conn.SetDeadline(time.Now().Add(time.Second))
			host, _, err := net.SplitHostPort(conn.RemoteAddr().String())
			allowed := false
			for _, m := range d.config.Members {
				if host == m.Private {
					allowed = true
				}
			}
			if err != nil || !allowed {
				return
			}
			raw := make([]byte, 64)
			count, err := conn.Read(raw)
			if err != nil {
				return
			}
			node := strings.TrimSpace(string(raw[:count]))
			valid := false
			for _, m := range d.config.Members {
				if node == m.ID {
					valid = true
				}
			}
			if !valid {
				return
			}
			io.WriteString(conn, d.agentWeight(node, time.Now()))
		}()
	}
}
