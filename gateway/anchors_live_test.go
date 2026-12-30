package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"
)

// Opt in with a public Explorer origin and a local SSH forward to its own
// Indexer. Never discover the expected chain from the server under test.
func liveAnchors(t *testing.T) *gateway {
	t.Helper()
	origin := os.Getenv("EXPLORER_LIVE_ORIGIN")
	port := os.Getenv("EXPLORER_LIVE_INDEXER_PORT")
	if port == "" {
		t.Skip("requires an explicit local Indexer forward")
	}
	u, err := url.Parse(origin)
	p, e := strconv.ParseUint(port, 10, 16)
	if err != nil || e != nil || p == 0 || u.Hostname() == "" || u.User != nil ||
		origin != u.Scheme+"://"+u.Host || (u.Scheme != "http" && u.Scheme != "https") {
		t.Fatal("expected a public Explorer origin and a local Indexer port")
	}
	var catalog networkCatalog
	data, err := os.ReadFile("../explorer/networks/usdb-testnet-v1.json")
	if err != nil || json.Unmarshal(data, &catalog) != nil {
		t.Fatal("cannot read pinned catalog")
	}
	g, err := newGateway(origin+"/rpc", quantity(catalog.ChainID), catalog.Genesis)
	if err != nil {
		t.Fatal(err)
	}
	g.catalog = catalog
	g.explorerURL = origin
	g.indexer, err = newGateway(fmt.Sprintf("http://127.0.0.1:%d", p), g.chainID, g.genesis)
	if err != nil {
		t.Fatal(err)
	}
	if !catalog.valid(g) || !g.identity(t.Context(), true) {
		t.Fatal("live RPC identity mismatch")
	}
	if _, err := g.indexerReady(t.Context()); err != nil {
		t.Fatal(err)
	}
	// Stay below the shared visitor quota, including while scanning a batch.
	tick := time.NewTicker(220 * time.Millisecond)
	t.Cleanup(tick.Stop)
	g.client.Transport = limitedReads{tick.C, g.client.Transport}
	db := filepath.Join(t.TempDir(), "test.sqlite")
	g.anchors, err = openAnchors(db, catalog, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { g.anchors.db.Close() })
	return g
}

type limitedReads struct {
	tick      <-chan time.Time
	transport http.RoundTripper
}

func (l limitedReads) RoundTrip(r *http.Request) (*http.Response, error) {
	select {
	case <-r.Context().Done():
		return nil, r.Context().Err()
	case <-l.tick:
		return l.transport.RoundTrip(r)
	}
}

func TestLiveAnchors(t *testing.T) {
	g := liveAnchors(t)
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Second)
	defer cancel()
	first, err := g.canonical(ctx, "0x1")
	if err != nil {
		t.Fatal(err)
	}
	started := time.Now()
	var s anchorSummary
	for range 12 {
		s, err = g.anchors.sync(ctx, g)
		if err != nil {
			t.Fatal(err)
		}
		g.anchors.publish(s)
		if s.Latest == nil {
			t.Fatal("no mined blocks")
		}
		if s.Latest.BTC != first.BTC || s.Coverage.Through == s.Coverage.Head {
			break
		}
	}
	t.Logf("sample through=%d head=%d elapsed=%v", s.Coverage.Through, s.Coverage.Head, time.Since(started).Round(time.Millisecond))
	if s.Latest.BTC == first.BTC && s.Coverage.Through < s.Coverage.Head {
		t.Fatal("first group exceeds sample budget")
	}
	var page anchorResult
	var total uint64
	route := fmt.Sprintf("bitcoin/blocks/%d", first.BTC)
	var hash string
	// Optional handoff for browser tests. Only store the public projection.
	// Do not store any RPC envelopes or upstream profile records.
	var reverse []json.RawMessage
	for {
		w := getPublic(g, route)
		page = anchorResult{}
		if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &page) != nil || page.Height != first.BTC ||
			page.First == nil || *page.First != 1 || page.Last == nil || *page.Last != page.Count ||
			page.Coverage.Hash != s.Coverage.Hash || len(page.Items) == 0 || (hash != "" && hash != page.Hash) {
			t.Fatalf("invalid live reverse page status=%d", w.Code)
		}
		hash = page.Hash
		reverse = append(reverse, w.Body.Bytes())
		for _, row := range page.Items {
			if row.Number != page.Count-total || row.Snapshot != first.Snapshot || row.State != first.State {
				t.Fatal("inconsistent live row")
			}
			total++
		}
		if page.Next == "" {
			break
		}
		if total >= page.Count {
			t.Fatal("cursor beyond range")
		}
		route = "bitcoin/blocks/" + hash + "?cursor=" + page.Next
	}
	if total != page.Count || page.Items[len(page.Items)-1] != first {
		t.Fatal("missing first reference")
	}
	path := fmt.Sprintf("passes/%s/history?height=%d&state=%s", first.Pass, first.BTC, first.State)
	w := getPublic(g, path)
	var history struct {
		BTC      string            `json:"bitcoin_hash"`
		Snapshot string            `json:"snapshot_id"`
		Items    []json.RawMessage `json:"items"`
	}
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &history) != nil || history.BTC != hash ||
		history.Snapshot != first.Snapshot || len(history.Items) == 0 {
		t.Fatalf("invalid live history status=%d", w.Code)
	}
	t.Logf("first BTC height=%d references=%d events on page=%d", first.BTC, total, len(history.Items))
	if dest := os.Getenv("EXPLORER_LIVE_SAMPLE"); dest != "" {
		sample := struct {
			Catalog networkCatalog    `json:"catalog"`
			Anchors anchorSummary     `json:"anchors"`
			Pages   []json.RawMessage `json:"pages"`
			Events  json.RawMessage   `json:"events"`
		}{g.catalog, g.anchors.snapshot(), reverse, w.Body.Bytes()}
		file, err := os.OpenFile(dest, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			t.Fatal(err)
		}
		err = json.NewEncoder(file).Encode(sample)
		if closeErr := file.Close(); err != nil || closeErr != nil {
			t.Fatal("cannot write sample")
		}
	}
}
