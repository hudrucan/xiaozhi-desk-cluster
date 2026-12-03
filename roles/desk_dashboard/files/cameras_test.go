package main

import (
	"bufio"
	"bytes"
	"crypto/sha1"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func cameraFixture(t *testing.T, relay *httptest.Server) *Dashboard {
	t.Helper()
	d := &Dashboard{}
	d.cameras.configPath = filepath.Join(t.TempDir(), "camera.json")
	d.cameras.relay = strings.TrimPrefix(relay.URL, "http://")
	if err := os.WriteFile(d.cameras.configPath, []byte(`{"relay":{"user":"fixture","password":"private"}}`), 0600); err != nil {
		t.Fatal(err)
	}
	return d
}

func TestCameraSource(t *testing.T) {
	for _, src := range []string{"bed_hd", "bed_sd", "cam161_hd", "cam161_sd", "cam163_hd", "cam163_sd"} {
		if got := cameraSource("src=" + src); got != src {
			t.Errorf("stream %q rejected", src)
		}
	}
	for _, q := range []string{"", "src=", "src=bed", "src=BED_HD", "src=cam160_hd", "src=bed_hd&src=bed_sd",
		"src=bed_hd&dst=cam163_hd", "src=bed_hd%00", "src=bed%ZZ", "url=http://localhost/bed_hd"} {
		if got := cameraSource(q); got != "" {
			t.Errorf("accepted query %q as %q", q, got)
		}
	}
}

func TestCameraRequestBoundaries(t *testing.T) {
	const path = "/cameras/api/ws?src=bed_hd"
	tests := []struct {
		name, method, target, host, origin, forwarded, site string
		code                                                int
	}{
		{"method", "POST", path, "192.168.1.186", "", "", "", 405},
		{"snapshot head", "HEAD", "/cameras/api/frame.jpeg?src=bed_hd", "192.168.1.186", "", "", "", 405},
		{"invalid stream", "GET", "/cameras/api/frame.jpeg?src=other", "192.168.1.186", "", "", "", 400},
		{"missing origin", "GET", path, "192.168.1.186", "", "", "", 403},
		{"foreign origin", "GET", path, "192.168.1.186", "http://test.invalid", "", "", 403},
		{"cross-site", "GET", path, "192.168.1.186", "http://192.168.1.186", "", "cross-site", 403},
		{"spoofed proto", "GET", path, "192.168.1.186", "http://192.168.1.186", "https", "", 403},
		{"missing trusted proto", "GET", path, "cluster.huynm.dev", "https://cluster.huynm.dev", "", "", 403},
		{"LAN origin accepted", "GET", path, "192.168.1.186", "http://192.168.1.186", "", "same-origin", 503},
		{"HTTPS origin accepted", "GET", path, "cluster.huynm.dev", "https://cluster.huynm.dev", "https", "same-origin", 503},
		{"unknown endpoint", "GET", "/cameras/api/streams", "192.168.1.186", "", "", "", 404},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			r := httptest.NewRequest(test.method, test.target, nil)
			r.Host = test.host
			r.RemoteAddr = "127.0.0.1:1234"
			r.Header.Set("Upgrade", "websocket")
			for key, value := range map[string]string{"Origin": test.origin, "X-Forwarded-Proto": test.forwarded, "Sec-Fetch-Site": test.site} {
				if value != "" {
					r.Header.Set(key, value)
				}
			}
			w := httptest.NewRecorder()
			(&Dashboard{}).handle(w, r)
			if w.Code != test.code || w.Header().Get("Cache-Control") != "no-store" {
				t.Fatalf("got %d and headers %v, want %d and no-store", w.Code, w.Header(), test.code)
			}
			if test.code == 405 && w.Header().Get("Allow") != "GET" {
				t.Fatal("missing GET Allow header")
			}
		})
	}
}

func ptzRequest(d *Dashboard, method, contentType, origin, site, body string) *httptest.ResponseRecorder {
	r := httptest.NewRequest(method, cameraPTZPath, strings.NewReader(body))
	r.Host = "192.168.1.186"
	r.RemoteAddr = "127.0.0.1:1234"
	r.Header.Set("Content-Type", contentType)
	r.Header.Set("Origin", origin)
	r.Header.Set("Sec-Fetch-Site", site)
	w := httptest.NewRecorder()
	d.handle(w, r)
	return w
}

func TestCameraPTZRequestBoundaries(t *testing.T) {
	const origin = "http://192.168.1.186"
	const valid = `{"camera":"bed","direction":"up"}`
	var d Dashboard
	d.cameras.bridgePath = filepath.Join(t.TempDir(), "absent.sock")
	for _, test := range []struct {
		name, method, contentType, origin, site, body string
		status                                        int
	}{
		{"method", "GET", "application/json", origin, "same-origin", valid, 405},
		{"missing origin", "POST", "application/json", "", "same-origin", valid, 403},
		{"foreign origin", "POST", "application/json", "http://foreign.invalid", "same-origin", valid, 403},
		{"cross-site", "POST", "application/json", origin, "cross-site", valid, 403},
		{"content type", "POST", "text/plain", origin, "same-origin", valid, 415},
		{"wrong camera", "POST", "application/json", origin, "same-origin", `{"camera":"makeup","direction":"up"}`, 400},
		{"wrong direction", "POST", "application/json", origin, "same-origin", `{"camera":"bed","direction":"UP"}`, 400},
		{"extra field", "POST", "application/json", origin, "same-origin", `{"camera":"bed","direction":"up","x":15}`, 400},
		{"duplicate field", "POST", "application/json", origin, "same-origin", `{"camera":"bed","camera":"guess","direction":"up"}`, 400},
		{"trailing JSON", "POST", "application/json", origin, "same-origin", valid + `{}`, 400},
		{"256 bytes", "POST", "application/json", origin, "same-origin", valid + strings.Repeat(" ", 256-len(valid)), 503},
		{"257 bytes", "POST", "application/json", origin, "same-origin", valid + strings.Repeat(" ", 257-len(valid)), 400},
	} {
		t.Run(test.name, func(t *testing.T) {
			w := ptzRequest(&d, test.method, test.contentType, test.origin, test.site, test.body)
			if w.Code != test.status || w.Header().Get("Cache-Control") != "no-store" {
				t.Fatalf("got %d %s with %v, want %d and no-store", w.Code, w.Body, w.Header(), test.status)
			}
			if w.Code == 405 && w.Header().Get("Allow") != "POST" {
				t.Fatal("missing POST Allow header")
			}
			if w.Code == 503 && w.Body.String() != "{\"state\":\"rejected\",\"reason\":\"no_owner\"}\n" {
				t.Fatalf("unexpected no-owner response: %s", w.Body)
			}
		})
	}
}

func TestCameraPTZSingleSubmitAndPinnedPolling(t *testing.T) {
	const generation = "0123456789abcdef0123456789abcdef"
	const body = `{"camera":"living","direction":"left"}`
	var d Dashboard
	d.cameras.bridgePath = filepath.Join(t.TempDir(), "bridge.sock")
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: d.cameras.bridgePath, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	_ = listener.SetDeadline(time.Now().Add(4 * time.Second))

	type bridgeCall struct {
		conn    net.Conn
		request cameraBridgeRequest
	}
	read := func() bridgeCall {
		t.Helper()
		conn, err := listener.AcceptUnix()
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = conn.Close() })
		_ = conn.SetDeadline(time.Now().Add(time.Second))
		line, err := bufio.NewReader(conn).ReadBytes('\n')
		if err != nil {
			t.Fatal(err)
		}
		var request cameraBridgeRequest
		if err := json.Unmarshal(line, &request); err != nil {
			t.Fatal(err)
		}
		return bridgeCall{conn, request}
	}
	reply := func(call bridgeCall, value any) {
		t.Helper()
		if err := json.NewEncoder(call.conn).Encode(map[string]any{"ok": true, "value": value}); err != nil {
			t.Fatal(err)
		}
		_ = call.conn.Close()
	}
	move := func() *httptest.ResponseRecorder {
		return ptzRequest(&d, "POST", "application/json", "http://192.168.1.186", "same-origin", body)
	}
	finished := make(chan *httptest.ResponseRecorder, 1)
	go func() { finished <- move() }()
	owner := read()
	if owner.request != (cameraBridgeRequest{Action: "command_owner", Workload: "tapo_c222_161"}) {
		t.Fatalf("unexpected discovery: %+v", owner.request)
	}
	reply(owner, map[string]string{"node": "deskb2x", "generation": generation})
	submit := read()
	ticket := submit.request.Request
	if submit.request.Action != "command" || submit.request.Workload != "tapo_c222_161" || submit.request.Node != "deskb2x" ||
		ticket == nil || ticket.Operation != "submit" || ticket.Version != 1 || ticket.Workload != "tapo_c222_161" ||
		ticket.Generation != generation || len(ticket.RequestID) != 32 || ticket.Command != "ptz_move" ||
		ticket.Arguments == nil || *ticket.Arguments != (cameraMove{X: -15}) {
		t.Fatalf("unexpected submit: %+v, ticket %+v", submit.request, ticket)
	}
	remaining := ticket.Deadline - float64(time.Now().UnixNano())/1e9
	if remaining <= 0 || remaining > 18 {
		t.Fatalf("unexpected deadline: %f seconds remaining", remaining)
	}
	if w := move(); w.Code != 409 || !strings.Contains(w.Body.String(), `"reason":"busy"`) {
		t.Fatalf("concurrent move got %d %s", w.Code, w.Body)
	}
	_ = submit.conn.Close() // Simulate loss of the submit reply after delivery.
	for _, result := range []cameraPTZResult{{"rejected", "unknown_request"}, {"acknowledged", "accepted"}} {
		poll := read()
		if poll.request.Action != "command" || poll.request.Workload != submit.request.Workload || poll.request.Node != submit.request.Node ||
			poll.request.Request == nil || *poll.request.Request != (cameraCommandRequest{cameraCommandBinding: ticket.cameraCommandBinding, Operation: "result"}) {
			t.Fatalf("unexpected poll: %+v, ticket %+v", poll.request, poll.request.Request)
		}
		reply(poll, struct {
			cameraCommandBinding
			cameraPTZResult
			Observed any `json:"observed"`
		}{ticket.cameraCommandBinding, result, nil})
	}
	select {
	case w := <-finished:
		if w.Code != 200 || w.Body.String() != "{\"state\":\"acknowledged\",\"reason\":\"accepted\"}\n" {
			t.Fatalf("move got %d %s", w.Code, w.Body)
		}
	case <-time.After(time.Second):
		t.Fatal("move did not return on its terminal result")
	}
}

func TestCameraSnapshotProxy(t *testing.T) {
	frame := []byte{0xff, 0xd8, 0xff, 0xd9}
	relay := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		user, password, _ := r.BasicAuth()
		if r.URL.Path != "/api/frame.jpeg" || r.Method != "GET" || user != "fixture" || password != "private" ||
			r.Header.Get("Cookie") != "" || r.Header.Get("Origin") != "" {
			t.Error("unexpected upstream snapshot request")
			w.WriteHeader(500)
			return
		}
		switch r.URL.RawQuery {
		case "src=cam161_sd":
			w.Header().Set("Content-Type", "image/jpeg")
			w.Header().Set("Set-Cookie", "private=value")
			_, _ = w.Write(frame)
		case "src=bed_sd":
			_, _ = w.Write([]byte("private relay error"))
		case "src=cam163_hd":
			<-r.Context().Done()
		default:
			t.Error("unexpected upstream snapshot query")
			w.WriteHeader(500)
		}
	}))
	defer relay.Close()
	d := cameraFixture(t, relay)
	for _, test := range []struct {
		stream string
		code   int
	}{{"cam161_sd", 200}, {"bed_sd", 502}, {"cam163_hd", 502}} {
		r := httptest.NewRequest("GET", "/cameras/api/frame.jpeg?src="+test.stream, nil)
		r.RemoteAddr = "127.0.0.1:1234"
		r.Header.Set("Cookie", "client=value")
		r.SetBasicAuth("client", "client")
		w := httptest.NewRecorder()
		start := time.Now()
		d.handle(w, r)
		if w.Code != test.code || w.Header().Get("Cache-Control") != "no-store" || w.Header().Get("Set-Cookie") != "" {
			t.Fatalf("unexpected snapshot response: %d %v", w.Code, w.Header())
		}
		if test.code == 200 && (w.Header().Get("Content-Type") != "image/jpeg" || !bytes.Equal(w.Body.Bytes(), frame)) {
			t.Fatal("snapshot content changed")
		}
		if test.code == 502 && strings.Contains(w.Body.String(), "private") {
			t.Fatal("relay error disclosed private data")
		}
		if test.stream == "cam163_hd" && time.Since(start) > 3500*time.Millisecond {
			t.Fatal("snapshot timeout exceeded the budget")
		}
	}
}

func TestCameraWebSocketProxy(t *testing.T) {
	upstreamClosed := make(chan struct{})
	relay := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		user, password, _ := r.BasicAuth()
		if r.URL.RequestURI() != "/api/ws?src=bed_hd" || r.Method != "GET" || user != "fixture" || password != "private" ||
			r.Header.Get("Cookie") != "" || r.Header.Get("Origin") != "" || r.Header.Get("X-Desk-Camera-Client") != "" {
			t.Error("unexpected upstream WebSocket request")
			w.WriteHeader(500)
			return
		}
		conn, rw, err := http.NewResponseController(w).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		defer conn.Close()
		defer close(upstreamClosed)
		_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
		digest := sha1.Sum([]byte(r.Header.Get("Sec-WebSocket-Key") + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"))
		fmt.Fprintf(rw, "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: %s\r\nSet-Cookie: private=value\r\n\r\n", base64.StdEncoding.EncodeToString(digest[:]))
		_ = rw.Flush()
		frame := []byte{0x81, 0x83, 1, 2, 3, 4, 'p' ^ 1, 'i' ^ 2, 'n' ^ 3}
		data := make([]byte, len(frame))
		if _, err := io.ReadFull(rw, data); err != nil || !bytes.Equal(data, frame) {
			t.Errorf("upstream did not receive the client frame: %v", err)
			return
		}
		_, _ = conn.Write([]byte{0x81, 0x04, 'p', 'o', 'n', 'g'})
		if _, err := rw.ReadByte(); err != io.EOF {
			t.Errorf("upstream did not close when the client left: %v", err)
		}
	}))
	defer relay.Close()
	d := cameraFixture(t, relay)
	dashboard := httptest.NewServer(http.HandlerFunc(d.handle))
	defer dashboard.Close()
	conn, err := net.DialTimeout("tcp", strings.TrimPrefix(dashboard.URL, "http://"), time.Second)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(4 * time.Second))
	fmt.Fprint(conn, "GET /cameras/api/ws?src=bed_hd HTTP/1.1\r\nHost: cluster.huynm.dev\r\nOrigin: https://cluster.huynm.dev\r\nX-Forwarded-Proto: https\r\nX-Desk-Camera-Client: 192.168.1.77\r\nCookie: browser=private\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
	reader := bufio.NewReader(conn)
	response, err := http.ReadResponse(reader, nil)
	if err != nil {
		t.Fatal(err)
	}
	if response.StatusCode != 101 || response.Header.Get("Sec-WebSocket-Accept") != "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" ||
		response.Header.Get("Set-Cookie") != "" {
		t.Fatalf("unexpected WebSocket response: %d %v", response.StatusCode, response.Header)
	}
	_, _ = conn.Write([]byte{0x81, 0x83, 1, 2, 3, 4, 'p' ^ 1, 'i' ^ 2, 'n' ^ 3})
	got := make([]byte, 6)
	if _, err := io.ReadFull(reader, got); err != nil || !bytes.Equal(got, []byte{0x81, 0x04, 'p', 'o', 'n', 'g'}) {
		t.Fatalf("client did not receive upstream frame: %v", err)
	}
	_ = conn.Close()
	select {
	case <-upstreamClosed:
	case <-time.After(time.Second):
		t.Fatal("upstream connection was not released")
	}
}

func TestCameraConnectionLimits(t *testing.T) {
	c := &cameraService{}
	ip := netip.MustParseAddr("192.168.1.77")
	for range 6 {
		if !c.reserve(ip) {
			t.Fatal("client reached limit before six concurrent streams")
		}
	}
	if c.reserve(ip) {
		t.Fatal("seventh concurrent stream was accepted")
	}
	for _, extra := range []string{"192.168.1.78", "192.168.1.79", "192.168.1.80"} {
		for range 6 {
			if !c.reserve(netip.MustParseAddr(extra)) {
				t.Fatal("global limit reached before 24 streams")
			}
		}
	}
	if c.reserve(netip.MustParseAddr("192.168.1.81")) {
		t.Fatal("25th collector stream was accepted")
	}
	c.release(ip)
	if !c.reserve(ip) {
		t.Fatal("closed stream continued to consume its reservation")
	}
}
