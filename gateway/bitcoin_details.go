package main

import (
	"context"
	"encoding/json"
	"regexp"
	"strconv"
	"strings"
	"time"
)

type bitcoinBody struct {
	Hash          string   `json:"hash"`
	Previous      string   `json:"previousblockhash"`
	Time          uint32   `json:"time"`
	Transactions  uint32   `json:"nTx"`
	Confirmations int64    `json:"confirmations"`
	Height        *uint32  `json:"height"`
	Size          uint32   `json:"size"`
	Weight        uint32   `json:"weight"`
	IDs           []string `json:"tx"`
	totalFee      *uint64
}

func (b *bitcoinBrowser) checkedHeader(ctx context.Context, hash string, info *bitcoinInfo) (*bitcoinHeader, error) {
	head, err := b.header(ctx, hash)
	if err != nil {
		return nil, err
	}
	if head.Height > info.Height || head.Confirmations != int64(info.Height-head.Height)+1 {
		return nil, changed()
	}
	if info.Oldest != nil && head.Height < *info.Oldest {
		return nil, &publicFailure{503, "BITCOIN_PRUNED"}
	}
	return head, nil
}

// Missing undo data or a restricted account must not turn a missing fee into zero.
func (b *bitcoinBrowser) blockFee(ctx context.Context, head *bitcoinHeader) (*uint64, error) {
	var stats struct {
		Hash   string  `json:"blockhash"`
		Height *uint32 `json:"height"`
		Count  uint32  `json:"txs"`
		Total  *uint64 `json:"totalfee"`
	}
	probe, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	if err := b.call(probe, "getblockstats", []any{head.Hash, []string{"blockhash", "height", "txs", "totalfee"}}, &stats); err != nil {
		return nil, nil
	}
	if stats.Hash != head.Hash || stats.Height == nil || *stats.Height != head.Height {
		return nil, changed()
	}
	if stats.Count != head.Transactions || stats.Total == nil || *stats.Total > maxSats {
		return nil, invalidResponse()
	}
	return stats.Total, nil
}

func (b *bitcoinBrowser) blockBody(ctx context.Context, head *bitcoinHeader) (*bitcoinBody, error) {
	b.mu.Lock()
	cached := b.body
	hit := cached != nil && cached.Hash == head.Hash && time.Now().Before(b.until)
	b.mu.Unlock()
	if hit {
		if *cached.Height != head.Height || cached.Time != head.Time || cached.Previous != head.Previous || len(cached.IDs) != int(head.Transactions) {
			return nil, changed()
		}
		return cached, nil
	}
	var body bitcoinBody
	if err := b.call(ctx, "getblock", []any{head.Hash, 1}, &body); err != nil {
		return nil, err
	}
	if body.Confirmations != head.Confirmations {
		return nil, changed()
	}
	if body.Hash != head.Hash || body.Height == nil || *body.Height != head.Height ||
		body.Transactions != head.Transactions || body.Time != head.Time || body.Previous != head.Previous ||
		body.Size == 0 || body.Size > body.Weight || body.Weight > 4000000 || body.Weight > body.Size*4 ||
		len(body.IDs) != int(head.Transactions) {
		return nil, invalidResponse()
	}
	seen := make(map[string]bool, len(body.IDs))
	for _, id := range body.IDs {
		if !digestText.MatchString(id) || seen[id] {
			return nil, invalidResponse()
		}
		seen[id] = true
	}
	fee, err := b.blockFee(ctx, head)
	if err != nil {
		return nil, err
	}
	body.totalFee = fee
	b.mu.Lock()
	body.Confirmations = 0 // Never reuse a historical confirmation count.
	b.body, b.until = &body, time.Now().Add(30*time.Second)
	b.mu.Unlock()
	return &body, nil
}

func (b *bitcoinBrowser) blockPage(ctx context.Context, q bitcoinQuery, info *bitcoinInfo, out map[string]any) error {
	hash := q.ref
	byHeight := !digestText.MatchString(q.ref)
	if byHeight {
		if q.height > info.Height {
			return &publicFailure{404, "BLOCK_NOT_FOUND"}
		}
		var err error
		hash, err = b.hash(ctx, q.height)
		if err != nil {
			return err
		}
	}
	head, err := b.checkedHeader(ctx, hash, info)
	if err != nil {
		return err
	}
	if byHeight && head.Height != q.height {
		return changed()
	}
	if q.offset >= head.Transactions {
		return &publicFailure{400, "INVALID_QUERY"}
	}
	body, err := b.blockBody(ctx, head)
	if err != nil {
		return err
	}
	end := min(q.offset+bitcoinPage, head.Transactions)
	out["header"], out["size"], out["weight"] = head, body.Size, body.Weight
	out["offset"], out["txids"] = q.offset, body.IDs[q.offset:end]
	if body.totalFee != nil {
		out["total_fee_sats"] = strconv.FormatUint(*body.totalFee, 10)
	}
	if end < head.Transactions {
		out["next_cursor"] = hash + "." + strconv.Itoa(int(end))
	}
	return b.match(ctx, head.Height, hash)
}

const maxSats = 21000000 * 100000000

// Core emits decimal JSON numbers. Never round a BTC amount through float64.
func satoshis(raw json.RawMessage) (uint64, error) {
	whole, fraction, point := strings.Cut(string(raw), ".")
	if len(whole) > 8 || !decimalText.MatchString(whole) || len(fraction) > 8 || point && fraction == "" {
		return 0, invalidResponse()
	}
	n, err := strconv.ParseUint(whole+fraction+strings.Repeat("0", 8-len(fraction)), 10, 64)
	if err != nil || n > maxSats {
		return 0, invalidResponse()
	}
	return n, nil
}

type bitcoinOutput struct {
	Index  *uint32         `json:"n"`
	Value  json.RawMessage `json:"value"`
	Script struct {
		Type    string `json:"type"`
		Address string `json:"address"`
	} `json:"scriptPubKey"`
}

type bitcoinTransaction struct {
	ID            string          `json:"txid"`
	Block         string          `json:"blockhash"`
	Active        *bool           `json:"in_active_chain"`
	Confirmations int64           `json:"confirmations"`
	Size          uint32          `json:"size"`
	VSize         uint32          `json:"vsize"`
	Weight        uint32          `json:"weight"`
	Fee           json.RawMessage `json:"fee"`
	Inputs        []struct {
		Coinbase *string        `json:"coinbase"`
		ID       string         `json:"txid"`
		Index    *uint32        `json:"vout"`
		Prev     *bitcoinOutput `json:"prevout"`
	} `json:"vin"`
	Outputs []bitcoinOutput `json:"vout"`
}

var btcAddress = regexp.MustCompile(`^(?:[13][1-9A-HJ-NP-Za-km-z]{24,34}|bc1[0-9a-z]{8,87})$`)
var scriptName = regexp.MustCompile(`^[a-z][a-z0-9_]{0,39}$`)

func (o bitcoinOutput) project() (map[string]any, uint64, error) {
	value, err := satoshis(o.Value)
	if err != nil || !scriptName.MatchString(o.Script.Type) || o.Script.Address != "" && !btcAddress.MatchString(o.Script.Address) {
		return nil, 0, invalidResponse()
	}
	row := map[string]any{"value_sats": strconv.FormatUint(value, 10), "type": o.Script.Type}
	if o.Script.Address != "" {
		row["address"] = o.Script.Address
	}
	return row, value, nil
}

func (tx *bitcoinTransaction) project(offset int, out map[string]any) error {
	total := max(len(tx.Inputs), len(tx.Outputs))
	if len(tx.Inputs) == 0 || len(tx.Outputs) == 0 || total > 100000 ||
		tx.Size == 0 || tx.Size > tx.Weight || tx.Weight > 4000000 || tx.VSize != (tx.Weight+3)/4 || tx.VSize > tx.Size {
		return invalidResponse()
	}
	if offset >= total {
		return &publicFailure{400, "INVALID_QUERY"}
	}
	// Page inputs and outputs in parallel. Compute totals over the whole transaction.
	end := offset + bitcoinPage
	inputs, outputs := []any{}, []any{}
	var spent, paid uint64
	coinbase := tx.Inputs[0].Coinbase != nil
	known := !coinbase
	seen := make(map[string]bool, len(tx.Inputs))
	for i, v := range tx.Inputs {
		row := map[string]any{"index": i}
		if v.Coinbase != nil {
			if len(tx.Inputs) != 1 || v.Index != nil || v.ID != "" || v.Prev != nil || *v.Coinbase == "" {
				return invalidResponse()
			}
			row["coinbase"] = true
		} else {
			if v.Index == nil || !digestText.MatchString(v.ID) {
				return invalidResponse()
			}
			key := v.ID + ":" + strconv.FormatUint(uint64(*v.Index), 10)
			if seen[key] {
				return invalidResponse()
			}
			seen[key] = true
			row["txid"], row["vout"] = v.ID, *v.Index
			if v.Prev != nil {
				prev, n, err := v.Prev.project()
				if err != nil || n > maxSats-spent {
					return invalidResponse()
				}
				spent += n
				row["prevout"] = prev
			} else {
				known = false
			}
		}
		if i >= offset && i < end {
			inputs = append(inputs, row)
		}
	}
	for i, v := range tx.Outputs {
		row, n, err := v.project()
		if err != nil || n > maxSats-paid || v.Index == nil || int(*v.Index) != i {
			return invalidResponse()
		}
		paid += n
		if i >= offset && i < end {
			row["index"] = i
			outputs = append(outputs, row)
		}
	}
	if known {
		if spent < paid {
			return invalidResponse()
		}
		if len(tx.Fee) > 0 {
			fee, err := satoshis(tx.Fee)
			if err != nil || fee != spent-paid {
				return invalidResponse()
			}
		}
		out["fee_sats"] = strconv.FormatUint(spent-paid, 10)
	}
	out["txid"], out["size"], out["vsize"], out["weight"] = tx.ID, tx.Size, tx.VSize, tx.Weight
	out["output_sats"], out["coinbase"] = strconv.FormatUint(paid, 10), coinbase
	out["offset"], out["input_count"], out["output_count"] = offset, len(tx.Inputs), len(tx.Outputs)
	out["inputs"], out["outputs"] = inputs, outputs
	if end < total {
		out["next_cursor"] = tx.Block + "." + tx.ID + "." + strconv.Itoa(end)
	}
	return nil
}

func (b *bitcoinBrowser) transactionPage(ctx context.Context, q bitcoinQuery, info *bitcoinInfo, out map[string]any) error {
	params := []any{q.ref, 2}
	var head *bitcoinHeader
	var err error
	if q.block != "" {
		head, err = b.checkedHeader(ctx, q.block, info)
		if err != nil {
			return err
		}
		params = append(params, q.block)
	} else if b.indexStatus(ctx, info.Height) != "ready" {
		return &publicFailure{503, "BITCOIN_TXINDEX_REQUIRED"}
	}
	var tx bitcoinTransaction
	if err = b.call(ctx, "getrawtransaction", params, &tx); err != nil {
		return err
	}
	if tx.ID != q.ref {
		return invalidResponse()
	}
	if q.block != "" && (tx.Block != q.block || tx.Active == nil || !*tx.Active) {
		return changed()
	}
	if tx.Block == "" && tx.Confirmations == 0 {
		return &publicFailure{409, "BITCOIN_UNCONFIRMED"}
	}
	if !digestText.MatchString(tx.Block) {
		return invalidResponse()
	}
	if head == nil {
		head, err = b.checkedHeader(ctx, tx.Block, info)
		if err != nil {
			return err
		}
	}
	if tx.Confirmations != head.Confirmations || tx.Active != nil && !*tx.Active {
		return changed()
	}
	out["header"] = head
	if err = tx.project(int(q.offset), out); err != nil {
		return err
	}
	return b.match(ctx, head.Height, head.Hash)
}
