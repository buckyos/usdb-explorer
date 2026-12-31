package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
)

const (
	esploraChainPage    = 25
	esploraMempoolLimit = 50
	esploraUTXOLimit    = 1000
	esploraNestedLimit  = 100000
)

type esploraSource struct {
	rpc      *gateway
	slots    chan struct{}
	features map[string]bool
}

func newEsplora(base, features string) (*esploraSource, error) {
	invalid := errors.New("invalid Esplora base or capabilities")
	rpc, err := newGateway(strings.TrimSuffix(base, "/"), "", "")
	if err != nil {
		return nil, invalid
	}
	u, err := url.Parse(rpc.upstream)
	if err != nil || u.Hostname() == "" || strings.ContainsAny(base, "?#") || u.RawPath != "" {
		return nil, invalid
	}
	relay := rpc.upstream == "http://rpc-relay:8080/esplora"
	local := u.Hostname() == "127.0.0.1" || u.Hostname() == "localhost" || u.Hostname() == "::1"
	if !relay && ((u.Scheme != "https" && !local) || (u.Path != "" && u.Path != "/api")) {
		return nil, invalid
	}
	s := &esploraSource{rpc, make(chan struct{}, 2), map[string]bool{}}
	for _, kind := range strings.Split(features, ",") {
		if s.features[kind] || (kind != "transactions" && kind != "utxos" && kind != "mempool") {
			return nil, invalid
		}
		s.features[kind] = true
	}
	return s, nil
}

func (s *esploraSource) enabled(kind string) bool { return s != nil && s.features[kind] }

// Only fixed routes and validated identifiers reach this private client.
func (s *esploraSource) get(ctx context.Context, path string, limit int64) ([]byte, error) {
	unavailable := &publicFailure{503, "ADDRESS_INDEX_UNAVAILABLE"}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, s.rpc.upstream+path, nil)
	if err != nil {
		return nil, unavailable
	}
	res, err := s.rpc.client.Do(req)
	if err != nil {
		return nil, unavailable
	}
	defer res.Body.Close()
	switch res.StatusCode {
	case 200:
	case 404, 405, 501:
		return nil, &publicFailure{503, "ADDRESS_INDEX_UNSUPPORTED"}
	case 429:
		return nil, &publicFailure{429, "RATE_LIMITED"}
	default:
		return nil, unavailable
	}
	raw, err := io.ReadAll(io.LimitReader(res.Body, limit+1))
	if err != nil {
		return nil, unavailable
	}
	if int64(len(raw)) > limit {
		return nil, &publicFailure{502, "ADDRESS_INDEX_LIMIT"}
	}
	return raw, nil
}

func (s *esploraSource) hash(ctx context.Context, path string) (string, error) {
	raw, err := s.get(ctx, path, 128)
	if err != nil {
		return "", err
	}
	hash := strings.TrimSpace(string(raw))
	if !digestText.MatchString(hash) {
		return "", invalidResponse()
	}
	return hash, nil
}

type activityView struct {
	height   uint32
	tip      string
	byHeight map[uint32]string
	byHash   map[string]uint32
}

func (s *esploraSource) view(ctx context.Context) (*activityView, error) {
	genesis, err := s.hash(ctx, "/block-height/0")
	if err != nil {
		return nil, err
	}
	if genesis != bitcoinGenesis {
		return nil, &publicFailure{409, "BITCOIN_NETWORK_MISMATCH"}
	}
	raw, err := s.get(ctx, "/blocks/tip/height", 32)
	if err != nil {
		return nil, err
	}
	value := strings.TrimSpace(string(raw))
	height, ok := btcNumber(value)
	if !ok {
		return nil, invalidResponse()
	}
	if height == 0 {
		return nil, &publicFailure{503, "ADDRESS_INDEX_UNAVAILABLE"}
	}
	tip, err := s.hash(ctx, "/blocks/tip/hash")
	if err != nil {
		return nil, err
	}
	atHeight, err := s.hash(ctx, "/block-height/"+value)
	if err != nil {
		return nil, err
	}
	if atHeight != tip || tip == genesis {
		return nil, changed()
	}
	return &activityView{height, tip, map[uint32]string{0: genesis, height: tip}, map[string]uint32{genesis: 0, tip: height}}, nil
}

func (s *esploraSource) read(ctx context.Context, q addressQuery, data map[string]any) error {
	view, err := s.view(ctx)
	if err != nil {
		return err
	}
	if q.pin != "" && q.pin != view.tip {
		return changed()
	}
	path := "/address/" + q.address + "/"
	var limit int
	switch q.kind {
	case "transactions":
		limit = esploraChainPage
		path += "txs/chain"
		if q.after != "" {
			path += "/" + q.after
		}
	case "mempool":
		limit = esploraMempoolLimit
		path += "txs/mempool"
	case "utxos":
		limit = esploraUTXOLimit
		path += "utxo"
	default:
		return invalidResponse()
	}
	raw, err := s.get(ctx, path, maxResponse)
	if err != nil {
		return err
	}
	if err := strictJSONBounded(raw, limit, esploraNestedLimit); err != nil {
		if errors.Is(err, errJSONLimit) {
			return &publicFailure{502, "ADDRESS_INDEX_LIMIT"}
		}
		return invalidResponse()
	}
	data["genesis"], data["btc_height"], data["bitcoin_hash"], data["kind"] = bitcoinGenesis, view.height, view.tip, q.kind
	if q.kind == "utxos" {
		err = view.utxos(raw, data)
	} else {
		err = view.transactions(raw, q, data)
	}
	if err != nil {
		return err
	}
	after, err := s.hash(ctx, "/blocks/tip/hash")
	if err != nil {
		return err
	}
	if after != view.tip {
		return changed()
	}
	return nil
}

type esploraStatus struct {
	Confirmed *bool   `json:"confirmed"`
	Height    *uint32 `json:"block_height"`
	Hash      *string `json:"block_hash"`
	Time      *uint32 `json:"block_time"`
}

func (v *activityView) row(txid string, status esploraStatus) (map[string]any, error) {
	if !digestText.MatchString(txid) || status.Confirmed == nil {
		return nil, invalidResponse()
	}
	row := map[string]any{"txid": txid, "confirmed": *status.Confirmed}
	if !*status.Confirmed {
		if status.Height != nil || status.Hash != nil || status.Time != nil {
			return nil, invalidResponse()
		}
		return row, nil
	}
	if status.Height == nil || status.Hash == nil || !digestText.MatchString(*status.Hash) {
		return nil, invalidResponse()
	}
	h, b := *status.Height, *status.Hash
	if old, ok := v.byHeight[h]; h > v.height || ok && old != b {
		return nil, changed()
	}
	if old, ok := v.byHash[b]; ok && old != h {
		return nil, changed()
	}
	v.byHeight[h], v.byHash[b] = b, h
	row["block_height"], row["block_hash"] = h, b
	return row, nil
}

type esploraPoint struct {
	TxID string  `json:"txid"`
	Vout *uint32 `json:"vout"`
}

func (p esploraPoint) key() string {
	if !digestText.MatchString(p.TxID) || p.Vout == nil {
		return ""
	}
	return p.TxID + ":" + strconv.FormatUint(uint64(*p.Vout), 10)
}

func (v *activityView) utxos(raw []byte, data map[string]any) error {
	var items []struct {
		esploraPoint
		Status esploraStatus `json:"status"`
		Value  *uint64       `json:"value"`
	}
	if json.Unmarshal(raw, &items) != nil || items == nil {
		return invalidResponse()
	}
	rows := make([]map[string]any, 0, len(items))
	seen := map[string]bool{}
	states := map[string]string{}
	var sum uint64
	for _, u := range items {
		key := u.key()
		if key == "" || u.Value == nil || *u.Value > maxSats-sum {
			return invalidResponse()
		}
		row, err := v.row(u.TxID, u.Status)
		if err != nil {
			return err
		}
		block, _ := row["block_hash"].(string)
		if old, ok := states[u.TxID]; seen[key] || ok && old != block {
			return changed()
		}
		states[u.TxID], seen[key] = block, true
		sum += *u.Value
		row["vout"], row["value_sat"] = *u.Vout, strconv.FormatUint(*u.Value, 10)
		rows = append(rows, row)
	}
	data["items"] = rows
	return nil
}

type esploraOutput struct {
	Script  *string `json:"scriptpubkey"`
	Address *string `json:"scriptpubkey_address"`
	Value   *uint64 `json:"value"`
}

type addressAmount struct {
	total, own uint64
	matched    bool
}

func (a *addressAmount) add(o *esploraOutput, q addressQuery) bool {
	if o == nil || o.Value == nil || *o.Value > maxSats-a.total || o.Script == nil {
		return false
	}
	script, err := hex.DecodeString(*o.Script)
	if err != nil {
		return false
	}
	own := scriptDigest(script) == q.script
	if o.Address != nil && (*o.Address == q.address) != own {
		return false
	}
	if own {
		a.own += *o.Value
		a.matched = true
	}
	a.total += *o.Value
	return true
}

type esploraTransaction struct {
	TxID   string        `json:"txid"`
	Status esploraStatus `json:"status"`
	Fee    *uint64       `json:"fee"`
	Vin    []struct {
		esploraPoint
		Coinbase *bool          `json:"is_coinbase"`
		Prevout  *esploraOutput `json:"prevout"`
	} `json:"vin"`
	Vout []esploraOutput `json:"vout"`
}

func (v *activityView) transactions(raw []byte, q addressQuery, data map[string]any) error {
	var items []esploraTransaction
	chain := q.kind == "transactions"
	if json.Unmarshal(raw, &items) != nil || items == nil {
		return invalidResponse()
	}
	rows := make([]map[string]any, 0, len(items))
	seen, spent := map[string]bool{q.after: true}, map[string]bool{}
	previous := v.height
	for _, tx := range items {
		row, err := v.row(tx.TxID, tx.Status)
		if err != nil {
			return err
		}
		if seen[tx.TxID] || *tx.Status.Confirmed != chain {
			return changed()
		}
		seen[tx.TxID] = true
		if chain {
			if *tx.Status.Height > previous {
				return invalidResponse()
			}
			previous = *tx.Status.Height
		}
		if tx.Fee == nil || len(tx.Vin) == 0 || len(tx.Vout) == 0 {
			return invalidResponse()
		}
		var in, out addressAmount
		coinbase := false
		for _, input := range tx.Vin {
			if input.Coinbase == nil {
				return invalidResponse()
			}
			if *input.Coinbase {
				if !chain || len(tx.Vin) != 1 || input.Prevout != nil || *tx.Fee != 0 {
					return invalidResponse()
				}
				coinbase = true
				continue
			}
			key := input.key()
			if key == "" || input.TxID == tx.TxID || !in.add(input.Prevout, q) {
				return invalidResponse()
			}
			if spent[key] {
				return &publicFailure{409, "ADDRESS_SPEND_CONFLICT"}
			}
			spent[key] = true
		}
		for _, output := range tx.Vout {
			if !out.add(&output, q) {
				return invalidResponse()
			}
		}
		if (!in.matched && !out.matched) || !coinbase && (in.total < out.total || in.total-out.total != *tx.Fee) {
			return invalidResponse()
		}
		row["spent_sat"], row["received_sat"], row["fee_sat"] = strconv.FormatUint(in.own, 10), strconv.FormatUint(out.own, 10), strconv.FormatUint(*tx.Fee, 10)
		rows = append(rows, row)
	}
	data["items"] = rows
	if chain && len(items) == esploraChainPage {
		data["next_cursor"] = v.tip + "." + items[esploraChainPage-1].TxID
	}
	if !chain {
		data["limited"] = len(items) == esploraMempoolLimit
	}
	return nil
}
