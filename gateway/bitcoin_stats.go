package main

import (
	"context"
	"encoding/json"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Keep a single aggregate snapshot per Gateway. Never cache pending transaction
// identifiers or return a snapshot for a different tip.
type bitcoinStatsCache struct {
	mu     sync.Mutex
	height uint32
	hash   string
	until  time.Time
	sample map[string]any
}

type poolStats struct {
	Status       string  `json:"status"`
	Transactions *uint32 `json:"transactions,omitempty"`
	VBytes       *uint64 `json:"vbytes,omitempty"`
	Total        string  `json:"total_fee_sats,omitempty"`
	Minimum      string  `json:"min_sat_kvb,omitempty"`
}

type feeEstimate struct {
	Target uint32 `json:"target"`
	Blocks uint32 `json:"blocks,omitempty"`
	Rate   string `json:"sat_kvb,omitempty"`
}

type miningStats struct {
	Window     uint32 `json:"window"`
	Difficulty string `json:"difficulty,omitempty"`
	HashRate   string `json:"hashes_per_second,omitempty"`
}

// Optional calls have independent budgets. A restricted Core account or a
// warming fee estimator must not take down block and transaction browsing.
func (b *bitcoinBrowser) probe(ctx context.Context, method string, params []any, target any) bool {
	ctx, cancel := context.WithTimeout(ctx, 500*time.Millisecond)
	defer cancel()
	return b.call(ctx, method, params, target) == nil
}

func (b *bitcoinBrowser) poolStats(ctx context.Context) poolStats {
	var info struct {
		Loaded  *bool           `json:"loaded"`
		Size    *uint32         `json:"size"`
		Bytes   *uint64         `json:"bytes"`
		Fee     json.RawMessage `json:"total_fee"`
		Minimum json.RawMessage `json:"mempoolminfee"`
	}
	unknown := poolStats{Status: "unavailable"}
	if !b.probe(ctx, "getmempoolinfo", []any{}, &info) || info.Loaded == nil {
		return unknown
	}
	if !*info.Loaded {
		return poolStats{Status: "loading"}
	}
	total, err := satoshis(info.Fee)
	minimum, minErr := satoshis(info.Minimum)
	if err != nil || minErr != nil || info.Size == nil || info.Bytes == nil ||
		*info.Bytes > 1<<53-1 || *info.Bytes < uint64(*info.Size) ||
		*info.Size == 0 && (*info.Bytes != 0 || total != 0) {
		return unknown
	}
	return poolStats{Status: "ready", Transactions: info.Size, VBytes: info.Bytes,
		Total: strconv.FormatUint(total, 10), Minimum: strconv.FormatUint(minimum, 10)}
}

func (b *bitcoinBrowser) estimateFee(ctx context.Context, target uint32) feeEstimate {
	var estimate struct {
		Rate   json.RawMessage `json:"feerate"`
		Blocks uint32          `json:"blocks"`
		Errors []string        `json:"errors"`
	}
	result := feeEstimate{Target: target}
	if !b.probe(ctx, "estimatesmartfee", []any{target, "economical"}, &estimate) ||
		len(estimate.Errors) > 0 || estimate.Blocks < 2 || estimate.Blocks > 1008 {
		return result
	}
	// BTC/kvB to sat/kvB is exact. Retain the actual window returned by Core.
	if rate, err := satoshis(estimate.Rate); err == nil {
		result.Blocks, result.Rate = estimate.Blocks, strconv.FormatUint(rate, 10)
	}
	return result
}

// Core provides approximate floating-point statistics, sometimes in scientific
// notation. Bound the projection and keep large values out of JSON numbers.
func miningNumber(raw json.RawMessage, precision int) string {
	if len(raw) == 0 || len(raw) > 64 {
		return ""
	}
	n, err := strconv.ParseFloat(string(raw), 64)
	if err != nil || n < 1 || n >= 1e32 {
		return ""
	}
	s := strconv.FormatFloat(n, 'f', precision, 64)
	if precision != 0 {
		s = strings.TrimRight(strings.TrimRight(s, "0"), ".")
	}
	return s
}

func (b *bitcoinBrowser) networkStats(ctx context.Context, info *bitcoinInfo, out map[string]any) (map[string]any, error) {
	c := &b.stats
	c.mu.Lock()
	defer c.mu.Unlock()
	if ctx.Err() != nil {
		return nil, &publicFailure{503, "BITCOIN_UNAVAILABLE"}
	}
	if c.sample != nil && c.height == info.Height && c.hash == info.Hash && time.Now().Before(c.until) {
		// verifyTip ran before taking the lock. Check again after a potential wait.
		if err := b.match(ctx, info.Height, info.Hash); err != nil {
			return nil, err
		}
		return c.sample, nil
	}
	now := time.Now()
	out["updated_at"] = now.UTC().Format(time.RFC3339)
	out["bitcoin_stats_version"] = 1
	out["mempool"] = b.poolStats(ctx)
	fees := make([]feeEstimate, 0, 3)
	for _, target := range []uint32{2, 6, 12} {
		fees = append(fees, b.estimateFee(ctx, target))
	}
	out["fees"] = fees
	mining := miningStats{Window: min(120, info.Height), Difficulty: miningNumber(info.Difficulty, 3)}
	var rate json.RawMessage
	if b.probe(ctx, "getnetworkhashps", []any{mining.Window, info.Height}, &rate) {
		mining.HashRate = miningNumber(rate, 0)
	}
	out["mining"] = mining
	if err := b.match(ctx, info.Height, info.Hash); err != nil {
		return nil, err
	}
	c.height, c.hash, c.sample, c.until = info.Height, info.Hash, out, now.Add(30*time.Second)
	return out, nil
}
