package main

import (
	"bytes"
	"encoding/binary"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

var members = []string{"deskb1x", "deskb2x", "deskb3x"}

const healthyCSV = "# pxname,svname,status\nxiaozhi_settings,FRONTEND,OPEN\nxiaozhi_control_planes,deskb1x,UP\nxiaozhi_control_planes,deskb2x,DOWN\nxiaozhi_control_planes,deskb3x,DOWN\n"

func TestStatsExactExistingReadiness(t *testing.T) {
	if !statsReady([]byte(healthyCSV), members) {
		t.Fatal("one healthy backend must keep VIP")
	}
	cases := []string{
		strings.ReplaceAll(healthyCSV, "UP", "DOWN"),
		strings.ReplaceAll(healthyCSV, "OPEN", "STOP"),
		strings.ReplaceAll(healthyCSV, "deskb3x", "unexpected"),
		healthyCSV + "xiaozhi_control_planes,deskb1x,UP\n",
		healthyCSV + "xiaozhi_settings,FRONTEND,OPEN\n",
		"# pxname,svname,status\nmalformed\n",
		strings.Repeat("x", maxStats+1),
	}
	for _, value := range cases {
		if statsReady([]byte(value), members) {
			t.Fatal("invalid or unavailable stats accepted")
		}
	}
	if statsReady([]byte(healthyCSV), []string{"deskb1x", "deskb1x", "deskb3x"}) {
		t.Fatal("duplicate membership accepted")
	}
}
func TestIngressSocketAndUnavailable(t *testing.T) {
	directory := t.TempDir()
	path := filepath.Join(directory, "stats.sock")
	listener, err := net.Listen("unix", path)
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	done := make(chan error, 1)
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			done <- err
			return
		}
		defer conn.Close()
		conn.SetDeadline(time.Now().Add(time.Second))
		raw, err := io.ReadAll(conn)
		if err == nil && !bytes.Equal(raw, []byte("show stat\n")) {
			err = unavailable
		}
		if err == nil {
			_, err = io.WriteString(conn, healthyCSV)
		}
		done <- err
	}()
	if err = ingressReady(path, members); err != nil {
		t.Fatal(err)
	}
	if err = <-done; err != nil {
		t.Fatal(err)
	}
	if err = ingressReady(path+"missing", members); err == nil {
		t.Fatal("missing socket accepted")
	}
}
func response(request []byte) []byte {
	raw := append([]byte{}, request...)
	binary.BigEndian.PutUint16(raw[2:4], 0x8180)
	binary.BigEndian.PutUint16(raw[6:8], 1)
	return append(raw, 0xc0, 0x0c, 0, 1, 0, 1, 0, 0, 0, 1, 0, 4, 127, 0, 0, 1)
}
func TestDNSPacketContractAndFailures(t *testing.T) {
	request, err := dnsRequest()
	if err != nil {
		t.Fatal(err)
	}
	raw := response(request)
	answers, err := dnsAnswers(raw, request)
	if err != nil || len(answers) != 1 || !answers[0].Equal(net.IPv4(127, 0, 0, 1)) {
		t.Fatal("valid compressed response rejected")
	}
	for _, value := range [][]byte{raw[:10], raw[:len(raw)-1], append(raw, make([]byte, 4097)...)} {
		if _, err = dnsAnswers(value, request); err == nil {
			t.Fatal("truncated/oversize response accepted")
		}
	}
	for _, offset := range []int{0, 3, 5, 12} {
		copy := append([]byte{}, raw...)
		copy[offset] ^= 1
		if _, err = dnsAnswers(copy, request); err == nil {
			t.Fatal("mismatched id, error, question count or question accepted")
		}
	}
	invalidPointer := append([]byte{}, raw...)
	invalidPointer[len(request)+1] = 255
	if _, err = dnsAnswers(invalidPointer, request); err == nil {
		t.Fatal("invalid compression pointer accepted")
	}
}
func TestDNSRealUDPAndTCPFraming(t *testing.T) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	port := listener.Addr().(*net.TCPAddr).Port
	udp, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1), Port: port})
	if err != nil {
		t.Fatal(err)
	}
	defer udp.Close()
	done := make(chan error, 2)
	go func() {
		buf := make([]byte, 4096)
		udp.SetDeadline(time.Now().Add(time.Second))
		size, peer, err := udp.ReadFromUDP(buf)
		if err == nil {
			_, err = udp.WriteToUDP(response(buf[:size]), peer)
		}
		done <- err
	}()
	go func() {
		conn, err := listener.Accept()
		if err != nil {
			done <- err
			return
		}
		defer conn.Close()
		conn.SetDeadline(time.Now().Add(time.Second))
		length := make([]byte, 2)
		_, err = io.ReadFull(conn, length)
		if err != nil {
			done <- err
			return
		}
		raw := make([]byte, int(binary.BigEndian.Uint16(length)))
		_, err = io.ReadFull(conn, raw)
		if err == nil {
			result := response(raw)
			binary.BigEndian.PutUint16(length, uint16(len(result)))
			_, err = conn.Write(append(length, result...))
		}
		done <- err
	}()
	for _, tcp := range []bool{false, true} {
		if err = dnsExchange("127.0.0.1", port, tcp); err != nil {
			t.Fatal(err)
		}
	}
	for i := 0; i < 2; i++ {
		if err = <-done; err != nil {
			t.Fatal(err)
		}
	}
	if err = dnsExchange("hostname.invalid", port, false); err == nil {
		t.Fatal("hostname would add a resolver dependency")
	}
}
func TestCurrentVIPPreference(t *testing.T) {
	_, address, _ := net.ParseCIDR("192.168.1.186/24")
	address.IP = net.ParseIP("192.168.1.186")
	owner, err := ownsVIP([]byte(`{"vip":"192.168.1.186"}`), []net.Addr{address})
	if err != nil || !owner {
		t.Fatal("current owner missing")
	}
	owner, err = ownsVIP([]byte(`{"vip":"192.168.1.250"}`), []net.Addr{address})
	if err != nil || owner {
		t.Fatal("non-owner penalized")
	}
	for _, raw := range []string{`{}`, `{"vip":"::1"}`, `{"vip":"invalid"}`, "{"} {
		if _, err = ownsVIP([]byte(raw), nil); err == nil {
			t.Fatal("invalid VIP metadata accepted")
		}
	}
}

func BenchmarkIngressStats(b *testing.B) {
	payload := []byte(healthyCSV + strings.Repeat("other_backend,other_node,DOWN\n", 120))
	b.ReportAllocs()
	for i := 0; i < b.N; i++ {
		if !statsReady(payload, members) {
			b.Fatal("healthy stats rejected")
		}
	}
}

func TestPublishUplinkReplacesReadableBootLocalSample(t *testing.T) {
	directory := filepath.Join(t.TempDir(), "uplink")
	for i, sample := range []struct {
		up   bool
		want string
	}{{true, "up"}, {false, "down"}, {true, "up"}} {
		uptime := strconv.Itoa(100+2*i) + ".00"
		if _, err := publishUplink(directory, sample.up, uptime); err != nil {
			t.Fatal(err)
		}
		path := filepath.Join(directory, "local")
		data, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		fields := strings.Fields(string(data))
		if len(fields) != 2 || fields[0] != sample.want {
			t.Fatalf("sample = %q", data)
		}
		if fields[1] != uptime {
			t.Fatalf("sample timestamp = %q, want %q", fields[1], uptime)
		}
		info, err := os.Stat(path)
		if err != nil || info.Mode().Perm() != 0644 {
			t.Fatalf("sample permissions: %v %v", info, err)
		}
	}
	if gatewayUp("127.0.0.1;example") {
		t.Fatal("invalid gateway accepted")
	}
}

func TestVIPFaultRequiresThreeFailuresAndPositivePeerAndRecoversAfterThreeSuccesses(t *testing.T) {
	directory := t.TempDir()
	path := filepath.Join(directory, "vip-fault")
	for index, step := range []struct {
		localUp, peerUp, queryPeers bool
		wantFailures, wantFault     int
	}{
		{true, true, false, 0, 0},
		{false, true, false, 1, 0}, // Isolated loss with a healthy peer.
		{true, true, false, 0, 0},
		{false, true, false, 1, 0},
		{false, true, false, 2, 0},
		{false, false, true, 3, 0}, // Whole-router outage preserves the election.
		{false, true, true, 3, 3},
		{true, true, false, 0, 2},
		{false, true, true, 1, 3}, // A miss resets an existing fault's recovery.
		{true, true, false, 0, 2},
		{true, false, false, 0, 1},
		{true, false, false, 0, 0},
		{false, true, false, 1, 0},
		{false, true, false, 2, 0},
		{false, true, true, 3, 3},
		{false, false, true, 3, 0}, // The positive peer sample expired.
	} {
		uptime := strconv.Itoa(100+2*index) + ".00"
		failures, err := publishUplink(directory, step.localUp, uptime)
		if err != nil || failures != step.wantFailures {
			t.Fatalf("step %d: failures = %d, want %d (%v)", index, failures, step.wantFailures, err)
		}
		streak, err := os.ReadFile(filepath.Join(directory, "failures"))
		if want := strconv.Itoa(step.wantFailures) + " " + uptime + "\n"; err != nil || string(streak) != want {
			t.Fatalf("step %d: recorded failures = %q, want %q (%v)", index, streak, want, err)
		}
		queried := false
		if err := publishVIPFault(path, step.localUp, failures, func() bool {
			queried = true
			return step.peerUp
		}); err != nil {
			t.Fatal(err)
		}
		raw, err := os.ReadFile(path)
		if want := strconv.Itoa(step.wantFault) + "\n"; err != nil || string(raw) != want || queried != step.queryPeers {
			t.Fatalf("step %d: fault = %q, want %q; queried peers = %t, want %t (%v)", index, raw, want, queried, step.queryPeers, err)
		}
	}
}

func TestUplinkFailureStreakResetsOnInvalidOrStaleSample(t *testing.T) {
	directory := t.TempDir()
	for _, previous := range []string{"3 14.99\n", "3 20.01\n", "3 invalid\n", "9 18.00\n", "3 NaN\n"} {
		if err := writeUplinkFile(directory, "failures", previous); err != nil {
			t.Fatal(err)
		}
		failures, err := publishUplink(directory, false, "20.00")
		if err != nil || failures != 1 {
			t.Fatalf("previous sample %q: failures = %d, want 1 (%v)", previous, failures, err)
		}
	}
}

func TestUplinkPeersAcceptDistinctIPv4AddressesFromInventory(t *testing.T) {
	if !validUplinkPeers([]string{"172.23.0.5", "172.23.0.8"}) {
		t.Fatal("inventory peer addresses rejected")
	}
	for _, peers := range [][]string{
		nil,
		{"172.23.0.5"},
		{"172.23.0.5", "172.23.0.5"},
		{"172.23.0.5", "172.23.0.8", "172.23.0.9"},
		{"172.23.0.5", "peer.invalid"},
		{"172.23.0.5", "172.23.0.8:5443"},
		{"172.23.0.5", "127.0.0.1"},
		{"172.23.0.5", "::ffff:172.23.0.8"},
	} {
		if validUplinkPeers(peers) {
			t.Fatalf("invalid peers accepted: %v", peers)
		}
	}
}

func TestPublishUplinkDirectoryIgnoresRestrictiveUmask(t *testing.T) {
	directory := filepath.Join(t.TempDir(), "uplink")
	old := syscall.Umask(0177)
	defer syscall.Umask(old)
	if _, err := publishUplink(directory, true, "100.00"); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(directory)
	if err != nil {
		t.Fatal(err)
	}
	if info.Mode().Perm() != 0755 {
		t.Fatalf("directory mode %v, want 0755", info.Mode().Perm())
	}
}
