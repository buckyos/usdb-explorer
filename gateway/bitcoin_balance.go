package main

import (
	"context"
	"strconv"
)

type balanceHead struct {
	Service      string  `json:"service"`
	Ready        bool    `json:"query_ready"`
	Height       *uint32 `json:"stable_height"`
	Hash         string  `json:"stable_block_hash"`
	Commit       string  `json:"latest_block_commit"`
	BalanceFloor *uint32 `json:"balance_query_floor"`
	HistoryFloor *uint32 `json:"history_query_floor"`
}

type balancePin struct {
	Height uint32 `json:"block_height"`
	Hash   string `json:"btc_block_hash"`
	Commit string `json:"block_commit"`
}

func (bh *gateway) balancePin(ctx context.Context, h uint32, commit string) (balancePin, error) {
	var pin balancePin
	if err := bh.rpcValue(ctx, "get_block_commit", []any{h}, &pin); err != nil {
		return pin, err
	}
	if pin.Height != h || pin.Commit != commit || !digestText.MatchString(pin.Hash) {
		return pin, changed()
	}
	return pin, nil
}

func (bh *gateway) point(ctx context.Context, script string, h uint32) (uint64, error) {
	var rows []struct {
		Height  *uint32 `json:"block_height"`
		Balance *uint64 `json:"balance"`
	}
	params := map[string]any{"script_hash": script, "block_height": h}
	if err := bh.rpcValue(ctx, "get_address_balance", []any{params}, &rows); err != nil {
		return 0, err
	}
	// An unchanged address may have its last record well below the requested height.
	if len(rows) != 1 || rows[0].Height == nil || *rows[0].Height > h || rows[0].Balance == nil || *rows[0].Balance > maxSats {
		return 0, invalidResponse()
	}
	return *rows[0].Balance, nil
}

func (bh *gateway) addressBalance(ctx context.Context, q addressQuery, data map[string]any) error {
	var network string
	if err := bh.rpcValue(ctx, "get_network_type", []any{}, &network); err != nil {
		return err
	}
	if network != "bitcoin" && network != "mainnet" {
		return &publicFailure{503, "BITCOIN_NETWORK_MISMATCH"}
	}
	var head balanceHead
	if err := bh.rpcValue(ctx, "get_readiness", []any{}, &head); err != nil {
		return err
	}
	if head.Service != "balance-history" {
		return invalidResponse()
	}
	if !head.Ready || head.Height == nil {
		return &publicFailure{503, "BALANCE_NOT_READY"}
	}
	if head.BalanceFloor == nil || head.HistoryFloor == nil || !digestText.MatchString(head.Hash) || !digestText.MatchString(head.Commit) {
		return invalidResponse()
	}
	h, pin := *head.Height, head.Commit
	if q.kind == "history" {
		h, pin = q.height, q.pin
		if h > *head.Height || h == ^uint32(0) {
			return changed()
		}
	}
	if h < *head.BalanceFloor || q.kind == "history" && h < *head.HistoryFloor {
		return &publicFailure{503, "BALANCE_PRUNED"}
	}
	first, err := bh.balancePin(ctx, h, pin)
	if err != nil {
		return err
	}
	if h == *head.Height && (first.Hash != head.Hash || pin != head.Commit) {
		return changed()
	}
	balance, err := bh.point(ctx, q.script, h)
	if err != nil {
		return err
	}
	data["btc_height"], data["bitcoin_hash"], data["commit"] = h, first.Hash, pin
	data["balance_floor"], data["history_floor"], data["balance_sat"] = *head.BalanceFloor, *head.HistoryFloor, strconv.FormatUint(balance, 10)
	if q.kind == "history" {
		if err = bh.balanceBuckets(ctx, q, *head.HistoryFloor, balance, data); err != nil {
			return err
		}
	}
	end, err := bh.balancePin(ctx, h, pin)
	if err != nil {
		return err
	}
	if first != end {
		return changed()
	}
	return nil
}

type bucketRange struct {
	Start *uint32 `json:"bucket_start"`
	End   *uint32 `json:"bucket_end"`
	Net   *int64  `json:"net_delta"`
	Count *uint32 `json:"change_count"`
}

func (b bucketRange) valid(start, end uint32) bool {
	return b.Start != nil && *b.Start == start && b.End != nil && *b.End == end && b.Count != nil && *b.Count <= end-start && b.Net != nil
}

func (bh *gateway) balanceBuckets(ctx context.Context, q addressQuery, floor uint32, last uint64, data map[string]any) error {
	end := q.height + 1
	start := max(end-min(end, q.window), floor)
	size := q.window / 24
	params := []any{map[string]any{"script_hash": q.script, "block_range": map[string]any{"start": start, "end": end}, "bucket_size": size}}
	var points []struct {
		bucketRange
		Balance *uint64 `json:"balance"`
	}
	var flows []struct {
		bucketRange
		In  *uint64 `json:"inflow"`
		Out *uint64 `json:"outflow"`
	}
	if err := bh.rpcValue(ctx, "get_address_balance_timeseries", params, &points); err != nil {
		return err
	}
	if err := bh.rpcValue(ctx, "get_address_flow_buckets", params, &flows); err != nil {
		return err
	}
	if len(points) != int((end-start+size-1)/size) || len(flows) != len(points) {
		return invalidResponse()
	}
	rows := make([]map[string]any, 0, len(points))
	var prev uint64
	for i, p := range points {
		f := flows[i]
		left := start + uint32(i)*size
		right := left + min(size, end-left)
		if !p.valid(left, right) || !f.valid(left, right) || *p.Count != *f.Count || *p.Net != *f.Net ||
			f.In == nil || f.Out == nil || p.Balance == nil || *p.Balance > maxSats ||
			*f.In > uint64(*f.Count)*maxSats || *f.Out > uint64(*f.Count)*maxSats || int64(*f.In)-int64(*f.Out) != *p.Net {
			return invalidResponse()
		}
		initial := int64(*p.Balance) - *p.Net
		if initial < 0 || initial > maxSats || i > 0 && uint64(initial) != prev {
			return invalidResponse()
		}
		prev = *p.Balance
		rows = append(rows, map[string]any{"start": left, "end": right, "balance_sat": strconv.FormatUint(prev, 10),
			"in_sat": strconv.FormatUint(*f.In, 10), "out_sat": strconv.FormatUint(*f.Out, 10), "changes": *p.Count})
	}
	if prev != last {
		return changed()
	}
	data["window"], data["buckets"] = q.window, rows
	return nil
}
