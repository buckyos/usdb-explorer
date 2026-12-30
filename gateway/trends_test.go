package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type trendChain struct {
	head, fork, missing, replays, mismatch atomic.Uint64
}

func (chain *trendChain) id(n uint64) string {
	if n == 0 {
		return "0x" + strings.Repeat("a", 64)
	}
	if fork := chain.fork.Load(); fork != 0 && n >= fork {
		return blockID(n + 10000)
	}
	return blockID(n)
}

// Exercise the existing economics verification boundary over a mutable chain.
func trendFixture(t *testing.T) (*gateway, *trendChain) {
	t.Helper()
	chain := new(trendChain)
	chain.head.Store(6)
	g := economicsChainFixture(t, func(ref string) bool {
		n, err := strconv.ParseUint(strings.TrimPrefix(ref, "0x"), 16, 64)
		return err == nil && chain.id(n%10000) == ref
	}, func(method string, params []json.RawMessage, env map[string]any) {
		if method == "eth_chainId" {
			return
		}
		raw := env["result"].(map[string]any)
		var ref string
		json.Unmarshal(params[0], &ref)
		n := chain.head.Load()
		if method == "eth_getBlockByNumber" {
			if ref != "latest" {
				n, _ = hexNumber(params[0])
			}
			if n > chain.head.Load() {
				env["result"] = nil
				return
			}
			raw["number"], raw["hash"], raw["timestamp"] = quantity(n), chain.id(n), quantity(1000+n*5)
			if n > 0 {
				raw["parentHash"] = chain.id(n - 1)
			}
			return
		}
		chain.replays.Add(1)
		n, _ = strconv.ParseUint(strings.TrimPrefix(ref, "0x"), 16, 64)
		n %= 10000
		if n == chain.missing.Load() {
			delete(env, "result")
			env["error"] = map[string]any{"code": -32062}
			return
		}
		raw["block_hash"], raw["block_number"], raw["parent_hash"] = ref, strconv.FormatUint(n, 10), chain.id(n-1)
		counter := uint64(9007199254740993) + n
		if chain.mismatch.Load() == n {
			counter += 1
		}
		amounts := raw["amounts"].(map[string]any)
		amounts["issued_before_atoms"] = strconv.FormatUint(counter-1, 10)
		amounts["issued_after_atoms"] = strconv.FormatUint(counter, 10)
	})
	g.trends = new(trendSampler)
	return g, chain
}

func sampleTest(t *testing.T, g *gateway) *trendSnapshot {
	t.Helper()
	page, err := g.trends.sample(context.Background(), g)
	if err != nil {
		t.Fatal(err)
	}
	g.trends.current.Store(page)
	return page
}

func TestTrendRollingWindowAndFork(t *testing.T) {
	g, chain := trendFixture(t)
	if w := getPublic(g, "trends"); w.Code != 503 {
		t.Fatal(w.Code)
	}
	first := sampleTest(t, g)
	if first.Status != "collecting" || len(first.Points) != trendBatch || chain.replays.Load() != trendBatch {
		t.Fatal(first)
	}
	page := sampleTest(t, g)
	if page.Status != "ready" || len(page.Points) != 6 || page.Points[5].Parent != g.genesis ||
		page.Points[0].Gas != "21000" || page.Points[0].Failed != 1 || page.Points[0].Amounts.Fees != "63000" {
		t.Fatal(page)
	}
	w := getPublic(g, "trends")
	if w.Code != 200 || !strings.Contains(w.Body.String(), `"issued_after_atoms":"9007199254740999"`) ||
		strings.Contains(w.Body.String(), "selector") || w.Header().Get("Cache-Control") != "no-store" {
		t.Fatal(w.Code, w.Body)
	}
	sampleTest(t, g)
	if chain.replays.Load() != 6 {
		t.Fatal("reading or refreshing an unchanged window replayed blocks")
	}
	chain.fork.Store(5)
	if w = getPublic(g, "trends"); w.Code != 409 || !strings.Contains(w.Body.String(), "STATE_CHANGED") || strings.Contains(w.Body.String(), "items") {
		t.Fatal(w.Code, w.Body)
	}
	replaced := sampleTest(t, g)
	if replaced.Points[0].Hash != chain.id(6) || replaced.Points[1].Hash != chain.id(5) ||
		replaced.Points[2].Hash != page.Points[2].Hash || chain.replays.Load() != 8 {
		t.Fatal("fork did not reuse exactly the shared prefix")
	}
	chain.head.Store(3)
	if getPublic(g, "trends").Code != 409 {
		t.Fatal("retreating tip kept the previous window")
	}
	if got := sampleTest(t, g); len(got.Points) != 3 || got.Points[0].Height != 3 {
		t.Fatal(got)
	}
}

func TestTrendGapsLimitsAndContinuity(t *testing.T) {
	g, chain := trendFixture(t)
	chain.missing.Store(4)
	page := sampleTest(t, g)
	if page.Status != "partial" || len(page.Points) != 2 || page.Issue != "ECONOMICS_HISTORY_UNAVAILABLE" {
		t.Fatal(page)
	}
	sampleTest(t, g)
	if chain.replays.Load() != 3 {
		t.Fatal("missing history was retried before the backoff elapsed")
	}
	chain.missing.Store(0)
	g.trends.retryAfter = time.Time{}
	if len(sampleTest(t, g).Points) != 6 {
		t.Fatal("could not resume after gap")
	}
	chain.head.Store(7)
	chain.mismatch.Store(7)
	if _, err := g.trends.sample(context.Background(), g); err == nil {
		t.Fatal("accepted discontinuous issuance counters")
	}
	chain.mismatch.Store(0)
	chain.head.Store(125)
	for range trendLimit / trendBatch {
		page = sampleTest(t, g)
	}
	if len(page.Points) != trendLimit || len(g.trends.cache) != trendLimit || page.Points[trendLimit-1].Height != 6 {
		t.Fatal("unbounded sampling or incorrect window")
	}
	chain.head.Store(0)
	if _, err := g.trends.sample(context.Background(), g); err == nil || err.Error() != "TRENDS_EMPTY" {
		t.Fatal(err)
	}
}

func TestTrendBackgroundLifecycle(t *testing.T) {
	g, chain := trendFixture(t)
	chain.missing.Store(chain.head.Load())
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan struct{})
	go func() {
		defer close(done)
		g.trends.run(ctx, g)
	}()
	deadline := time.Now().Add(3 * time.Second)
	for g.trends.current.Load() == nil && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	w := getPublic(g, "trends")
	if w.Code != 503 || !strings.Contains(w.Body.String(), "ECONOMICS_HISTORY_UNAVAILABLE") || chain.replays.Load() != 1 {
		t.Fatal(w.Code, w.Body)
	}
	cancel()
	select {
	case <-done:
	case <-time.After(time.Second):
		t.Fatal("sampler did not exit on shutdown")
	}
}

func TestTrendRequestPolicy(t *testing.T) {
	g, chain := trendFixture(t)
	g.trends.current.Store(&trendSnapshot{Updated: time.Now().Add(-time.Minute)})
	if w := getPublic(g, "trends"); w.Code != 503 {
		t.Fatal(w.Code)
	}
	g.trends = nil
	for _, path := range []string{"trends?height=1", "trends?limit=100", "trends?cursor=1", "trends/12"} {
		if w := getPublic(g, path); w.Code < 400 || w.Code >= 500 {
			t.Fatal(path, w.Code)
		}
	}
	if w := getPublic(g, "trends"); w.Code != 503 || !strings.Contains(w.Body.String(), "TRENDS_DISABLED") {
		t.Fatal(w.Code, w.Body)
	}
	w := httptest.NewRecorder()
	g.ServeHTTP(w, httptest.NewRequest(http.MethodPost, "/api/usdb/v1/trends", nil))
	if w.Code != 405 || chain.replays.Load() != 0 {
		t.Fatal(w.Code, "request triggered replay")
	}
}
