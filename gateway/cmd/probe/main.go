// Command probe is the loopback-only Docker health check for both scratch services.
package main

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"time"
)

// A fixed target and no proxies or redirects keep probes inside their own container.
// The faucet check is liveness only; the collector observes balance and readiness.
func check(role string, transport http.RoundTripper) error {
	var want string
	switch role {
	case "gateway":
		want = "ready"
	case "faucet":
		want = `{"status":"running"}`
	default:
		return errors.New("unknown health target")
	}
	client := http.Client{
		Timeout: 4 * time.Second, Transport: transport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	resp, err := client.Get("http://127.0.0.1:8080/healthz")
	if err != nil {
		return errors.New("loopback health request failed")
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 129))
	if err != nil || resp.StatusCode != http.StatusOK || len(body) > 128 ||
		!bytes.Equal(bytes.TrimSpace(body), []byte(want)) {
		return errors.New("unexpected health response")
	}
	return nil
}

func main() {
	if len(os.Args) != 2 {
		os.Exit(2)
	}
	if err := check(os.Args[1], &http.Transport{Proxy: nil}); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
