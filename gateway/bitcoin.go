package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"os"
	"reflect"
	"strings"
	"time"
)

// These fields are private Indexer records. None of the upstream objects are forwarded.
type anchorIdentity struct {
	Height   uint32                     `json:"local_synced_block_height"`
	Snapshot string                     `json:"upstream_snapshot_id"`
	Commit   string                     `json:"local_state_commit"`
	Registry string                     `json:"activation_registry_id"`
	Version  string                     `json:"active_version_set_id"`
	Versions map[string]json.RawMessage `json:"active_version_set"`
}

type stateReference struct {
	Height   uint32 `json:"block_height"`
	Snapshot struct {
		Height uint32 `json:"local_synced_block_height"`
		Stable uint32 `json:"balance_history_stable_height"`
		ID     string `json:"snapshot_id"`
		Hash   string `json:"stable_block_hash"`
	} `json:"snapshot_info"`
	Local  anchorIdentity `json:"local_state_commit_info"`
	System struct {
		anchorIdentity
		ID string `json:"system_state_id"`
	} `json:"system_state_info"`
}

func (g *gateway) historical(ctx context.Context, h uint32, snapshot, state string) (stateReference, error) {
	var r stateReference
	if g.indexer == nil || h < g.catalog.BTCOrigin {
		return r, &publicFailure{503, "HISTORY_UNAVAILABLE"}
	}
	expected := map[string]string{"activation_registry_id": g.catalog.Registry}
	if state != "" {
		expected["system_state_id"] = state
	}
	if snapshot != "" {
		expected["snapshot_id"] = snapshot
	}
	query := map[string]any{"block_height": h, "context": map[string]any{"requested_height": h, "expected_state": expected}}
	if err := g.indexer.rpcValue(ctx, "get_state_ref_at_height", []any{query}, &r); err != nil {
		return r, err
	}
	s, l := r.Snapshot, r.Local
	var scope map[string]string
	if r.Height != h || s.Height != h || s.Stable != h || l.Height != h ||
		!digestText.MatchString(s.ID) || !digestText.MatchString(s.Hash) ||
		!digestText.MatchString(l.Commit) || !digestText.MatchString(l.Version) ||
		!digestText.MatchString(r.System.ID) || l.Registry != g.catalog.Registry ||
		l.Snapshot != s.ID || !reflect.DeepEqual(l, r.System.anchorIdentity) ||
		json.Unmarshal(l.Versions["scope"], &scope) != nil || len(scope) != 2 ||
		scope["network_id"] != g.catalog.BTCNetwork || scope["rules_scope"] != g.catalog.RulesScope {
		return r, invalidResponse()
	}
	if state != "" && r.System.ID != state || snapshot != "" && s.ID != snapshot {
		return r, changed()
	}
	return r, nil
}

func (g *gateway) stateHash(ctx context.Context, h uint32, snapshot, state string) (string, error) {
	r, err := g.historical(ctx, h, snapshot, state)
	if err != nil {
		return "", err
	}
	return r.Snapshot.Hash, nil
}

const bitcoinGenesis = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"

type bitcoinSource struct{ rpc *gateway }
type bitcoinTip struct {
	Height  uint32 `json:"blocks"`
	Hash    string `json:"bestblockhash"`
	Chain   string `json:"chain"`
	Headers uint32 `json:"headers"`
	IBD     *bool  `json:"initialblockdownload"`
}
type bitcoinHeader struct {
	Hash          string `json:"hash"`
	Height        uint32 `json:"height"`
	Time          uint32 `json:"time"`
	Previous      string `json:"previousblockhash,omitempty"`
	Transactions  uint32 `json:"nTx"`
	Confirmations int64  `json:"confirmations"`
}

type bitcoinAuth struct {
	base        http.RoundTripper
	credentials string
}

func (auth bitcoinAuth) RoundTrip(req *http.Request) (*http.Response, error) {
	copy := req.Clone(req.Context())
	user, pass, _ := strings.Cut(auth.credentials, ":")
	copy.SetBasicAuth(user, pass)
	return auth.base.RoundTrip(copy)
}

// Use a dedicated authenticated transport. No incoming request controls the destination,
// RPC method or credentials. The credential file is mounted only in the gateway.
func newBitcoinSource(endpoint, file string) (*bitcoinSource, error) {
	bad := errors.New("invalid Bitcoin read source")
	u, err := url.Parse(endpoint)
	if err != nil || (u.Path != "" && u.Path != "/" && u.Path != "/bitcoin") || u.RawPath != "" ||
		(u.Scheme == "http" && endpoint != "http://rpc-relay:8080/bitcoin" && u.Hostname() != "127.0.0.1" && u.Hostname() != "::1" && u.Hostname() != "localhost") {
		return nil, bad
	}
	rpc, err := newGateway(endpoint, "", "")
	if err != nil {
		return nil, bad
	}
	info, err := os.Stat(file)
	if err != nil || !info.Mode().IsRegular() || info.Size() > 1024 {
		return nil, bad
	}
	raw, err := os.ReadFile(file)
	credentials := strings.TrimSuffix(string(raw), "\n")
	user, pass, ok := strings.Cut(credentials, ":")
	if err != nil || !ok || user == "" || pass == "" || strings.ContainsAny(credentials, "\r\n\x00") {
		return nil, bad
	}
	rpc.client.Transport = bitcoinAuth{rpc.client.Transport, credentials}
	rpc.client.Timeout = 4 * time.Second
	return &bitcoinSource{rpc}, nil
}

func (c *bitcoinSource) hash(ctx context.Context, h uint32) (string, error) {
	var value string
	if err := c.call(ctx, "getblockhash", []any{h}, &value); err != nil {
		return "", err
	}
	if h == 0 && value != bitcoinGenesis {
		return "", &publicFailure{409, "BITCOIN_NETWORK_MISMATCH"}
	}
	if !digestText.MatchString(value) {
		return "", invalidResponse()
	}
	return value, nil
}

func (c *bitcoinSource) match(ctx context.Context, h uint32, hash string) error {
	got, err := c.hash(ctx, h)
	if err != nil {
		return err
	}
	if got != hash {
		return changed()
	}
	return nil
}

func (c *bitcoinSource) tip(ctx context.Context) (*bitcoinTip, error) {
	var tip bitcoinTip
	if err := c.call(ctx, "getblockchaininfo", []any{}, &tip); err != nil {
		return nil, err
	}
	if err := c.verifyTip(ctx, &tip); err != nil {
		return nil, err
	}
	return &tip, nil
}

func (c *bitcoinSource) verifyTip(ctx context.Context, tip *bitcoinTip) error {
	if tip.Chain != "main" {
		return &publicFailure{409, "BITCOIN_NETWORK_MISMATCH"}
	}
	if tip.IBD == nil || *tip.IBD || tip.Headers != tip.Height || tip.Height == 0 || tip.Hash == bitcoinGenesis || !digestText.MatchString(tip.Hash) {
		return &publicFailure{503, "BITCOIN_NOT_READY"}
	}
	if err := c.match(ctx, 0, bitcoinGenesis); err != nil {
		return err
	}
	return c.match(ctx, tip.Height, tip.Hash)
}

func (c *bitcoinSource) header(ctx context.Context, hash string) (*bitcoinHeader, error) {
	var header bitcoinHeader
	if err := c.readHeader(ctx, hash, &header); err != nil {
		return nil, err
	}
	if err := c.match(ctx, header.Height, hash); err != nil {
		return nil, err
	}
	return &header, nil
}

// Header pages follow parents and recheck their checkpoint once at the end.
func (c *bitcoinSource) readHeader(ctx context.Context, hash string, header *bitcoinHeader) error {
	if err := c.call(ctx, "getblockheader", []any{hash, true}, header); err != nil {
		return err
	}
	if header.Hash != hash || header.Time == 0 || header.Transactions == 0 || header.Transactions > 100000 ||
		header.Height > 0 && (!digestText.MatchString(header.Previous) || header.Previous == hash || hash == bitcoinGenesis) ||
		header.Height == 1 && header.Previous != bitcoinGenesis ||
		header.Height == 0 && (hash != bitcoinGenesis || header.Previous != "") {
		return invalidResponse()
	}
	if header.Confirmations <= 0 {
		return changed()
	}
	return nil
}
