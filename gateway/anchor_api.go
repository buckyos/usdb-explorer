package main

import (
	"context"
	"database/sql"
	"errors"
	"net/url"
	"strconv"
	"strings"
)

func anchorRequest(resource string, q url.Values) (string, string, bool, error) {
	parts := strings.Split(resource, "/")
	if len(parts) != 3 {
		return "", "", false, nil
	}
	bad := &publicFailure{400, "INVALID_QUERY"}
	if parts[0] == "bitcoin" && parts[1] == "blocks" {
		ref := parts[2]
		if _, err := strconv.ParseUint(ref, 10, 32); !digestText.MatchString(ref) && (err != nil || !decimalText.MatchString(ref)) {
			return "", "", true, bad
		}
		if len(q) > 0 {
			end, before, ok := strings.Cut(q.Get("cursor"), ".")
			if len(q) != 1 || !digestText.MatchString(ref) || !ok || !chainHash.MatchString(end) || !decimalText.MatchString(before) || len(before) > 19 {
				return "", "", true, bad
			}
		}
		return "bitcoin", ref, true, nil
	}
	if parts[0] == "passes" && parts[2] == "history" {
		page := q.Get("cursor")
		if !validPassID(parts[1]) || q.Get("height") == "" || q.Get("state") == "" || page != "" && (!decimalText.MatchString(page) || len(page) > 5) {
			return "", "", true, bad
		}
		return "history", parts[1], true, nil
	}
	return "", "", false, nil
}

func (g *gateway) anchorRead(ctx context.Context, kind, ref string, q url.Values) (any, error) {
	if g.anchors == nil {
		return nil, &publicFailure{503, "ANCHOR_INDEX_DISABLED"}
	}
	if kind == "history" {
		return g.events(ctx, ref, q)
	}
	return g.reverse(ctx, ref, q.Get("cursor"))
}

type anchorResult struct {
	Schema   string         `json:"schema_version"`
	Height   uint32         `json:"btc_height"`
	Hash     string         `json:"bitcoin_hash"`
	Coverage anchorCoverage `json:"coverage"`
	Header   *bitcoinHeader `json:"header,omitempty"`
	Count    uint64         `json:"references,string"`
	First    *uint64        `json:"first,string"`
	Last     *uint64        `json:"last,string"`
	Items    []anchorBlock  `json:"items"`
	Next     string         `json:"next_cursor,omitempty"`
}

func (g *gateway) reverse(ctx context.Context, ref, cursor string) (any, error) {
	a := g.anchors
	summary := a.snapshot()
	if summary.Coverage == nil {
		return nil, &publicFailure{503, "ANCHOR_INDEX_NOT_READY"}
	}
	result := anchorResult{Schema: publicSchema, Coverage: *summary.Coverage, Items: []anchorBlock{}}
	height, hash := uint32(0), ""
	if digestText.MatchString(ref) {
		hash = ref
	} else {
		n, _ := strconv.ParseUint(ref, 10, 32)
		height = uint32(n)
	}
	// A configured Core is authoritative for BTC membership. Never silently
	// downgrade to a height-only association when it cannot confirm a block.
	if a.core != nil {
		tip, err := a.core.tip(ctx)
		if err != nil {
			return nil, err
		}
		if hash == "" {
			if height > tip.Height {
				return nil, &publicFailure{404, "BLOCK_NOT_FOUND"}
			}
			hash, err = a.core.hash(ctx, height)
			if err != nil {
				return nil, err
			}
		}
		header, err := a.core.header(ctx, hash)
		if err != nil {
			return nil, err
		}
		if (!digestText.MatchString(ref) && header.Height != height) || header.Height > tip.Height ||
			header.Confirmations != int64(tip.Height-header.Height)+1 {
			return nil, changed()
		}
		result.Header = header
		height = header.Height
	} else if hash != "" {
		if err := a.db.QueryRowContext(ctx, "SELECT btc FROM bindings WHERE hash=? AND verified=1", hash).Scan(&height); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return nil, &publicFailure{404, "ANCHOR_NOT_FOUND"}
			}
			return nil, err
		}
	}
	// Read all aggregates within the same SQLite snapshot. Do not hold that
	// snapshot open over a network call. Continuations bind the original checkpoint.
	binding, err := a.page(ctx, &result, height, cursor)
	if err != nil {
		return nil, err
	}
	if binding != nil {
		ready, err := g.indexerReady(ctx)
		if err != nil {
			return nil, err
		}
		if !ready.QueryReady || ready.Height == nil || height > *ready.Height {
			return nil, &publicFailure{503, "INDEXER_NOT_READY"}
		}
		actual, err := a.resolve(ctx, g, *binding)
		if err != nil {
			return nil, err
		}
		if hash != "" && hash != actual {
			return nil, changed()
		}
		hash = actual
	} else if hash == "" {
		return nil, &publicFailure{404, "ANCHOR_NOT_FOUND"}
	}
	result.Height, result.Hash = height, hash
	canonical, err := g.canonical(ctx, quantity(result.Coverage.Through))
	if err != nil {
		return nil, err
	}
	if canonical.Hash != result.Coverage.Hash {
		return nil, changed()
	}
	return result, nil
}

func (a *anchorIndex) page(ctx context.Context, out *anchorResult, height uint32, cursor string) (*anchorBlock, error) {
	tx, err := a.db.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	end := out.Coverage.Hash
	var before uint64
	if cursor != "" {
		var raw string
		end, raw, _ = strings.Cut(cursor, ".")
		before, err = strconv.ParseUint(raw, 10, 63)
		if err != nil || before == 0 {
			return nil, &publicFailure{400, "INVALID_QUERY"}
		}
	}
	if out.Coverage.Through == 0 {
		if cursor != "" {
			return nil, changed()
		}
		return nil, nil
	}
	var limit uint64
	if err = tx.QueryRowContext(ctx, "SELECT n FROM blocks WHERE hash=?", end).Scan(&limit); err != nil {
		if !errors.Is(err, sql.ErrNoRows) {
			return nil, err
		}
		return nil, changed()
	}
	if limit > out.Coverage.Through || before > limit {
		return nil, changed()
	}
	out.Coverage.Through, out.Coverage.Hash = limit, end
	if err = tx.QueryRowContext(ctx, "SELECT count(*), min(n), max(n) FROM blocks WHERE btc=? AND n<=?", height, limit).Scan(&out.Count, &out.First, &out.Last); err != nil {
		return nil, err
	}
	if before != 0 && (out.Count == 0 || before <= *out.First || before > *out.Last) {
		return nil, changed()
	}
	if out.Count == 0 {
		return nil, nil
	}
	upper := *out.Last
	if before != 0 {
		upper = before - 1
	}
	rows, err := tx.QueryContext(ctx, "SELECT "+columns+" FROM blocks WHERE btc=? AND n<=? ORDER BY n DESC LIMIT ?", height, upper, anchorPageSize)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		b, e := scanAnchor(rows)
		if e != nil {
			return nil, e
		}
		if b.Number != upper || b.Number < *out.First || b.Number-*out.First != uint64(b.Age) {
			return nil, invalidResponse()
		}
		if n := len(out.Items); n > 0 && !out.Items[n-1].follows(b) {
			return nil, invalidResponse()
		}
		out.Items = append(out.Items, b)
		upper--
	}
	if err = rows.Err(); err != nil {
		return nil, err
	}
	if len(out.Items) == 0 || *out.Last-*out.First+1 != out.Count {
		return nil, invalidResponse()
	}
	if upper >= *out.First {
		out.Next = end + "." + strconv.FormatUint(upper+1, 10)
	}
	return &out.Items[0], nil
}

type passEvent struct {
	ID          int64  `json:"event_id"`
	Inscription string `json:"inscription_id"`
	Height      uint32 `json:"block_height"`
	Type        string `json:"event_type"`
	State       string `json:"state"`
}

// get_pass_history has no expected_state parameter. Bracket the bounded read
// with identical historical references and the Indexer's durable reorg epoch.
func (g *gateway) events(ctx context.Context, id string, q url.Values) (any, error) {
	n, _ := strconv.ParseUint(q.Get("height"), 10, 32)
	h := uint32(n)
	state := q.Get("state")
	page, _ := strconv.ParseUint(q.Get("cursor"), 10, 32)
	ready, err := g.indexerReady(ctx)
	if err != nil {
		return nil, err
	}
	if !ready.QueryReady || ready.Height == nil || h > *ready.Height || ready.Epoch == nil {
		return nil, &publicFailure{503, "INDEXER_NOT_READY"}
	}
	first, err := g.historical(ctx, h, "", state)
	if err != nil {
		return nil, err
	}
	params := map[string]any{"inscription_id": id, "from_height": g.catalog.BTCOrigin, "to_height": h, "order": "desc", "page": page, "page_size": anchorPageSize}
	var data struct {
		Height uint32      `json:"resolved_height"`
		Total  *uint64     `json:"total"`
		Items  []passEvent `json:"items"`
	}
	if err = g.indexer.rpcValue(ctx, "get_pass_history", []any{params}, &data); err != nil {
		return nil, err
	}
	start := page * anchorPageSize
	if data.Height != h || data.Total == nil || data.Items == nil || start > *data.Total || uint64(len(data.Items)) != min(anchorPageSize, *data.Total-start) {
		return nil, invalidResponse()
	}
	events := make([]map[string]any, 0, len(data.Items))
	for i, item := range data.Items {
		if item.ID <= 0 || item.Inscription != id || item.Height < g.catalog.BTCOrigin || item.Height > h {
			return nil, invalidResponse()
		}
		if i > 0 {
			prev := data.Items[i-1]
			if item.Height > prev.Height || item.Height == prev.Height && item.ID >= prev.ID {
				return nil, invalidResponse()
			}
		}
		switch item.Type {
		case "mint", "invalid_mint", "owner_transfer", "state_update", "satpoint_update":
		default:
			return nil, invalidResponse()
		}
		switch item.State {
		case "active", "dormant", "invalid", "consumed", "burned":
		default:
			return nil, invalidResponse()
		}
		events = append(events, map[string]any{"event_id": strconv.FormatInt(item.ID, 10), "block_height": item.Height, "event_type": item.Type, "state": item.State})
	}
	second, err := g.historical(ctx, h, first.Snapshot.ID, state)
	if err != nil {
		return nil, err
	}
	after, err := g.indexerReady(ctx)
	if err != nil {
		return nil, err
	}
	if !after.QueryReady || after.Height == nil || *after.Height < h || after.Epoch == nil || *ready.Epoch != *after.Epoch || second.Snapshot.Hash != first.Snapshot.Hash {
		return nil, changed()
	}
	if g.anchors.core != nil {
		if _, err = g.anchors.core.tip(ctx); err != nil {
			return nil, err
		}
		if err = g.anchors.core.match(ctx, h, first.Snapshot.Hash); err != nil {
			return nil, err
		}
	}
	result := map[string]any{"schema_version": publicSchema, "pass_id": id, "btc_height": h, "system_state_id": state,
		"bitcoin_hash": first.Snapshot.Hash, "snapshot_id": first.Snapshot.ID, "total": strconv.FormatUint(*data.Total, 10), "items": events}
	if start+uint64(len(events)) < *data.Total && page < 99999 {
		result["next_cursor"] = strconv.FormatUint(page+1, 10)
	}
	return result, nil
}
