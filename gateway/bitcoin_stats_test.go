package main

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestBitcoinStatistics(t *testing.T) {
	g, c := btcFixture(t)
	if !strings.Contains(getPublic(g, "overview").Body.String(), `"bitcoin_stats_version":1`) {
		t.Fatal("missing stats capability")
	}
	page := bitcoinGET(t, g, "stats", 200, "")
	pool := page["mempool"].(map[string]any)
	fees := page["fees"].([]any)
	mining := page["mining"].(map[string]any)
	if page["bitcoin_stats_version"] != float64(1) || pool["status"] != "ready" ||
		pool["total_fee_sats"] != "12345678" || pool["min_sat_kvb"] != "101" ||
		pool["transactions"] != float64(9150) || pool["vbytes"] != float64(3212345) ||
		len(fees) != 3 || fees[0].(map[string]any)["sat_kvb"] != "2456" ||
		fees[1].(map[string]any)["blocks"] != float64(5) || len(fees[2].(map[string]any)) != 1 ||
		mining["difficulty"] != "141720500000000" || mining["hashes_per_second"] != "1250000000000000000000" ||
		mining["window"] != float64(12) {
		t.Fatal(page)
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getmempoolinfo" {
			d["loaded"] = false
		}
	})
	hit := bitcoinGET(t, g, "stats", 200, "")
	if hit["updated_at"] != page["updated_at"] || c.count("getmempoolinfo") != 1 ||
		c.count("estimatesmartfee") != 3 || c.count("getnetworkhashps") != 1 {
		t.Fatal("missed the same-tip aggregate cache")
	}
	c.Lock()
	c.height = 123
	c.Unlock()
	fresh := bitcoinGET(t, g, "stats", 200, "")
	pool = fresh["mempool"].(map[string]any)
	if pool["status"] != "loading" || len(pool) != 1 || c.count("getmempoolinfo") != 2 ||
		fresh["mining"].(map[string]any)["window"] != float64(120) {
		t.Fatal(fresh)
	}
	g.bitcoin.stats.until = time.Now().Add(-time.Second)
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getmempoolinfo" {
			d["size"], d["bytes"], d["total_fee"], d["mempoolminfee"] = 0, 0, 0, 0
		}
	})
	pool = bitcoinGET(t, g, "stats", 200, "")["mempool"].(map[string]any)
	if pool["transactions"] != float64(0) || pool["total_fee_sats"] != "0" ||
		pool["min_sat_kvb"] != "0" || c.count("getmempoolinfo") != 3 {
		t.Fatal(pool)
	}
}

func TestBitcoinStatsPartial(t *testing.T) {
	g, c := btcFixture(t)
	c.mutate(func(m string, d, e map[string]any) {
		switch m {
		case "getnetworkhashps":
			e["result"] = 0
		case "getblockchaininfo":
			d["difficulty"] = "private-upstream"
		case "getmempoolinfo":
			d["bytes"] = 1
		case "estimatesmartfee":
			d["feerate"] = json.Number("0.000000001")
		}
	})
	page := bitcoinGET(t, g, "stats", 200, "")
	pool := page["mempool"].(map[string]any)
	if len(pool) != 1 || pool["status"] != "unavailable" || len(page["mining"].(map[string]any)) != 1 {
		t.Fatal(page)
	}
	for _, row := range page["fees"].([]any) {
		if len(row.(map[string]any)) != 1 {
			t.Fatal("invented estimate", row)
		}
	}
	g.bitcoin.stats.until = time.Time{}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getmempoolinfo" || m == "getnetworkhashps" {
			e["error"] = map[string]any{"code": -32601, "message": "private-upstream"}
			delete(e, "result")
		}
	})
	page = bitcoinGET(t, g, "stats", 200, "")
	if page["mempool"].(map[string]any)["status"] != "unavailable" ||
		page["mining"].(map[string]any)["difficulty"] == nil ||
		page["fees"].([]any)[0].(map[string]any)["sat_kvb"] != "2456" {
		t.Fatal(page)
	}
	bitcoinGET(t, g, "blocks", 200, "")
}

func TestBitcoinStatsRecheckAndCoalesce(t *testing.T) {
	g, c := btcFixture(t)
	var wg sync.WaitGroup
	for range 2 {
		wg.Go(func() {
			if _, err := g.bitcoin.read(context.Background(), bitcoinQuery{kind: "stats"}); err != nil {
				t.Error(err)
			}
		})
	}
	wg.Wait()
	if c.count("getmempoolinfo") != 1 {
		t.Fatal("duplicated sampling")
	}
	replaced := false
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockchaininfo" {
			replaced = false
		}
		if m == "getblockhash" && e["result"] == btcHash(12) {
			if replaced {
				e["result"] = btcHash(999)
			}
			replaced = true
		}
	})
	bitcoinGET(t, g, "stats", 409, "STATE_CHANGED")
	g.bitcoin.stats.until = time.Time{}
	bitcoinGET(t, g, "stats", 409, "STATE_CHANGED")
	c.mutate(nil)
	bitcoinGET(t, g, "stats", 200, "")
	if c.count("getmempoolinfo") != 3 {
		t.Fatal("replaced sample was cached")
	}
}

func TestBitcoinStatsProbeTimeout(t *testing.T) {
	g, c := btcFixture(t)
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getmempoolinfo" {
			// Exceed the optional probe deadline, but not the regular RPC timeout.
			time.Sleep(650 * time.Millisecond)
		}
	})
	page := bitcoinGET(t, g, "stats", 200, "")
	if page["mempool"].(map[string]any)["status"] != "unavailable" ||
		page["fees"].([]any)[0].(map[string]any)["sat_kvb"] != "2456" ||
		page["mining"].(map[string]any)["hashes_per_second"] == nil {
		t.Fatal(page)
	}
}
