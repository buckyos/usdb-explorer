package main

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"
)

// These methods are private to Core. They are never added to the public RPC allowlist.
var bitcoinMethods = map[string]bool{
	"getblockchaininfo": true, "getblockhash": true, "getblockheader": true,
	"getblock": true, "getrawtransaction": true, "getindexinfo": true, "getblockstats": true,
	"getmempoolinfo": true, "estimatesmartfee": true, "getnetworkhashps": true,
}

func (c *bitcoinSource) call(ctx context.Context, method string, params []any, out any) error {
	if !bitcoinMethods[method] {
		return invalidResponse()
	}
	err := c.rpc.rpcValue(ctx, method, params, out)
	var failure *publicFailure
	if errors.As(err, &failure) && failure.code == "UPSTREAM_UNAVAILABLE" {
		return &publicFailure{503, "BITCOIN_UNAVAILABLE"}
	}
	return err
}

const headerPage = 10
const bitcoinPage = 25

type bitcoinBrowser struct {
	*bitcoinSource
	slots chan struct{}
	stats bitcoinStatsCache
	mu    sync.Mutex
	// Only immutable fields are cached. Membership, tip and pruning are checked on every read.
	body  *bitcoinBody
	until time.Time
}

func newBitcoinBrowser(core *bitcoinSource) *bitcoinBrowser {
	return &bitcoinBrowser{bitcoinSource: core, slots: make(chan struct{}, 2)}
}

type bitcoinQuery struct {
	kind, ref, block, checkpoint string
	height, offset               uint32
}

func btcNumber(s string) (uint32, bool) {
	n, err := strconv.ParseUint(s, 10, 32)
	return uint32(n), err == nil && decimalText.MatchString(s)
}

func parseBitcoin(resource string, u *url.URL) (bitcoinQuery, error) {
	var q bitcoinQuery
	invalid := &publicFailure{400, "INVALID_QUERY"}
	values, err := url.ParseQuery(u.RawQuery)
	if err != nil || u.ForceQuery || len(u.RawQuery) > 256 || values.Encode() != u.RawQuery {
		return q, invalid
	}
	for name, v := range values {
		if len(v) != 1 || v[0] == "" || name != "cursor" && name != "block" {
			return q, invalid
		}
	}
	q.kind, q.ref, _ = strings.Cut(resource, "/")
	q.block = values.Get("block")
	cursor := values.Get("cursor")
	if q.block != "" && (q.kind != "transactions" || !digestText.MatchString(q.block)) {
		return q, invalid
	}
	switch q.kind {
	case "status", "stats":
		if resource != q.kind || cursor != "" {
			return q, invalid
		}
	case "blocks":
		if resource != "blocks" {
			return q, invalid
		}
		if cursor != "" {
			parts := strings.Split(cursor, ".")
			if len(parts) != 3 || !digestText.MatchString(parts[0]) {
				return q, invalid
			}
			h, ok := btcNumber(parts[1])
			offset, valid := btcNumber(parts[2])
			if !ok || !valid || offset == 0 || offset > h || offset%headerPage != 0 {
				return q, invalid
			}
			q.checkpoint, q.height, q.offset = parts[0], h, offset
		}
	case "block", "transactions":
		if !digestText.MatchString(q.ref) {
			h, ok := btcNumber(q.ref)
			if q.kind != "block" || !ok || cursor != "" {
				return q, invalid
			}
			q.height = h
		}
		if cursor != "" {
			hash, raw, _ := strings.Cut(cursor, ".")
			if q.kind == "transactions" {
				id, rest, _ := strings.Cut(raw, ".")
				if id != q.ref {
					return q, invalid
				}
				raw = rest
			}
			n, ok := btcNumber(raw)
			if !ok || n == 0 || n >= 100000 || n%bitcoinPage != 0 ||
				q.kind == "block" && hash != q.ref || q.kind == "transactions" && (hash != q.block || q.block == "") {
				return q, invalid
			}
			q.offset = n
		}
	default:
		return q, &publicFailure{404, "NOT_FOUND"}
	}
	return q, nil
}

func (g *gateway) serveBitcoin(w http.ResponseWriter, r *http.Request, resource string) {
	q, err := parseBitcoin(resource, r.URL)
	if err != nil {
		publicError(w, err)
		return
	}
	b := g.bitcoin
	if b == nil {
		publicError(w, &publicFailure{503, "BITCOIN_DISABLED"})
		return
	}
	// Keep the USDB and anchor paths available under Bitcoin load.
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	if !b.rpc.allow(ip, 4) {
		publicError(w, &publicFailure{429, "RATE_LIMITED"})
		return
	}
	select {
	case b.slots <- struct{}{}:
		defer func() { <-b.slots }()
	default:
		publicError(w, &publicFailure{503, "BUSY"})
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	if !g.catalog.valid(g) || g.catalog.BTCNetwork != "btc-mainnet" || !g.identity(ctx, false) {
		publicError(w, &publicFailure{503, "CHAIN_IDENTITY_UNAVAILABLE"})
		return
	}
	data, err := b.read(ctx, q)
	if err != nil {
		publicError(w, err)
		return
	}
	publicJSON(w, 200, data)
}

type bitcoinInfo struct {
	bitcoinTip
	Difficulty json.RawMessage `json:"difficulty"`
	Pruned     *bool           `json:"pruned"`
	Oldest     *uint32         `json:"pruneheight"`
}

func (b *bitcoinBrowser) indexStatus(ctx context.Context, height uint32) string {
	var info struct {
		Tx *struct {
			Synced *bool   `json:"synced"`
			Height *uint32 `json:"best_block_height"`
		} `json:"txindex"`
	}
	if b.call(ctx, "getindexinfo", []any{"txindex"}, &info) != nil {
		return "unavailable"
	}
	tx := info.Tx
	if tx == nil {
		return "disabled"
	}
	if tx.Synced == nil || tx.Height == nil {
		return "unavailable"
	}
	if !*tx.Synced || *tx.Height != height {
		return "syncing"
	}
	return "ready"
}

func (b *bitcoinBrowser) read(ctx context.Context, q bitcoinQuery) (map[string]any, error) {
	var info bitcoinInfo
	if err := b.call(ctx, "getblockchaininfo", []any{}, &info); err != nil {
		return nil, err
	}
	if err := b.verifyTip(ctx, &info.bitcoinTip); err != nil {
		return nil, err
	}
	if info.Pruned == nil || *info.Pruned != (info.Oldest != nil) || info.Oldest != nil && *info.Oldest > info.Height {
		return nil, invalidResponse()
	}
	data := map[string]any{"schema_version": publicSchema, "bitcoin_version": 1, "network": "btc-mainnet", "genesis": bitcoinGenesis,
		"tip": map[string]any{"height": info.Height, "hash": info.Hash}, "updated_at": time.Now().UTC().Format(time.RFC3339)}
	var err error
	switch q.kind {
	case "stats":
		return b.networkStats(ctx, &info, data)
	case "status":
		data["pruned"], data["prune_height"], data["txindex"] = *info.Pruned, info.Oldest, b.indexStatus(ctx, info.Height)
	case "blocks":
		err = b.headers(ctx, q, &info, data)
	case "block":
		err = b.blockPage(ctx, q, &info, data)
	case "transactions":
		err = b.transactionPage(ctx, q, &info, data)
	}
	if err != nil {
		return nil, err
	}
	// A new best block is harmless. A replaced checkpoint invalidates the whole response.
	if err = b.match(ctx, info.Height, info.Hash); err != nil {
		return nil, err
	}
	return data, nil
}

func (b *bitcoinBrowser) headers(ctx context.Context, q bitcoinQuery, info *bitcoinInfo, data map[string]any) error {
	if q.checkpoint == "" {
		q.height, q.checkpoint = info.Height, info.Hash
	} else {
		if q.height > info.Height {
			return changed()
		}
		if err := b.match(ctx, q.height, q.checkpoint); err != nil {
			return err
		}
	}
	start := q.height - q.offset
	hash := q.checkpoint
	if q.offset != 0 {
		var err error
		hash, err = b.hash(ctx, start)
		if err != nil {
			return err
		}
	}
	items := make([]bitcoinHeader, 0, headerPage)
	seen := make(map[string]bool, headerPage)
	for h := start; ; h-- {
		if seen[hash] {
			return invalidResponse()
		}
		seen[hash] = true
		var row bitcoinHeader
		if err := b.readHeader(ctx, hash, &row); err != nil {
			return err
		}
		if row.Height != h || row.Confirmations != int64(info.Height-h)+1 {
			return changed()
		}
		items = append(items, row)
		if h == 0 {
			break
		}
		if len(items) == headerPage {
			data["next_cursor"] = q.checkpoint + "." + strconv.FormatUint(uint64(q.height), 10) + "." + strconv.FormatUint(uint64(q.offset)+headerPage, 10)
			break
		}
		hash = row.Previous
	}
	last := items[len(items)-1]
	if q.offset != 0 {
		if err := b.match(ctx, q.height, q.checkpoint); err != nil {
			return err
		}
	}
	if err := b.match(ctx, last.Height, last.Hash); err != nil {
		return err
	}
	data["items"] = items
	return nil
}
