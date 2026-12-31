package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"strings"
	"sync/atomic"
	"testing"
)

const sampleAddress = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
const sampleScript = "8b01df4e368ea28f8dc0423bcf7a4923e3a12d307c875e47a0cfbf90b5c39161"
const addressAPI = "bitcoin/addresses/" + sampleAddress + "/"
const sampleHeight = 967957

var sampleCommit = strings.Repeat("3", 64)
var sampleState = strings.Repeat("2", 64)
var historyQuery = "history?height=967957&commit=" + sampleCommit + "&window=144"

func TestAddressScript(t *testing.T) {
	for input, expect := range map[string]string{
		sampleAddress:                                                    sampleScript,
		"3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy":                             "abe51e78fc13a23889f49922cb5917b9c5f2a8f66122aea0d728524f1493d133",
		"BC1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ9E75RS":                     "73e29ce3348ddc401456a41dfa29dbafc45f367cc438944bec5e45c57c0f215c",
		"bc1pqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqpqqenm": "679ce6535f28ef5fd547de6f4e24ea8bd6669e6073715d89f73cfc1130642cea",
	} {
		canonical, hash := addressScript(input)
		if hash != expect || !strings.EqualFold(canonical, input) || strings.HasPrefix(canonical, "BC1") {
			t.Fatal(input, canonical, hash)
		}
	}
	for _, bad := range []string{sampleScript, strings.ToLower(sampleAddress), sampleAddress + "x", "mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn",
		"bc1Qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs", "bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rt"} {
		if _, hash := addressScript(bad); hash != "" {
			t.Fatal(bad)
		}
	}
}

func addressFixture(t *testing.T, mode string) *gateway {
	t.Helper()
	g := publicFixture(t, nil)
	g.catalog.BTCOrigin = 963800
	g.ownerSlots = make(chan struct{}, 1)
	g.balanceSlots = make(chan struct{}, 1)
	var refs, commits, reads atomic.Int32
	block := strings.Repeat("b", 64)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var req struct {
			Method string
			Params []json.RawMessage
		}
		if json.NewDecoder(r.Body).Decode(&req) != nil || r.Method != "POST" {
			t.Error("bad private request")
			return
		}
		var p map[string]any
		if len(req.Params) == 1 {
			_ = json.Unmarshal(req.Params[0], &p)
		}
		var result any
		switch req.Method {
		case "get_rpc_info":
			result = map[string]any{"service": "usdb-indexer", "api_version": "1.0.0", "network": "bitcoin",
				"economic_state_view_version": economicView, "candidate_set_selection_rule": candidateOrder, "economic_page_max_limit": 25,
				"activation_registry_id": g.catalog.Registry, "features": []string{"historical_state_ref", "pass_economic_profile", "candidate_set_view", "pass_snapshot"}}
		case "get_readiness":
			if r.URL.Path == "/indexer" {
				epoch := 0
				if reads.Add(1) > 1 && mode == "epoch" {
					epoch++
				}
				result = map[string]any{"service": "usdb-indexer", "query_ready": true, "consensus_ready": true, "synced_block_height": sampleHeight, "upstream_reorg_epoch": epoch}
			} else {
				floor := sampleHeight - 8
				if mode == "pruned" {
					floor = sampleHeight + 1
				}
				result = map[string]any{"service": "balance-history", "query_ready": mode != "sync", "stable_height": sampleHeight, "stable_block_hash": block,
					"latest_block_commit": sampleCommit, "balance_query_floor": sampleHeight - 10, "history_query_floor": floor}
			}
		case "get_state_ref_at_height":
			if !strings.Contains(string(req.Params[0]), g.catalog.Registry) || refs.Add(1)%2 == 0 && !strings.Contains(string(req.Params[0]), sampleState) {
				t.Error("missing historical guard")
			}
			snap := strings.Repeat("1", 64)
			var ref stateReference
			ref.Height = sampleHeight
			ref.Snapshot.Height, ref.Snapshot.Stable, ref.Snapshot.Hash, ref.Snapshot.ID = sampleHeight, sampleHeight, block, snap
			ref.Local = anchorIdentity{sampleHeight, snap, sampleCommit, g.catalog.Registry, sampleState, map[string]json.RawMessage{"scope": json.RawMessage(`{"network_id":"btc-mainnet","rules_scope":"usdb-testnet-v1"}`)}}
			ref.System.anchorIdentity, ref.System.ID = ref.Local, sampleState
			result = ref
		case "get_owner_passes_at_height":
			if p["owner"] != sampleScript || p["order"] != "desc" || p["page_size"] != float64(10) || p["at_height"] != float64(sampleHeight) {
				t.Error(p)
			}
			owner := sampleScript
			if mode == "wrong-owner" {
				owner = sampleState
			}
			items := []map[string]any{}
			for i := int(p["page"].(float64)) * 10; i < 11 && len(items) < 10; i++ {
				items = append(items, map[string]any{"owner": owner, "inscription_id": fmt.Sprintf("%064xi0", i), "pass_kind": "standard", "state": "active",
					"mint_block_height": 965000, "latest_event_height": sampleHeight - i, "satpoint": "private-upstream"})
			}
			result = map[string]any{"owner": sampleScript, "ever_valid_owner": true, "resolved_height": sampleHeight, "items": items, "total": 11}
		case "resolve_script_hashes":
			if p["include_script_pubkey"] != false || !strings.Contains(string(req.Params[0]), sampleScript) {
				t.Error(p)
			}
			row := map[string]any{"script_hash": sampleScript, "status": "found_overlay", "standard": true, "address": sampleAddress}
			switch mode {
			case "unresolved":
				row["status"] = "unresolved"
			case "invalid-mapping":
				row["address"] = "3J98t1WpEZ73CNmQviecrnyiWrnqRhWNLy"
			case "conflict":
				row["status"] = "conflict"
			}
			result = map[string]any{"network": "bitcoin", "items": []any{row}}
		case "get_network_type":
			result = "bitcoin"
			if mode == "wrong-network" {
				result = "testnet"
			}
		case "get_block_commit":
			if string(req.Params[0]) != "967957" {
				t.Errorf("unpinned BH read")
			}
			commit := sampleCommit
			if commits.Add(1) > 1 && mode == "reorg" {
				commit = sampleState
			}
			result = map[string]any{"block_height": sampleHeight, "btc_block_hash": block, "block_commit": commit}
		case "get_address_balance":
			if mode == "floor-moved" {
				_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": 1, "error": map[string]any{"code": -32048, "message": "private-upstream"}})
				return
			}
			if p["script_hash"] != sampleScript || p["block_height"] != float64(sampleHeight) {
				t.Error(p)
			}
			result = []map[string]any{{"block_height": sampleHeight - 2, "balance": 47}}
			if mode == "empty" {
				result = []any{}
			}
		case "get_address_balance_timeseries", "get_address_flow_buckets":
			bounds := p["block_range"].(map[string]any)
			if p["script_hash"] != sampleScript || p["bucket_size"] != float64(6) || bounds["start"] != float64(sampleHeight-8) || bounds["end"] != float64(sampleHeight+1) {
				t.Error(p)
			}
			rows := []map[string]any{
				{"bucket_start": sampleHeight - 8, "bucket_end": sampleHeight - 2, "net_delta": 10, "change_count": 2, "balance": 50, "inflow": 15, "outflow": 5},
				{"bucket_start": sampleHeight - 2, "bucket_end": sampleHeight + 1, "net_delta": -3, "change_count": 1, "balance": 47, "inflow": 0, "outflow": 3}}
			if mode == "gap" {
				rows[1]["bucket_start"] = sampleHeight
			}
			if mode == "amount" {
				rows[0]["balance"] = 51
			}
			if mode == "flow" {
				rows[0]["inflow"] = 14
			}
			if mode == "missing" {
				delete(rows[1], "inflow")
			}
			result = rows
		default:
			t.Error(req.Method)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": 1, "result": result})
	}))
	t.Cleanup(server.Close)
	g.indexer, _ = newGateway(server.URL+"/indexer", g.chainID, g.genesis)
	g.balanceHistory, _ = newGateway(server.URL+"/bh", g.chainID, g.genesis)
	return g
}

func TestAddressOptInAndGuards(t *testing.T) {
	g := publicFixture(t, nil)
	for _, path := range []string{"passes", "balance", historyQuery} {
		if w := getPublic(g, addressAPI+path); w.Code != 503 || !strings.Contains(w.Body.String(), "ADDRESS_DISABLED") {
			t.Fatal(w.Code, w.Body)
		}
	}
	for _, path := range []string{"balance?method=getnetworkinfo", "passes?cursor=1", "passes?height=5", "passes?height=5&state=" + sampleState + "&cursor=0", historyQuery + "&window=144", historyQuery + "0", historyQuery + "&", strings.Replace(historyQuery, "window=144", "window=0144", 1), "history?"} {
		if w := getPublic(g, addressAPI+path); w.Code != 400 {
			t.Fatal(path, w.Code, w.Body)
		}
	}
	w := httptest.NewRecorder()
	g.ServeHTTP(w, httptest.NewRequest("POST", "/api/usdb/v1/"+addressAPI+"balance", nil))
	if w.Code != 405 {
		t.Fatal(w.Code)
	}
	g = addressFixture(t, "")
	g.balanceSlots <- struct{}{}
	if w := getPublic(g, addressAPI+"balance"); w.Code != 503 || !strings.Contains(w.Body.String(), "BUSY") {
		t.Fatal(w.Body)
	}
	if w := getPublic(g, addressAPI+"passes"); w.Code != 200 {
		t.Fatal(w.Body)
	}
	if w := getPublic(g, "overview"); w.Code != 200 || !strings.Contains(w.Body.String(), `"balance_history":true`) {
		t.Fatal(w.Body)
	}
}

func TestPassAddressResolution(t *testing.T) {
	for _, mode := range []string{"valid", "conflict", "unresolved", "invalid-mapping", "busy", "disabled"} {
		t.Run(mode, func(t *testing.T) {
			g := publicFixture(t, func(method string, _ []json.RawMessage, env map[string]any) {
				if method == "get_pass_economic_profile" {
					env["result"].(map[string]any)["pass"].(map[string]any)["owner_script_hash"] = sampleScript
				}
			})
			mock := addressFixture(t, mode)
			g.balanceHistory, g.balanceSlots, g.ownerSlots = mock.balanceHistory, mock.balanceSlots, mock.ownerSlots
			if mode == "busy" {
				g.balanceSlots <- struct{}{}
			}
			if mode == "disabled" {
				g.ownerSlots = nil
			}
			w := getPublic(g, "passes/"+fixturePass)
			if w.Code != 200 || strings.Contains(w.Body.String(), "owner_btc_addr") != (mode == "valid") ||
				strings.Contains(w.Body.String(), sampleAddress) != (mode == "valid") {
				t.Fatal(w.Code, w.Body)
			}
		})
	}
}

func TestAddressFailures(t *testing.T) {
	for _, tc := range []struct{ mode, path, code string }{
		{"epoch", "passes", "STATE_CHANGED"}, {"wrong-owner", "passes", "INVALID_UPSTREAM_RESPONSE"},
		{"", "passes?height=967957&state=" + sampleCommit, "STATE_CHANGED"},
		{"floor-moved", "balance", "BALANCE_PRUNED"}, {"pruned", historyQuery, "BALANCE_PRUNED"}, {"sync", "balance", "BALANCE_NOT_READY"},
		{"wrong-network", "balance", "BITCOIN_NETWORK_MISMATCH"}, {"reorg", historyQuery, "STATE_CHANGED"},
		{"gap", historyQuery, "INVALID_UPSTREAM_RESPONSE"}, {"flow", historyQuery, "INVALID_UPSTREAM_RESPONSE"},
		{"amount", historyQuery, "INVALID_UPSTREAM_RESPONSE"}, {"missing", historyQuery, "INVALID_UPSTREAM_RESPONSE"},
		{"empty", "balance", "INVALID_UPSTREAM_RESPONSE"},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			w := getPublic(addressFixture(t, tc.mode), addressAPI+tc.path)
			if w.Code == 200 || !strings.Contains(w.Body.String(), tc.code) {
				t.Fatal(w.Code, w.Body)
			}
		})
	}
}

func TestAddressWorkerContract(t *testing.T) {
	g := addressFixture(t, "")
	attachEsplora(t, g, esploraAll, "")
	data := map[string]json.RawMessage{}
	for _, path := range []string{"transactions", "transactions?cursor=" + esploraTip + "." + fmt.Sprintf("%064x", 25), "utxos", "mempool", "balance", historyQuery, "passes", "passes?height=967957&state=" + sampleState + "&cursor=1"} {
		w := getPublic(g, addressAPI+path)
		if w.Code != 200 || strings.Contains(w.Body.String(), "private-upstream") || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatal(w.Code, w.Body)
		}
		if path == "transactions" && (!strings.Contains(w.Body.String(), `"received_sat":"200"`) || !strings.Contains(w.Body.String(), `"spent_sat":"1000"`)) {
			t.Fatal(w.Body)
		}
		data["/api/usdb/v1/"+addressAPI+path] = w.Body.Bytes()
	}
	script := "../tests/common/bitcoin_contract.py"
	if _, err := os.Stat(script); err != nil {
		t.Skip("standalone gateway")
	}
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("requires Python 3")
	}
	samples, _ := json.Marshal(data)
	cmd := exec.Command("python3", "-B", script, "addresses")
	cmd.Stdin = bytes.NewReader(samples)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
}
