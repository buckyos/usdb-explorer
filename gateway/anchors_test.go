package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const snap = "1111111111111111111111111111111111111111111111111111111111111111"
const stateID = "2222222222222222222222222222222222222222222222222222222222222222"
const btcID = "0000000000000000000111111111111111111111111111111111111111111111"
const otherID = "0000000000000000000222222222222222222222222222222222222222222222"

func testExtra(btc, age uint32) string {
	return fmt.Sprintf("0x010001%08x%08x%s%s%s00000003", btc, age, snap, stateID, strings.Repeat("f", 64))
}
func blockID(n uint64) string { return fmt.Sprintf("0x%064x", n) }

type testChains struct {
	mu                        sync.Mutex
	head, fork, gap, epoch    uint64
	hash, coreHash            string
	missing, mixed, ibd, flip bool
	calls                     map[string]int
}

func (c *testChains) edit(change func()) {
	c.mu.Lock()
	defer c.mu.Unlock()
	change()
}
func (c *testChains) id(n uint64) string {
	if n == 0 {
		return "0x" + strings.Repeat("a", 64)
	}
	if c.fork != 0 && n >= c.fork {
		return blockID(n + 100000)
	}
	return blockID(n)
}

func anchorFixture(t *testing.T, core bool) (*gateway, *testChains) {
	t.Helper()
	g := publicFixture(t, nil)
	c := &testChains{head: 30, hash: btcID, coreHash: btcID, calls: map[string]int{}}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c.mu.Lock()
		defer c.mu.Unlock()
		var req struct {
			Method string            `json:"method"`
			Params []json.RawMessage `json:"params"`
		}
		if json.NewDecoder(r.Body).Decode(&req) != nil {
			t.Error("invalid request")
			return
		}
		c.calls[req.Method]++
		envelope := map[string]any{"jsonrpc": "2.0", "id": 1}
		var result any
		switch req.Method {
		case "eth_chainId":
			result = "0x1"
		case "eth_getBlockByNumber":
			n := c.head
			if string(req.Params[0]) != "\"latest\"" {
				n, _ = hexNumber(req.Params[0])
			}
			if len(req.Params) != 2 || string(req.Params[1]) != "false" {
				t.Error("expected hash-only block")
			}
			if n <= c.head && (n == 0 || n != c.gap) {
				b := map[string]any{"number": quantity(n), "hash": c.id(n), "parentHash": blockID(0), "timestamp": "0x10"}
				if n > 0 {
					b["parentHash"] = c.id(n - 1)
					b["extraData"] = testExtra(100, uint32(n-1))
				}
				result = b
			}
		case "get_rpc_info":
			result = map[string]any{"service": "usdb-indexer", "api_version": "1.0.0", "network": "bitcoin", "economic_state_view_version": economicView, "candidate_set_selection_rule": candidateOrder, "economic_page_max_limit": 100, "activation_registry_id": g.catalog.Registry, "features": []string{"historical_state_ref", "pass_economic_profile", "candidate_set_view", "pass_snapshot"}}
		case "get_readiness":
			result = map[string]any{"service": "usdb-indexer", "query_ready": true, "consensus_ready": true, "synced_block_height": 100, "balance_history_stable_height": 101, "upstream_reorg_epoch": c.epoch}
		case "get_state_ref_at_height":
			if c.missing {
				envelope["error"] = map[string]any{"code": -32041, "message": "private upstream"}
				break
			}
			if !strings.Contains(string(req.Params[0]), stateID) || !strings.Contains(string(req.Params[0]), g.catalog.Registry) {
				t.Error("unpinned historical identity")
			}
			local := anchorIdentity{100, snap, btcID, g.catalog.Registry, stateID, map[string]json.RawMessage{"scope": json.RawMessage(`{"network_id":"btc-mainnet","rules_scope":"usdb-testnet-v1"}`)}}
			var ref stateReference
			ref.Height = 100
			ref.Snapshot.Height, ref.Snapshot.Stable, ref.Snapshot.ID, ref.Snapshot.Hash = 100, 100, snap, c.hash
			ref.Local, ref.System.anchorIdentity, ref.System.ID = local, local, stateID
			if c.mixed {
				ref.System.Commit = otherID
			}
			result = ref
		case "get_pass_history":
			if c.flip {
				c.epoch++
			}
			result = map[string]any{"resolved_height": 100, "total": 1, "items": []any{map[string]any{"event_id": 9007199254740993, "block_height": 98, "inscription_id": fixturePass, "event_type": "owner_transfer", "state": "active", "owner": "PRIVATE"}}}
		case "getblockchaininfo", "getblockhash", "getblockheader":
			user, password, ok := r.BasicAuth()
			if !ok || user != "reader" || password != "dummy" {
				t.Error("missing isolated read credentials")
			}
			switch req.Method {
			case "getblockchaininfo":
				result = map[string]any{"chain": "main", "blocks": 101, "headers": 101, "bestblockhash": otherID, "initialblockdownload": c.ibd}
			case "getblockhash":
				switch string(req.Params[0]) {
				case "0":
					result = bitcoinGenesis
				case "100":
					result = c.coreHash
				case "101":
					result = otherID
				}
			case "getblockheader":
				n := 100
				hash := btcID
				if strings.Contains(string(req.Params[0]), otherID) {
					n = 101
					hash = otherID
				}
				result = map[string]any{"hash": hash, "previousblockhash": snap, "height": n, "confirmations": 102 - n, "nTx": 2050, "time": 1700000000}
			}
		default:
			t.Error("unexpected RPC", req.Method)
		}
		if result != nil || envelope["error"] == nil {
			envelope["result"] = result
		}
		_ = json.NewEncoder(w).Encode(envelope)
	}))
	t.Cleanup(server.Close)
	g.upstream = server.URL
	g.indexer.upstream = server.URL
	dir := t.TempDir()
	var source *bitcoinSource
	var err error
	if core {
		file := filepath.Join(dir, "auth")
		if err = os.WriteFile(file, []byte("reader:dummy\n"), 0600); err != nil {
			t.Fatal(err)
		}
		source, err = newBitcoinSource(server.URL, file)
		if err != nil {
			t.Fatal(err)
		}
	}
	g.anchors, err = openAnchors(filepath.Join(dir, "anchors.sqlite"), g.catalog, source)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { g.anchors.db.Close() })
	return g, c
}

func refreshTest(t *testing.T, g *gateway) anchorSummary {
	t.Helper()
	s, err := g.anchors.sync(t.Context(), g)
	if err != nil {
		t.Fatal(err)
	}
	g.anchors.publish(s)
	return s
}

func TestAnchorLayout(t *testing.T) {
	var b anchorBlock
	extra := testExtra(963800, 31)
	if err := b.decode(extra, 963800); err != nil || b.Snapshot != snap || b.State != stateID || b.BTC != 963800 || b.Age != 31 || b.Pass != strings.Repeat("f", 64)+"i3" {
		t.Fatal(err, b)
	}
	for _, bad := range []string{extra[2:], extra + "00", "0x02" + extra[4:], "0x010002" + extra[8:], testExtra(963799, 1), testExtra(963800, 6651)} {
		if b.decode(bad, 963800) == nil {
			t.Fatal("accepted unsupported selector")
		}
	}
	parent := anchorBlock{Number: 1, Hash: blockID(1), BTC: 100, Snapshot: snap, State: stateID}
	child := anchorBlock{Number: 2, Hash: blockID(2), Parent: parent.Hash, BTC: 100, Age: 1, Snapshot: snap, State: stateID}
	if !child.follows(parent) {
		t.Fatal("invalid fixture")
	}
	for _, bad := range []func(*anchorBlock){func(b *anchorBlock) { b.BTC-- }, func(b *anchorBlock) { b.Age++ }, func(b *anchorBlock) { b.Snapshot = stateID }, func(b *anchorBlock) { b.State = snap }, func(b *anchorBlock) { b.Parent = blockID(0) }} {
		v := child
		bad(&v)
		if v.follows(parent) {
			t.Fatal("invalid reuse")
		}
	}
}

func TestAnchorReverseAndFork(t *testing.T) {
	g, c := anchorFixture(t, false)
	s := refreshTest(t, g)
	if s.BitcoinHash != btcID || s.Status != "ready" || s.Latest.Number != 30 {
		t.Fatal(s)
	}
	first := getPublic(g, "bitcoin/blocks/100")
	var out anchorResult
	if first.Code != 200 || json.Unmarshal(first.Body.Bytes(), &out) != nil || len(out.Items) != 25 || *out.First != 1 || *out.Last != 30 || out.Count != 30 || out.Items[0].Age != 29 || out.Next == "" {
		t.Fatal(first.Body.String())
	}
	cursor := "bitcoin/blocks/" + btcID + "?cursor=" + out.Next
	c.edit(func() { c.head = 32 })
	refreshTest(t, g)
	second := getPublic(g, cursor)
	var page anchorResult
	if second.Code != 200 || json.Unmarshal(second.Body.Bytes(), &page) != nil || len(page.Items) != 5 || page.Count != 30 || page.Items[0].Number != 5 || page.Next != "" {
		t.Fatal(second.Body.String())
	}
	c.edit(func() { c.fork = 8 })
	if getPublic(g, cursor).Code != 409 {
		t.Fatal("exposed old branch before repair")
	}
	refreshTest(t, g)
	if getPublic(g, cursor).Code != 409 {
		t.Fatal("accepted old cursor")
	}
	var count int
	if err := g.anchors.db.QueryRow("SELECT count(*) FROM blocks WHERE n>7 AND hash<?", blockID(100000)).Scan(&count); err != nil || count != 0 {
		t.Fatal(err, count)
	}
	c.edit(func() { c.head = 7 })
	if s = refreshTest(t, g); s.Latest.Number != 7 || s.Latest.Hash != blockID(7) {
		t.Fatal(s)
	}
	c.edit(func() { c.head = 0 })
	if s = refreshTest(t, g); s.Latest != nil || s.Coverage.Through != 0 {
		t.Fatal(s)
	}
	if getPublic(g, "bitcoin/blocks/"+btcID).Code != 404 {
		t.Fatal("old hash survived rollback")
	}
}

func TestAnchorGapAndHistory(t *testing.T) {
	g, c := anchorFixture(t, false)
	c.edit(func() { c.head = 70; c.gap = 42 })
	if _, err := g.anchors.sync(t.Context(), g); err == nil {
		t.Fatal("accepted a hole")
	}
	if last, err := g.anchors.last(t.Context(), g); err != nil || last.Number != 0 {
		t.Fatal("partial batch persisted")
	}
	c.edit(func() { c.gap = 0; c.missing = true })
	s := refreshTest(t, g)
	if s.Status != "backfilling" || s.Coverage.Through != 64 || s.BitcoinHash != "" {
		t.Fatal(s)
	}
	if got := getPublic(g, "bitcoin/blocks/100"); got.Code != 503 || strings.Contains(got.Body.String(), "private") {
		t.Fatal(got.Body.String())
	}
	c.edit(func() { c.missing = false; c.mixed = true })
	if s = refreshTest(t, g); s.Status != "ready" || s.BitcoinHash != "" {
		t.Fatal(s)
	}
	c.edit(func() { c.mixed = false })
	if s = refreshTest(t, g); s.BitcoinHash != btcID {
		t.Fatal(s)
	}
	if got := getPublic(g, "overview"); got.Code != 200 || !strings.Contains(got.Body.String(), btcID) {
		t.Fatal(got.Body.String())
	}
	c.edit(func() { c.hash = otherID })
	if got := getPublic(g, "bitcoin/blocks/"+btcID); got.Code != 409 {
		t.Fatal(got.Code)
	}
	g.anchors.publish(s)
	if g.anchors.snapshot().BitcoinHash != "" {
		t.Fatal("stale background result restored an invalidated hash")
	}
	if getPublic(g, "bitcoin/blocks/"+btcID).Code != 404 {
		t.Fatal("stale binding")
	}
	if refreshTest(t, g).BitcoinHash != "" || getPublic(g, "bitcoin/blocks/100").Code != 409 {
		t.Fatal("accepted a replacement BTC hash under the same selector")
	}
	c.edit(func() { c.hash = btcID })
	if refreshTest(t, g).BitcoinHash != btcID {
		t.Fatal("did not revalidate restored state")
	}
}

func TestAnchorCoreAndLifecycle(t *testing.T) {
	g, c := anchorFixture(t, true)
	s := refreshTest(t, g)
	if s.Tip == nil || s.Tip.Height != 101 || s.BitcoinHash != btcID {
		t.Fatal(s)
	}
	for _, ref := range []string{"100", btcID, "101"} {
		got := getPublic(g, "bitcoin/blocks/"+ref)
		if got.Code != 200 || !strings.Contains(got.Body.String(), `"nTx":2050`) {
			t.Fatal(got.Body.String())
		}
		if ref == "101" && !strings.Contains(got.Body.String(), `"references":"0"`) {
			t.Fatal(got.Body.String())
		}
	}
	route := "passes/" + fixturePass + "/history?height=100&state=" + stateID
	got := getPublic(g, route)
	if got.Code != 200 || strings.Contains(got.Body.String(), "PRIVATE") || !strings.Contains(got.Body.String(), `"event_id":"9007199254740993"`) {
		t.Fatal(got.Body.String())
	}
	c.edit(func() { c.flip = true })
	if getPublic(g, route).Code != 409 {
		t.Fatal("mixed pass history")
	}
	c.edit(func() { c.coreHash = otherID })
	if getPublic(g, "bitcoin/blocks/"+btcID).Code != 409 {
		t.Fatal("old BTC block")
	}
	c.edit(func() { c.ibd = true })
	if s = refreshTest(t, g); s.Tip != nil || s.BitcoinHash != "" || getPublic(g, "bitcoin/blocks/100").Code != 503 {
		t.Fatal("published syncing tip")
	}
}

func TestAnchorRequestPolicy(t *testing.T) {
	g, _ := anchorFixture(t, false)
	for _, path := range []string{"bitcoin/blocks/01", "bitcoin/blocks/4294967296", "bitcoin/blocks/100?cursor=abc", "bitcoin/blocks/100?url=bad", "bitcoin/blocks/" + btcID + "?cursor=x", "passes/" + fixturePass + "/history", "passes/" + fixturePass + "/history?height=100&state=" + stateID + "&cursor=-1"} {
		if got := getPublic(g, path); got.Code != 400 {
			t.Error(path, got.Code)
		}
	}
	if getPublic(g, "bitcoin/blocks/100").Code != 503 {
		t.Fatal("served before initialization")
	}
	if got := getPublic(publicFixture(t, nil), "bitcoin/blocks/100"); got.Code != 503 || !strings.Contains(got.Body.String(), "ANCHOR_INDEX_DISABLED") {
		t.Fatal(got.Body.String())
	}
	for _, name := range []string{"getblockhash", "getblockheader", "getblockchaininfo", "get_pass_history", "get_state_ref_at_height"} {
		if methods[name] {
			t.Fatal("public method", name)
		}
	}
}

func TestAnchorPersistenceAndRange(t *testing.T) {
	g, _ := anchorFixture(t, false)
	path := filepath.Join(t.TempDir(), "reopen.sqlite")
	a, err := openAnchors(path, g.catalog, nil)
	if err != nil {
		t.Fatal(err)
	}
	base := anchorBlock{Hash: g.genesis}
	ctx := context.Background()
	for group := 0; group < 20; group++ {
		batch := make([]anchorBlock, 500)
		for j := range batch {
			n := base.Number + uint64(j) + 1
			parent := blockID(n - 1)
			if j == 0 {
				parent = base.Hash
			}
			batch[j] = anchorBlock{n, blockID(n), parent, uint32(100 + group), uint32(j), snap, stateID, fixturePass}
		}
		if err = a.commit(ctx, base, batch, false); err != nil {
			t.Fatal(err)
		}
		base = batch[len(batch)-1]
	}
	if err = a.db.Close(); err != nil {
		t.Fatal(err)
	}
	bad := g.catalog
	bad.Registry = otherID
	if _, err = openAnchors(path, bad, nil); err == nil {
		t.Fatal("accepted foreign registry")
	}
	a, err = openAnchors(path, g.catalog, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer a.db.Close()
	last, err := a.last(ctx, g)
	if err != nil || last != base {
		t.Fatal(err, last)
	}
	cover := anchorCoverage{base.Number, base.Hash, base.Number}
	recent, err := a.recent(ctx, base.Number)
	if err != nil || len(recent) != 6 || recent[0] != (anchorRange{119, 9501, 10000}) || recent[5].First != 7001 {
		t.Fatal(err, recent)
	}
	out := anchorResult{Coverage: cover}
	if _, err = a.page(ctx, &out, 110, ""); err != nil || out.Count != 500 || len(out.Items) != 25 || *out.First != 5001 || *out.Last != 5500 {
		t.Fatal(err, out.Count)
	}
	if err = a.commit(ctx, anchorBlock{Number: 9999, Hash: blockID(9999), BTC: 119}, []anchorBlock{{Number: 10000, Hash: blockID(7)}}, true); err == nil {
		t.Fatal("accepted corrupt replacement")
	}
	if last, err = a.last(ctx, g); err != nil || last != base {
		t.Fatal("uncommitted rollback")
	}
	a.publish(anchorSummary{Status: "ready", Coverage: &cover})
	a.summary.Updated = time.Now().Add(-time.Minute)
	if a.snapshot().Coverage != nil {
		t.Fatal("published stale checkpoint")
	}
}
