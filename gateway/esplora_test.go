package main

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
)

const esploraAll = "transactions,utxos,mempool"
const samplePKH = "76a91462e907b15cbf27d5425399ebf6f0fb50ebb88f1888ac"

var esploraTip = strings.Repeat("7", 64)

func attachEsplora(t *testing.T, g *gateway, features, mode string) *atomic.Int32 {
	t.Helper()
	var sent, tips atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" || r.URL.RawQuery != "" || r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" {
			t.Error("unexpected upstream request")
		}
		switch r.URL.Path {
		case "/api/block-height/0":
			if mode == "wrong" {
				fmt.Fprint(w, sampleState)
			} else {
				fmt.Fprintln(w, bitcoinGenesis)
			}
			return
		case "/api/blocks/tip/height":
			fmt.Fprint(w, "967962")
			return
		case "/api/blocks/tip/hash":
			if tips.Add(1) > 1 && mode == "reorg" {
				fmt.Fprint(w, sampleState)
			} else {
				fmt.Fprint(w, esploraTip)
			}
			return
		case "/api/block-height/967962":
			if mode == "fork" {
				fmt.Fprint(w, sampleState)
			} else {
				fmt.Fprint(w, esploraTip)
			}
			return
		}
		sent.Add(1)
		switch mode {
		case "redirect":
			http.Redirect(w, r, "/private", 302)
			return
		case "unsupported":
			w.WriteHeader(404)
			return
		case "offline":
			w.WriteHeader(503)
			return
		case "limit":
			w.WriteHeader(429)
			return
		case "malformed":
			fmt.Fprint(w, `[{"txid":"private","TxID":"abc"}]`)
			return
		case "nested":
			fmt.Fprint(w, `[{"vin":[`+strings.Repeat("{},", esploraNestedLimit)+`{}]}]`)
			return
		case "oversize":
			fmt.Fprint(w, strings.Repeat(" ", maxResponse+1))
			return
		}
		path := "/api/address/" + sampleAddress + "/"
		confirmed := map[string]any{"confirmed": true, "block_height": 967962, "block_hash": esploraTip, "block_time": 1777777777}
		pending := map[string]any{"confirmed": false}
		if mode == "bad-block" {
			confirmed["block_hash"] = sampleState
		}
		if mode == "false-height" {
			pending["block_height"] = 1
		}
		var rows []any
		switch r.URL.Path {
		case path + "txs/chain/" + fmt.Sprintf("%064x", 25):
			rows = []any{}
		case path + "txs/chain", path + "txs/mempool":
			n, status := 25, confirmed
			if strings.HasSuffix(r.URL.Path, "mempool") {
				n, status = 50, pending
			}
			for i := 1; i <= n; i++ {
				prevout := map[string]any{"scriptpubkey": samplePKH, "scriptpubkey_address": sampleAddress, "value": 1000}
				input := map[string]any{"is_coinbase": false, "txid": sampleCommit, "vout": i, "prevout": prevout}
				change := map[string]any{"scriptpubkey": samplePKH, "value": 200}
				other := map[string]any{"scriptpubkey": "51", "value": 790}
				fee := 10
				switch mode {
				case "unrelated":
					prevout["scriptpubkey"] = "51"
					delete(prevout, "scriptpubkey_address")
					change["scriptpubkey"] = "00"
				case "address":
					prevout["scriptpubkey"] = "51"
				case "conflict":
					input["vout"] = 1
				case "missing":
					delete(input, "prevout")
				case "fee":
					fee++
				case "coinbase":
					input = map[string]any{"is_coinbase": true}
					fee = 0
				case "mislabeled":
					status = pending
				}
				rows = append(rows, map[string]any{"txid": fmt.Sprintf("%064x", i), "vin": []any{input}, "vout": []any{change, other}, "status": status, "fee": fee, "extra": "private-upstream"})
			}
		case path + "utxo":
			n := 2
			if mode == "huge" {
				n = 1001
			}
			for i := 0; i < n; i++ {
				id, status := sampleState, confirmed
				if i > 0 && mode != "duplicate" {
					id, status = sampleCommit, pending
				}
				vout := i
				if mode == "duplicate" {
					vout = 0
				}
				rows = append(rows, map[string]any{"txid": id, "vout": vout, "value": 42000, "status": status})
			}
		default:
			t.Errorf("unexpected path %s", r.URL.Path)
		}
		_ = json.NewEncoder(w).Encode(rows)
	}))
	t.Cleanup(server.Close)
	var err error
	g.esplora, err = newEsplora(server.URL+"/api/", features)
	if err != nil {
		t.Fatal(err)
	}
	return &sent
}

func TestEsploraIsolation(t *testing.T) {
	g := publicFixture(t, nil)
	if w := getPublic(g, addressAPI+"transactions"); w.Code != 503 || !strings.Contains(w.Body.String(), "ADDRESS_DISABLED") {
		t.Fatal(w.Body)
	}
	count := attachEsplora(t, g, "transactions", "offline")
	for _, bad := range []string{"transactions?limit=1", "transactions?cursor=1", "transactions?cursor=" + sampleState + "." + sampleCommit + "&cursor=1", "utxos?cursor=1", "mempool?height=2"} {
		if w := getPublic(g, addressAPI+bad); w.Code != 400 {
			t.Fatal(bad, w.Code, w.Body)
		}
	}
	if w := getPublic(g, addressAPI+"utxos"); w.Code != 503 || !strings.Contains(w.Body.String(), "ADDRESS_DISABLED") {
		t.Fatal(w.Body)
	}
	if w := getPublic(g, "overview"); w.Code != 200 || !strings.Contains(w.Body.String(), `"transactions":true`) || !strings.Contains(w.Body.String(), `"utxos":false`) || count.Load() != 0 {
		t.Fatal(w.Body)
	}
	if w := getPublic(g, addressAPI+"transactions"); w.Code != 503 || count.Load() != 1 {
		t.Fatal(w.Body)
	}
	if w := getPublic(g, "overview"); w.Code != 200 || count.Load() != 1 {
		t.Fatal(w.Body)
	}
	g.esplora.slots <- struct{}{}
	g.esplora.slots <- struct{}{}
	if w := getPublic(g, addressAPI+"transactions"); w.Code != 503 || !strings.Contains(w.Body.String(), "BUSY") {
		t.Fatal(w.Body)
	}
	for _, base := range []string{"http://example.test", "https://user@example.test", "https://example.test/tx", "https://example.test?key", "https://example.test/#token"} {
		if _, err := newEsplora(base, esploraAll); err == nil {
			t.Fatal(base)
		}
	}
	for _, flags := range []string{"", "transactions,transactions", "raw"} {
		if _, err := newEsplora("http://rpc-relay:8080/esplora", flags); err == nil {
			t.Fatal(flags)
		}
	}
}

func TestEsploraConsistency(t *testing.T) {
	for _, tc := range []struct{ mode, path, code string }{
		{"wrong", "transactions", "BITCOIN_NETWORK_MISMATCH"}, {"fork", "transactions", "STATE_CHANGED"},
		{"cursor", "transactions?cursor=" + sampleState + "." + sampleCommit, "STATE_CHANGED"},
		{"reorg", "transactions", "STATE_CHANGED"}, {"bad-block", "utxos", "STATE_CHANGED"},
		{"duplicate", "utxos", "STATE_CHANGED"}, {"huge", "utxos", "ADDRESS_INDEX_LIMIT"},
		{"nested", "transactions", "ADDRESS_INDEX_LIMIT"}, {"oversize", "utxos", "ADDRESS_INDEX_LIMIT"}, {"false-height", "utxos", "INVALID_UPSTREAM_RESPONSE"},
		{"mislabeled", "transactions", "STATE_CHANGED"}, {"conflict", "mempool", "ADDRESS_SPEND_CONFLICT"},
		{"unrelated", "transactions", "INVALID_UPSTREAM_RESPONSE"}, {"fee", "mempool", "INVALID_UPSTREAM_RESPONSE"},
		{"missing", "transactions", "INVALID_UPSTREAM_RESPONSE"}, {"address", "transactions", "INVALID_UPSTREAM_RESPONSE"},
		{"malformed", "mempool", "INVALID_UPSTREAM_RESPONSE"}, {"unsupported", "transactions", "ADDRESS_INDEX_UNSUPPORTED"},
		{"redirect", "mempool", "ADDRESS_INDEX_UNAVAILABLE"}, {"limit", "utxos", "RATE_LIMITED"},
		{"coinbase", "transactions", ""}, {"coinbase", "mempool", "INVALID_UPSTREAM_RESPONSE"},
	} {
		t.Run(tc.mode+"-"+strings.Split(tc.path, "?")[0], func(t *testing.T) {
			g := publicFixture(t, nil)
			count := attachEsplora(t, g, esploraAll, tc.mode)
			w := getPublic(g, addressAPI+tc.path)
			if (tc.code == "") != (w.Code == 200) || !strings.Contains(w.Body.String(), tc.code) || strings.Contains(w.Body.String(), "private") {
				t.Fatal(w.Code, w.Body)
			}
			want := int32(1)
			if tc.mode == "wrong" || tc.mode == "fork" || tc.mode == "cursor" {
				want = 0
			}
			if count.Load() != want {
				t.Fatal(count.Load())
			}
		})
	}
}
