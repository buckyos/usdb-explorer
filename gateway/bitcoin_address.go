package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/btcsuite/btcd/btcutil/base58"
	"github.com/btcsuite/btcd/btcutil/bech32"
)

// Canonical mainnet address and Electrum-order script hash used by both private services.
func addressScript(address string) (string, string) {
	if len(address) < 14 || len(address) > 90 {
		return "", ""
	}
	var script []byte
	if strings.EqualFold(address[:3], "bc1") {
		prefix, words, enc, err := bech32.DecodeGeneric(address)
		if err != nil || prefix != "bc" || len(words) < 2 || words[0] > 16 {
			return "", ""
		}
		op := words[0]
		program, err := bech32.ConvertBits(words[1:], 5, 8, false)
		if err != nil || len(program) < 2 || len(program) > 40 {
			return "", ""
		}
		if op == 0 {
			if enc != bech32.Version0 || len(program) != 20 && len(program) != 32 {
				return "", ""
			}
		} else {
			if enc != bech32.VersionM {
				return "", ""
			}
			op += 0x50
		}
		script = append([]byte{op, byte(len(program))}, program...)
		address = strings.ToLower(address)
	} else {
		data, version, err := base58.CheckDecode(address)
		if err != nil || len(data) != 20 {
			return "", ""
		}
		switch version {
		case 0:
			script = append(append([]byte{0x76, 0xa9, 20}, data...), 0x88, 0xac)
		case 5:
			script = append(append([]byte{0xa9, 20}, data...), 0x87)
		default:
			return "", ""
		}
	}
	return address, scriptDigest(script)
}

func scriptDigest(script []byte) string {
	hash := sha256.Sum256(script)
	slices.Reverse(hash[:])
	return hex.EncodeToString(hash[:])
}

type addressQuery struct {
	address, script, kind, pin, after string
	height, page, window              uint32
}

func parseAddress(resource string, u *url.URL) (addressQuery, error) {
	var q addressQuery
	invalid := &publicFailure{400, "INVALID_QUERY"}
	raw, kind, _ := strings.Cut(resource, "/")
	q.kind = kind
	q.address, q.script = addressScript(raw)
	if q.address == "" || u.ForceQuery || len(u.RawQuery) > 192 {
		return q, invalid
	}
	params, err := url.ParseQuery(u.RawQuery)
	if err != nil || u.RawQuery != "" && strings.Count(u.RawQuery, "&")+1 != len(params) {
		return q, invalid
	}
	for _, v := range params {
		if len(v) != 1 || v[0] == "" {
			return q, invalid
		}
	}
	h, ok := btcNumber(params.Get("height"))
	q.height = h
	switch kind {
	case "transactions":
		if u.RawQuery != "" {
			q.pin, q.after, _ = strings.Cut(params.Get("cursor"), ".")
			if len(params) != 1 || params.Encode() != u.RawQuery || !digestText.MatchString(q.pin) || !digestText.MatchString(q.after) {
				return q, invalid
			}
		}
	case "utxos", "mempool", "balance":
		if u.RawQuery != "" {
			return q, invalid
		}
	case "passes":
		if u.RawQuery == "" {
			return q, nil
		}
		q.pin = params.Get("state")
		if !ok || !digestText.MatchString(q.pin) {
			return q, invalid
		}
		if len(params) != 2 {
			q.page, ok = btcNumber(params.Get("cursor"))
			if len(params) != 3 || !ok || q.page == 0 || q.page > 99999 {
				return q, invalid
			}
		}
	case "history":
		q.pin = params.Get("commit")
		window, valid := btcNumber(params.Get("window"))
		q.window = window
		if len(params) != 3 || !ok || !valid || !digestText.MatchString(q.pin) || q.window != 144 && q.window != 1008 {
			return q, invalid
		}
	default:
		return q, &publicFailure{404, "NOT_FOUND"}
	}
	return q, nil
}

func (g *gateway) serveAddress(w http.ResponseWriter, r *http.Request, resource string) {
	q, err := parseAddress(resource, r.URL)
	if err != nil {
		publicError(w, err)
		return
	}
	slots, provider := g.balanceSlots, g.balanceHistory
	activity := q.kind == "transactions" || q.kind == "utxos" || q.kind == "mempool"
	if activity {
		if !g.esplora.enabled(q.kind) {
			publicError(w, &publicFailure{503, "ADDRESS_DISABLED"})
			return
		}
		slots, provider = g.esplora.slots, g.esplora.rpc
	} else if q.kind == "passes" {
		slots, provider = g.ownerSlots, g.indexer
	}
	if slots == nil || provider == nil {
		publicError(w, &publicFailure{503, "ADDRESS_DISABLED"})
		return
	}
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	if !provider.allow(ip, 4) {
		publicError(w, &publicFailure{429, "RATE_LIMITED"})
		return
	}
	select {
	case slots <- struct{}{}:
		defer func() { <-slots }()
	default:
		publicError(w, &publicFailure{503, "BUSY"})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 7*time.Second)
	defer cancel()
	if !g.catalog.valid(g) || g.catalog.BTCNetwork != "btc-mainnet" || !g.identity(ctx, false) {
		publicError(w, &publicFailure{503, "CHAIN_IDENTITY_UNAVAILABLE"})
		return
	}
	data := map[string]any{"schema_version": publicSchema, "network": "btc-mainnet", "address": q.address, "script_hash": q.script}
	if activity {
		err = g.esplora.read(ctx, q, data)
	} else if q.kind == "passes" {
		err = g.ownerPasses(ctx, q, data)
	} else {
		err = provider.addressBalance(ctx, q, data)
	}
	if err != nil {
		publicError(w, err)
		return
	}
	publicJSON(w, 200, data)
}

const ownerPageSize = 10

type ownedPass struct {
	ID    string `json:"inscription_id"`
	State string `json:"state"`
	Kind  string `json:"pass_kind"`
	Event uint32 `json:"latest_event_height"`
	Mint  uint32 `json:"mint_block_height"`
}

// The owner RPC has no expected_state. Fence it with historical references
// and a durable reorg epoch, as for the pass event timeline.
func (g *gateway) ownerPasses(ctx context.Context, q addressQuery, data map[string]any) error {
	ready, err := g.indexerReady(ctx)
	if err != nil {
		return err
	}
	if !ready.QueryReady || ready.Height == nil || ready.Epoch == nil || q.height > *ready.Height {
		return &publicFailure{503, "INDEXER_NOT_READY"}
	}
	h := q.height
	if q.pin == "" {
		h = *ready.Height
	}
	first, err := g.historical(ctx, h, "", q.pin)
	if err != nil {
		return err
	}
	params := map[string]any{"owner": q.script, "at_height": h, "order": "desc", "page": q.page, "page_size": ownerPageSize}
	var result struct {
		Height uint32  `json:"resolved_height"`
		Owner  string  `json:"owner"`
		Ever   *bool   `json:"ever_valid_owner"`
		Total  *uint64 `json:"total"`
		Items  []struct {
			ownedPass
			Owner string `json:"owner"`
		} `json:"items"`
	}
	if err = g.indexer.rpcValue(ctx, "get_owner_passes_at_height", []any{params}, &result); err != nil {
		return err
	}
	offset := uint64(q.page) * ownerPageSize
	if result.Height != h || result.Owner != q.script || result.Ever == nil || result.Total == nil || result.Items == nil ||
		*result.Total > 1000000 || offset > 0 && offset >= *result.Total || uint64(len(result.Items)) != min(ownerPageSize, *result.Total-offset) {
		return invalidResponse()
	}
	prev := h
	items := make([]ownedPass, 0, len(result.Items))
	seen := map[string]bool{}
	for _, p := range result.Items {
		if p.Owner != q.script || !validPassID(p.ID) || seen[p.ID] || p.Event > prev || p.Mint < g.catalog.BTCOrigin || p.Event < p.Mint ||
			!validPassClass(p.Kind, p.State) {
			return invalidResponse()
		}
		seen[p.ID] = true
		prev = p.Event
		items = append(items, p.ownedPass)
	}
	second, err := g.historical(ctx, h, first.Snapshot.ID, first.System.ID)
	if err != nil {
		return err
	}
	after, err := g.indexerReady(ctx)
	if err != nil {
		return err
	}
	if !after.QueryReady || after.Height == nil || *after.Height < h || after.Epoch == nil || *ready.Epoch != *after.Epoch || first.Snapshot.Hash != second.Snapshot.Hash || first.Local.Commit != second.Local.Commit {
		return changed()
	}
	data["btc_height"], data["bitcoin_hash"], data["snapshot_id"], data["system_state_id"] = h, first.Snapshot.Hash, first.Snapshot.ID, first.System.ID
	data["ever_valid_owner"], data["total"], data["items"] = *result.Ever, *result.Total, items
	if offset+uint64(len(items)) < *result.Total {
		data["next_cursor"] = strconv.Itoa(int(q.page + 1))
	}
	return nil
}

// The Indexer currently returns a script hash without an address. Resolution is
// optional display metadata. Never trust a registry hit without re-encoding it.
func (g *gateway) resolveOwner(ctx context.Context, p *passProfile) {
	if p.BTCAddress != nil {
		if _, hash := addressScript(*p.BTCAddress); hash == p.Owner {
			return
		}
		p.BTCAddress = nil
	}
	if g.ownerSlots == nil || g.balanceHistory == nil {
		return
	}
	select {
	case g.balanceSlots <- struct{}{}:
		defer func() { <-g.balanceSlots }()
	default:
		return
	}
	ctx, cancel := context.WithTimeout(ctx, 500*time.Millisecond)
	defer cancel()
	var response struct {
		Network string `json:"network"`
		Items   []struct {
			Hash     string `json:"script_hash"`
			Status   string `json:"status"`
			Address  string `json:"address"`
			Standard bool   `json:"standard"`
		} `json:"items"`
	}
	params := map[string]any{"script_hashes": []string{p.Owner}, "include_script_pubkey": false}
	if g.balanceHistory.rpcValue(ctx, "resolve_script_hashes", []any{params}, &response) != nil ||
		response.Network != "bitcoin" && response.Network != "mainnet" || len(response.Items) != 1 {
		return
	}
	row := response.Items[0]
	if row.Hash != p.Owner || !row.Standard || row.Status != "found_overlay" && row.Status != "found_base" {
		return
	}
	if address, hash := addressScript(row.Address); hash == p.Owner {
		p.BTCAddress = &address
	}
}
