package main

import (
	"io"
	"net/http"
	"strings"
	"testing"
)

type handler func(*http.Request) (*http.Response, error)

func (h handler) RoundTrip(r *http.Request) (*http.Response, error) { return h(r) }

func TestLoopbackOnly(t *testing.T) {
	for _, test := range []struct {
		target string
		status int
		body   string
		ok     bool
	}{
		{"gateway", 200, "ready\n", true},
		{"faucet", 200, "{\"status\":\"running\"}\n", true},
		{"gateway", 503, "ready", false},
		{"gateway", 302, "ready", false},
		{"faucet", 200, "ready", false},
		{"gateway", 200, "ready" + strings.Repeat(" ", 130), false},
		{"http://example.org", 200, "ready", false},
	} {
		n := 0
		err := check(test.target, handler(func(r *http.Request) (*http.Response, error) {
			n++
			if n > 1 || r.Method != "GET" || r.URL.String() != "http://127.0.0.1:8080/healthz" || test.target != "gateway" && test.target != "faucet" {
				t.Fatal("unexpected target")
			}
			return &http.Response{StatusCode: test.status, Body: io.NopCloser(strings.NewReader(test.body)), Header: http.Header{"Location": []string{"https://example.org"}}}, nil
		}))
		if (err == nil) != test.ok {
			t.Errorf("%+v: %v", test, err)
		}
	}
}
