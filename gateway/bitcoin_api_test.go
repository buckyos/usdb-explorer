package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

type coreFixture struct {
	sync.Mutex
	height int
	calls  map[string]int
	change func(string, map[string]any, map[string]any)
}

func btcHash(h int) string {
	if h == 0 {
		return bitcoinGenesis
	}
	return fmt.Sprintf("%064x", h)
}

func btcFixture(t *testing.T) (*gateway, *coreFixture) {
	t.Helper()
	g := publicFixture(t, nil)
	c := &coreFixture{height: 12, calls: map[string]int{}}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c.Lock()
		defer c.Unlock()
		var req rpcRequest
		user, pass, ok := r.BasicAuth()
		if !ok || user != "reader" || pass != "secret" || r.Header.Get("Cookie") != "" ||
			json.NewDecoder(r.Body).Decode(&req) != nil || req.Version != "2.0" || string(req.ID) != "1" {
			t.Error("unexpected Core request")
			return
		}
		c.calls[req.Method]++
		data := map[string]any{"PRIVATE": "private-upstream"}
		env := map[string]any{"jsonrpc": "2.0", "id": 1, "result": data}
		switch req.Method {
		case "getblockchaininfo":
			data["difficulty"] = json.Number("1.417205e14")
			data["chain"], data["initialblockdownload"], data["pruned"] = "main", false, false
			data["blocks"], data["headers"], data["bestblockhash"] = c.height, c.height, btcHash(c.height)
		case "getblockhash":
			h, _ := strconv.Atoi(string(req.Params[0]))
			env["result"] = btcHash(h)
		case "getblockheader", "getblock":
			hash := strings.Trim(string(req.Params[0]), "\"")
			h := 0
			if hash != bitcoinGenesis {
				n, _ := strconv.ParseUint(hash, 16, 32)
				h = int(n)
			}
			data["hash"], data["height"], data["time"], data["nTx"], data["confirmations"] = hash, h, 1700000000+h, 26, c.height-h+1
			if h > 0 {
				data["previousblockhash"] = btcHash(h - 1)
			}
			if req.Method == "getblock" {
				if len(req.Params) != 2 || string(req.Params[1]) != "1" {
					t.Error("unbounded block verbosity")
				}
				ids := make([]string, 26)
				for i := range ids {
					ids[i] = btcHash(200 + i)
				}
				data["tx"], data["size"], data["weight"] = ids, 10000, 30000
			}
		case "getblockstats":
			if len(req.Params) != 2 || string(req.Params[1]) != `["blockhash","height","txs","totalfee"]` {
				t.Error("unbounded statistics")
			}
			hash := strings.Trim(string(req.Params[0]), "\"")
			n, _ := strconv.ParseUint(hash, 16, 32)
			data["blockhash"], data["height"], data["txs"], data["totalfee"] = hash, n, 26, 1541
		case "getmempoolinfo":
			if len(req.Params) != 0 {
				t.Error("unexpected pool arguments")
			}
			data["loaded"], data["size"], data["bytes"] = true, 9150, 3212345
			data["total_fee"], data["mempoolminfee"] = json.Number("0.12345678"), json.Number("0.00000101")
		case "getnetworkhashps":
			if len(req.Params) != 2 || string(req.Params[0]) != strconv.Itoa(min(120, c.height)) ||
				string(req.Params[1]) != strconv.Itoa(c.height) {
				t.Error("unexpected mining range")
			}
			env["result"] = json.Number("1.25e21")
		case "estimatesmartfee":
			if len(req.Params) != 2 || string(req.Params[1]) != `"economical"` {
				t.Error("unexpected estimation arguments")
			}
			switch string(req.Params[0]) {
			case "2":
				data["blocks"], data["feerate"] = 2, json.Number("0.00002456")
			case "6":
				data["blocks"], data["feerate"] = 5, json.Number("0.00001000")
			case "12":
				data["errors"] = []string{"private-upstream"}
			default:
				t.Error("unexpected fee target")
			}
		case "getindexinfo":
			if len(req.Params) != 1 || string(req.Params[0]) != "\"txindex\"" {
				t.Error("unfiltered index")
			}
			data["txindex"] = map[string]any{"synced": true, "best_block_height": c.height}
		case "getrawtransaction":
			if string(req.Params[1]) != "2" {
				t.Error("wrong transaction projection")
			}
			if len(req.Params) == 3 {
				if string(req.Params[2]) != "\""+btcHash(12)+"\"" {
					t.Error("wrong tx block")
				}
				data["in_active_chain"] = true
			}
			data["txid"], data["blockhash"], data["confirmations"] = btcHash(200), btcHash(12), 1
			data["size"], data["vsize"], data["weight"] = 1100, 1000, 3999
			data["hex"], data["fee"] = "private-upstream", json.Number("0.00000001")
			script := map[string]any{"address": "1BoatSLRHtKNngkdXEeobR76b53LETtpyT", "type": "pubkeyhash", "hex": "private-upstream"}
			prev := map[string]any{"value": json.Number("0.00000027"), "scriptPubKey": script}
			data["vin"] = []any{map[string]any{"txid": snap, "vout": 2, "prevout": prev, "txinwitness": []string{"private-upstream"}}}
			outputs := make([]any, 26)
			for i := range outputs {
				outputs[i] = map[string]any{"n": i, "value": json.Number("0.00000001"), "scriptPubKey": script}
			}
			data["vout"] = outputs
		default:
			t.Errorf("unexpected method %s", req.Method)
		}
		if c.change != nil {
			c.change(req.Method, data, env)
		}
		_ = json.NewEncoder(w).Encode(env)
	}))
	t.Cleanup(server.Close)
	auth := filepath.Join(t.TempDir(), "btc.auth")
	if err := os.WriteFile(auth, []byte("reader:secret"), 0600); err != nil {
		t.Fatal(err)
	}
	core, err := newBitcoinSource(server.URL, auth)
	if err != nil {
		t.Fatal(err)
	}
	g.bitcoin = newBitcoinBrowser(core)
	return g, c
}

func (c *coreFixture) mutate(fn func(string, map[string]any, map[string]any)) {
	c.Lock()
	defer c.Unlock()
	c.change = fn
}
func (c *coreFixture) count(name string) int {
	c.Lock()
	defer c.Unlock()
	return c.calls[name]
}

func bitcoinGET(t *testing.T, g *gateway, path string, status int, code string) map[string]any {
	t.Helper()
	w := getPublic(g, "bitcoin/"+path)
	var data map[string]any
	if w.Code != status || w.Header().Get("Cache-Control") != "no-store" || strings.Contains(w.Body.String(), "private-upstream") ||
		json.Unmarshal(w.Body.Bytes(), &data) != nil || data["schema_version"] != publicSchema {
		t.Fatalf("%s: %d %.300s", path, w.Code, w.Body.String())
	}
	if code != "" && data["error"].(map[string]any)["code"] != code {
		t.Fatal(data)
	}
	if status == 200 && (data["network"] != "btc-mainnet" || data["genesis"] != bitcoinGenesis || data["bitcoin_version"] != float64(1)) {
		t.Fatal(data)
	}
	return data
}

func TestBitcoinBrowserPolicy(t *testing.T) {
	g := publicFixture(t, nil)
	bitcoinGET(t, g, "status", 503, "BITCOIN_DISABLED")
	if strings.Contains(getPublic(g, "overview").Body.String(), "bitcoin_version") {
		t.Fatal("advertised disabled capability")
	}
	g, c := btcFixture(t)
	if !strings.Contains(getPublic(g, "overview").Body.String(), "\"bitcoin_version\":1") {
		t.Fatal("missing discovery")
	}
	for _, path := range []string{"stats?target=2", "stats?cursor=1", "stats?block=" + snap,
		"stats/", "status?url=other", "status?", "status?cursor=a", "blocks?cursor=" + snap + ".12.0",
		"blocks?cursor=" + snap + ".12.20", "block/01", "block/4294967296", "block/1?cursor=" + snap + ".25",
		"block/" + snap + "?cursor=" + stateID + ".25", "transactions/" + snap + "?cursor=" + snap + ".25",
		"transactions/" + snap + "?block=" + snap + "&cursor=" + snap + "." + stateID + ".25", "transactions/" + snap + "?block=x",
		"blocks?cursor=1&cursor=2", "%73tatus", "block/1?method=getblock"} {
		bitcoinGET(t, g, path, 400, "INVALID_QUERY")
	}
	bitcoinGET(t, g, "rpc", 404, "NOT_FOUND")
	bitcoinGET(t, g, "blocks/2", 503, "ANCHOR_INDEX_DISABLED")
	{
		w := httptest.NewRecorder()
		g.ServeHTTP(w, httptest.NewRequest("POST", "/api/usdb/v1/bitcoin/status", nil))
		if w.Code != 405 {
			t.Fatal(w.Code)
		}
	}
	for method := range bitcoinMethods {
		if methods[method] {
			t.Fatal("public RPC expanded", method)
		}
	}
	if c.count("getblockchaininfo") != 0 {
		t.Fatal("invalid requests reached Core")
	}
	g.bitcoin.slots <- struct{}{}
	g.bitcoin.slots <- struct{}{}
	bitcoinGET(t, g, "status", 503, "BUSY")
	<-g.bitcoin.slots
	<-g.bitcoin.slots
	g.bitcoin.rpc.buckets["192.0.2.1"] = bucket{0, time.Now()}
	bitcoinGET(t, g, "status", 429, "RATE_LIMITED")
	if getPublic(g, "overview").Code != 200 {
		t.Fatal("Bitcoin exhausted USDB budget")
	}
}

func TestBitcoinBrowserStatus(t *testing.T) {
	g, c := btcFixture(t)
	status := bitcoinGET(t, g, "status", 200, "")
	if status["txindex"] != "ready" || status["pruned"] != false {
		t.Fatal(status)
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockchaininfo" {
			d["pruned"], d["pruneheight"] = true, 10
		}
		if m == "getindexinfo" {
			delete(d, "txindex")
		}
	})
	status = bitcoinGET(t, g, "status", 200, "")
	if status["txindex"] != "disabled" || status["prune_height"] != float64(10) {
		t.Fatal(status)
	}
	bitcoinGET(t, g, "block/9", 503, "BITCOIN_PRUNED")
	bitcoinGET(t, g, "blocks", 200, "")
	if c.count("getblock") != 0 {
		t.Fatal("asked for pruned body")
	}
	bitcoinGET(t, g, "block/10", 200, "")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockchaininfo" {
			d["initialblockdownload"] = true
		}
	})
	bitcoinGET(t, g, "blocks", 503, "BITCOIN_NOT_READY")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockchaininfo" {
			d["headers"] = 13
		}
	})
	bitcoinGET(t, g, "blocks", 503, "BITCOIN_NOT_READY")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockchaininfo" {
			d["chain"] = "regtest"
		}
	})
	bitcoinGET(t, g, "status", 409, "BITCOIN_NETWORK_MISMATCH")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockhash" {
			e["result"] = snap
		}
	})
	bitcoinGET(t, g, "status", 409, "BITCOIN_NETWORK_MISMATCH")
}

func TestBitcoinHeaderPagination(t *testing.T) {
	g, c := btcFixture(t)
	data := bitcoinGET(t, g, "blocks", 200, "")
	if len(data["items"].([]any)) != 10 || data["next_cursor"] != btcHash(12)+".12.10" {
		t.Fatal(data)
	}
	c.Lock()
	c.height++
	c.Unlock()
	path := "blocks?cursor=" + data["next_cursor"].(string)
	end := bitcoinGET(t, g, path, 200, "")
	rows := end["items"].([]any)
	if len(rows) != 3 || rows[2].(map[string]any)["hash"] != bitcoinGenesis || end["next_cursor"] != nil {
		t.Fatal(end)
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockhash" && e["result"] == btcHash(12) {
			e["result"] = snap
		}
	})
	bitcoinGET(t, g, path, 409, "STATE_CHANGED")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockheader" {
			d["confirmations"] = -1
		}
	})
	bitcoinGET(t, g, "blocks", 409, "STATE_CHANGED")
}

func TestBitcoinBodyPaginationAndCache(t *testing.T) {
	g, c := btcFixture(t)
	first := bitcoinGET(t, g, "block/11", 200, "")
	if first["total_fee_sats"] != "1541" || len(first["txids"].([]any)) != 25 || first["next_cursor"] != btcHash(11)+".25" {
		t.Fatal(first)
	}
	path := "block/" + btcHash(11) + "?cursor=" + first["next_cursor"].(string)
	more := bitcoinGET(t, g, path, 200, "")
	if len(more["txids"].([]any)) != 1 || more["txids"].([]any)[0] != btcHash(225) || c.count("getblock") != 1 {
		t.Fatal(more)
	}
	g.bitcoin.until = time.Now().Add(-time.Second)
	bitcoinGET(t, g, path, 200, "")
	if c.count("getblock") != 2 {
		t.Fatal("stale cache")
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockhash" && e["result"] == btcHash(11) {
			e["result"] = snap
		}
	})
	bitcoinGET(t, g, path, 409, "STATE_CHANGED")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblock" {
			d["tx"].([]string)[1] = btcHash(200)
		}
	})
	bitcoinGET(t, g, "block/10", 502, "INVALID_UPSTREAM_RESPONSE")
	bitcoinGET(t, g, "block/13", 404, "BLOCK_NOT_FOUND")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockhash" && e["result"] == btcHash(12) && c.calls["getblock"] == 4 {
			e["result"] = snap
		}
	})
	bitcoinGET(t, g, "block/9", 409, "STATE_CHANGED")
}

func TestBitcoinOptionalStatistics(t *testing.T) {
	g, c := btcFixture(t)
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockstats" {
			delete(e, "result")
			e["error"] = map[string]any{"code": -32601, "message": "private-upstream"}
		}
	})
	if bitcoinGET(t, g, "block/10", 200, "")["total_fee_sats"] != nil {
		t.Fatal("fabricated missing fee")
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockstats" {
			d["blockhash"] = snap
		}
	})
	bitcoinGET(t, g, "block/11", 409, "STATE_CHANGED")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getblockstats" {
			d["totalfee"] = 0
		}
	})
	if bitcoinGET(t, g, "block/12", 200, "")["total_fee_sats"] != "0" {
		t.Fatal("lost zero fee")
	}
}

func TestBitcoinConfirmedTransaction(t *testing.T) {
	g, c := btcFixture(t)
	path := "transactions/" + btcHash(200)
	tx := bitcoinGET(t, g, path, 200, "")
	if tx["output_sats"] != "26" || tx["fee_sats"] != "1" || len(tx["outputs"].([]any)) != 25 {
		t.Fatal(tx)
	}
	bound := path + "?block=" + btcHash(12)
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getindexinfo" {
			d["txindex"] = map[string]any{"synced": true, "best_block_height": 0}
		}
	})
	bitcoinGET(t, g, path, 503, "BITCOIN_TXINDEX_REQUIRED")
	next := bitcoinGET(t, g, bound+"&cursor="+tx["next_cursor"].(string), 200, "")
	if len(next["inputs"].([]any)) != 0 || len(next["outputs"].([]any)) != 1 || next["next_cursor"] != nil || c.count("getindexinfo") != 2 {
		t.Fatal(next)
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getrawtransaction" {
			delete(d["vin"].([]any)[0].(map[string]any), "prevout")
			delete(d, "fee")
		}
	})
	if bitcoinGET(t, g, bound, 200, "")["fee_sats"] != nil {
		t.Fatal("invented fee")
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getrawtransaction" {
			d["vin"] = []any{map[string]any{"coinbase": "private-upstream"}}
			delete(d, "fee")
		}
	})
	if bitcoinGET(t, g, bound, 200, "")["coinbase"] != true {
		t.Fatal("missing coinbase")
	}
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getrawtransaction" {
			d["fee"] = 1
		}
	})
	bitcoinGET(t, g, bound, 502, "INVALID_UPSTREAM_RESPONSE")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getrawtransaction" {
			d["in_active_chain"] = false
		}
	})
	bitcoinGET(t, g, bound, 409, "STATE_CHANGED")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getrawtransaction" {
			delete(d, "blockhash")
			delete(d, "confirmations")
		}
	})
	bitcoinGET(t, g, path, 409, "BITCOIN_UNCONFIRMED")
	c.mutate(func(m string, d, e map[string]any) {
		if m == "getrawtransaction" {
			delete(e, "result")
			e["error"] = map[string]any{"code": -5, "message": "private-upstream"}
		}
	})
	bitcoinGET(t, g, path, 404, "BITCOIN_TX_NOT_FOUND")
}

// Pass real Gateway JSON to the packaged Worker projection. Go-only builds
// can run the remaining contract tests without a Python runtime.
func TestBitcoinWorkerContract(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("requires Python 3 for the Worker projection")
	}
	g, _ := btcFixture(t)
	block, id := btcHash(12), btcHash(200)
	samples := map[string]any{}
	for _, path := range []string{
		"status", "stats", "blocks", "blocks?cursor=" + block + ".12.10",
		"block/12", "block/" + block + "?cursor=" + block + ".25",
		"transactions/" + id, "transactions/" + id + "?block=" + block + "&cursor=" + block + "." + id + ".25",
	} {
		samples["/api/usdb/v1/bitcoin/"+path] = bitcoinGET(t, g, path, 200, "")
	}
	data, err := json.Marshal(samples)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat("../tests/common/bitcoin_contract.py"); os.IsNotExist(err) {
		t.Skip("Worker sources are absent in a standalone Gateway build")
	}
	cmd := exec.Command(python, "-B", "../tests/common/bitcoin_contract.py")
	cmd.Stdin = bytes.NewReader(data)
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("Worker contract: %v %s", err, output)
	}
}

func TestBitcoinSatoshis(t *testing.T) {
	for raw, want := range map[string]uint64{"0": 0, "0.00000001": 1, "0.01": 1000000, "21000000.00000000": maxSats} {
		if n, err := satoshis(json.RawMessage(raw)); err != nil || n != want {
			t.Fatal(raw, n, err)
		}
	}
	for _, s := range []string{"21000001", "0.000000009", "1e-9", "-1", "null", "\"1\"", "0.01.01"} {
		if _, err := satoshis(json.RawMessage(s)); err == nil {
			t.Fatal(s)
		}
	}
}
