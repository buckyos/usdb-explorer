package main

import (
	"context"
	"database/sql"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log"
	"math"
	"strconv"
	"strings"
	"sync"
	"time"

	_ "modernc.org/sqlite"
)

// The frozen testnet-v1 activation starts at genesis. Only mined blocks carry UIP-0007.
const (
	anchorBatch    = 64
	anchorMaxAge   = 6650
	anchorPageSize = 25
)

type anchorBlock struct {
	Number   uint64 `json:"height,string"`
	Hash     string `json:"hash"`
	Parent   string `json:"parent_hash"`
	BTC      uint32 `json:"btc_height"`
	Age      uint32 `json:"age"`
	Snapshot string `json:"snapshot_id"`
	State    string `json:"system_state_id"`
	Pass     string `json:"pass_id"`
}

func (b *anchorBlock) decode(extra string, origin uint32) error {
	if len(extra) != 224 || !strings.HasPrefix(extra, "0x") {
		return invalidResponse()
	}
	raw, err := hex.DecodeString(extra[2:])
	if err != nil || raw[0] != 1 || binary.BigEndian.Uint16(raw[1:3]) != 1 {
		return invalidResponse()
	}
	b.BTC = binary.BigEndian.Uint32(raw[3:7])
	b.Age = binary.BigEndian.Uint32(raw[7:11])
	b.Snapshot = hex.EncodeToString(raw[11:43])
	b.State = hex.EncodeToString(raw[43:75])
	b.Pass = hex.EncodeToString(raw[75:107]) + "i" + strconv.FormatUint(uint64(binary.BigEndian.Uint32(raw[107:])), 10)
	if b.BTC < origin || b.Age > anchorMaxAge {
		return invalidResponse()
	}
	return nil
}

func (b anchorBlock) follows(p anchorBlock) bool {
	if b.Number != p.Number+1 || b.Parent != p.Hash || b.BTC < p.BTC {
		return false
	}
	if p.Number == 0 || b.BTC > p.BTC {
		return b.Age == 0
	}
	return b.Age == p.Age+1 && b.Snapshot == p.Snapshot && b.State == p.State
}

func (g *gateway) canonical(ctx context.Context, ref string) (anchorBlock, error) {
	var raw struct {
		Number json.RawMessage `json:"number"`
		Hash   string          `json:"hash"`
		Parent string          `json:"parentHash"`
		Extra  string          `json:"extraData"`
	}
	// Use the public release contract's hash-only transaction mode. No receipts or EVM replays.
	if err := g.rpcValue(ctx, "eth_getBlockByNumber", []any{ref, false}, &raw); err != nil {
		return anchorBlock{}, err
	}
	n, err := hexNumber(raw.Number)
	if err != nil || n > math.MaxInt64 || ref != "latest" && ref != quantity(n) || !chainHash.MatchString(raw.Hash) || !chainHash.MatchString(raw.Parent) {
		return anchorBlock{}, invalidResponse()
	}
	b := anchorBlock{Number: n, Hash: raw.Hash, Parent: raw.Parent}
	if n == 0 {
		if raw.Hash != g.genesis {
			return b, invalidResponse()
		}
	} else if err = b.decode(raw.Extra, g.catalog.BTCOrigin); err != nil {
		return b, err
	}
	return b, nil
}

func quantity(n uint64) string { return "0x" + strconv.FormatUint(n, 16) }
func changed() error           { return &publicFailure{409, "STATE_CHANGED"} }

type anchorCoverage struct {
	Through uint64 `json:"through,string"`
	Hash    string `json:"hash"`
	Head    uint64 `json:"head,string"`
}
type anchorSummary struct {
	Status      string          `json:"status"`
	Coverage    *anchorCoverage `json:"coverage,omitempty"`
	Latest      *anchorBlock    `json:"latest,omitempty"`
	Recent      []anchorRange   `json:"recent,omitempty"`
	BitcoinHash string          `json:"bitcoin_hash,omitempty"`
	Tip         *bitcoinTip     `json:"tip,omitempty"`
	Updated     time.Time       `json:"updated_at"`
}
type anchorRange struct {
	Height uint32 `json:"btc_height"`
	First  uint64 `json:"first,string"`
	Last   uint64 `json:"last,string"`
}

// Read just the last six distinct selectors. The two range endpoints use the
// covering (btc,n) index, independent of the length of the retained chain.
func (a *anchorIndex) recent(ctx context.Context, through uint64) ([]anchorRange, error) {
	rows, err := a.db.QueryContext(ctx, `SELECT btc,
	(SELECT min(n) FROM blocks WHERE blocks.btc=bindings.btc),
	(SELECT max(n) FROM blocks WHERE blocks.btc=bindings.btc)
	FROM bindings ORDER BY btc DESC LIMIT 6`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var ranges []anchorRange
	for rows.Next() {
		var r anchorRange
		if err = rows.Scan(&r.Height, &r.First, &r.Last); err != nil {
			return nil, err
		}
		if r.First == 0 || r.First > r.Last || r.Last != through || r.Last-r.First > anchorMaxAge {
			return nil, invalidResponse()
		}
		through = r.First - 1
		ranges = append(ranges, r)
	}
	return ranges, rows.Err()
}

type anchorIndex struct {
	db      *sql.DB
	core    *bitcoinSource
	mu      sync.RWMutex
	summary anchorSummary
}

const columns = "n,hash,parent,btc,age,snapshot,state,pass"

// Keep only the contiguous canonical branch. Its last row is the checkpoint,
// so a crash can never persist progress ahead of the corresponding headers.
func openAnchors(path string, network networkCatalog, core *bitcoinSource) (*anchorIndex, error) {
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	ok := false
	defer func() {
		if !ok {
			db.Close()
		}
	}()
	if _, err = db.Exec(`PRAGMA journal_mode=WAL; PRAGMA busy_timeout=2000; PRAGMA temp_store=MEMORY;
 CREATE TABLE IF NOT EXISTS identity(id INTEGER PRIMARY KEY CHECK(id=1), network TEXT NOT NULL);
 CREATE TABLE IF NOT EXISTS blocks(
 n INTEGER PRIMARY KEY,hash TEXT UNIQUE NOT NULL,parent TEXT NOT NULL,btc INTEGER NOT NULL,
 age INTEGER NOT NULL,snapshot TEXT NOT NULL,state TEXT NOT NULL,pass TEXT NOT NULL);
 CREATE INDEX IF NOT EXISTS by_btc ON blocks(btc,n);
 CREATE TABLE IF NOT EXISTS bindings(
 btc INTEGER PRIMARY KEY,snapshot TEXT NOT NULL,state TEXT NOT NULL,hash TEXT UNIQUE,
 verified INTEGER NOT NULL DEFAULT 0,checked INTEGER NOT NULL);
 CREATE INDEX IF NOT EXISTS pending ON bindings(verified,checked,btc);`); err != nil {
		return nil, err
	}
	catalog, _ := json.Marshal(network)
	id := "usdb-anchors:v1:" + string(catalog)
	if _, err = db.Exec("INSERT OR IGNORE INTO identity VALUES(1,?)", id); err != nil {
		return nil, err
	}
	var stored string
	if err = db.QueryRow("SELECT network FROM identity WHERE id=1").Scan(&stored); err != nil || stored != id {
		return nil, errors.New("anchor database network or version mismatch")
	}
	ok = true
	return &anchorIndex{db: db, core: core}, nil
}

func scanAnchor(row interface{ Scan(...any) error }) (anchorBlock, error) {
	var b anchorBlock
	err := row.Scan(&b.Number, &b.Hash, &b.Parent, &b.BTC, &b.Age, &b.Snapshot, &b.State, &b.Pass)
	return b, err
}

func (a *anchorIndex) at(ctx context.Context, g *gateway, n uint64) (anchorBlock, error) {
	if n == 0 {
		return anchorBlock{Hash: g.genesis}, nil
	}
	return scanAnchor(a.db.QueryRowContext(ctx, "SELECT "+columns+" FROM blocks WHERE n=?", n))
}

func (a *anchorIndex) last(ctx context.Context, g *gateway) (anchorBlock, error) {
	b, err := scanAnchor(a.db.QueryRowContext(ctx, "SELECT "+columns+" FROM blocks ORDER BY n DESC LIMIT 1"))
	if errors.Is(err, sql.ErrNoRows) {
		return a.at(ctx, g, 0)
	}
	return b, err
}

// The first disagreement bounds the fork. Binary search avoids walking a deep fork block by block.
func (a *anchorIndex) ancestor(ctx context.Context, g *gateway, head, prev anchorBlock) (anchorBlock, error) {
	if prev.Number == 0 {
		return prev, nil
	}
	lo, hi := uint64(0), min(head.Number, prev.Number)
	first := true
	for lo < hi {
		n := lo + (hi-lo+1)/2
		if first {
			n = hi
			first = false
		}
		local, err := a.at(ctx, g, n)
		if err != nil {
			return local, err
		}
		remote := head
		if n != head.Number {
			remote, err = g.canonical(ctx, quantity(n))
			if err != nil {
				return local, err
			}
		}
		if remote.Hash == local.Hash {
			lo = n
		} else {
			hi = n - 1
		}
	}
	return a.at(ctx, g, lo)
}

func (a *anchorIndex) commit(ctx context.Context, base anchorBlock, blocks []anchorBlock, rollback bool) error {
	tx, err := a.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if rollback {
		if _, err = tx.ExecContext(ctx, "DELETE FROM blocks WHERE n>?", base.Number); err != nil {
			return err
		}
		if _, err = tx.ExecContext(ctx, "DELETE FROM bindings WHERE btc>?", base.BTC); err != nil {
			return err
		}
	}
	p := base
	for _, b := range blocks {
		if !b.follows(p) {
			return invalidResponse()
		}
		if _, err = tx.ExecContext(ctx, "INSERT INTO blocks("+columns+") VALUES(?,?,?,?,?,?,?,?)", b.Number, b.Hash, b.Parent, b.BTC, b.Age, b.Snapshot, b.State, b.Pass); err != nil {
			return err
		}
		if b.Age == 0 {
			if _, err = tx.ExecContext(ctx, "INSERT INTO bindings(btc,snapshot,state,checked) VALUES(?,?,?,0)", b.BTC, b.Snapshot, b.State); err != nil {
				return err
			}
		}
		p = b
	}
	return tx.Commit()
}

// One writer builds small batches outside SQL locks and checks the final hash again before publishing.
func (a *anchorIndex) advance(ctx context.Context, g *gateway) (anchorBlock, *anchorCoverage, error) {
	head, err := g.canonical(ctx, "latest")
	if err != nil {
		return head, nil, err
	}
	prev, err := a.last(ctx, g)
	if err != nil {
		return prev, nil, err
	}
	base, err := a.ancestor(ctx, g, head, prev)
	if err != nil {
		return base, nil, err
	}
	if base.Number < prev.Number {
		a.publish(anchorSummary{Status: "rechecking"})
	}
	batch := make([]anchorBlock, 0, anchorBatch)
	last := base
	started := time.Now()
	for last.Number < head.Number && len(batch) < anchorBatch && time.Since(started) < 4*time.Second {
		b, err := g.canonical(ctx, quantity(last.Number+1))
		if err != nil {
			return last, nil, err
		}
		if !b.follows(last) || b.Number == head.Number && b.Hash != head.Hash {
			return last, nil, changed()
		}
		batch = append(batch, b)
		last = b
	}
	if len(batch) > 0 || prev.Number != base.Number {
		confirm, err := g.canonical(ctx, quantity(last.Number))
		if err != nil {
			return last, nil, err
		}
		if confirm.Hash != last.Hash {
			return last, nil, changed()
		}
		if err = a.commit(ctx, base, batch, prev.Number != base.Number); err != nil {
			return last, nil, err
		}
	}
	return last, &anchorCoverage{last.Number, last.Hash, head.Number}, nil
}

func (a *anchorIndex) publish(s anchorSummary) {
	a.mu.Lock()
	defer a.mu.Unlock()
	// A foreground read can invalidate the latest binding while the worker
	// checks older heights. Never publish that earlier success over a conflict.
	if b := s.Latest; b != nil && s.BitcoinHash != "" {
		var verified bool
		err := a.db.QueryRow(`SELECT verified FROM bindings
			WHERE btc=? AND snapshot=? AND state=? AND hash=?`,
			b.BTC, b.Snapshot, b.State, s.BitcoinHash).Scan(&verified)
		if err != nil || !verified {
			s.BitcoinHash = ""
		}
	}
	s.Updated = time.Now().UTC().Truncate(time.Second)
	a.summary = s
}

func (a *anchorIndex) snapshot() anchorSummary {
	a.mu.RLock()
	defer a.mu.RUnlock()
	if a.summary.Updated.IsZero() || time.Since(a.summary.Updated) > 45*time.Second {
		return anchorSummary{Status: "unavailable", Updated: time.Now().UTC().Truncate(time.Second)}
	}
	return a.summary
}

func (a *anchorIndex) run(ctx context.Context, g *gateway) {
	lastStatus := ""
	for ctx.Err() == nil {
		wait := 5 * time.Second
		cycle, cancel := context.WithTimeout(ctx, 22*time.Second)
		s, err := a.sync(cycle, g)
		cancel()
		if err != nil {
			if ctx.Err() != nil {
				return
			}
			if lastStatus != "unavailable" {
				var failure *publicFailure
				if errors.As(err, &failure) {
					log.Printf("Anchor indexing paused: code=%s", failure.code)
				} else {
					log.Printf("Anchor indexing paused: storage=%T", err)
				}
			}
			s = anchorSummary{Status: "unavailable"}
		} else if s.Status == "backfilling" {
			wait = time.Second
		}
		if s.Coverage != nil && lastStatus != s.Status {
			log.Printf("Anchor indexing status=%s through=%d head=%d", s.Status, s.Coverage.Through, s.Coverage.Head)
		}
		lastStatus = s.Status
		a.publish(s)
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
	}
}

func (a *anchorIndex) sync(ctx context.Context, g *gateway) (anchorSummary, error) {
	var s anchorSummary
	if !g.identity(ctx, false) {
		return s, unavailable()
	}
	last, cover, err := a.advance(ctx, g)
	if err != nil {
		return s, err
	}
	s.Coverage = cover
	s.Status = "ready"
	if cover.Through < cover.Head {
		s.Status = "backfilling"
	}
	if a.core != nil {
		probe, cancel := context.WithTimeout(ctx, 4*time.Second)
		s.Tip, _ = a.core.tip(probe)
		cancel()
	}
	if last.Number == 0 {
		return s, nil
	}
	s.Latest = &last
	s.Recent, err = a.recent(ctx, last.Number)
	if err != nil {
		return s, err
	}
	if a.core != nil && s.Tip == nil {
		return s, nil
	}
	// A missing historical ref must not stall USDB header progress. Try the
	// latest group first and rotate older gaps without replaying entire blocks.
	ready, err := g.indexerReady(ctx)
	if err != nil || !ready.QueryReady || ready.Height == nil {
		return s, nil
	}
	if last.BTC <= *ready.Height {
		s.BitcoinHash, _ = a.resolve(ctx, g, last)
	}
	// Revalidate older associations gradually too. Failed lookups are delayed
	// to keep a permanently missing state from consuming every refresh cycle.
	now := time.Now()
	rows, err := a.db.QueryContext(ctx, `SELECT btc,snapshot,state FROM bindings
	WHERE btc<>? AND btc<=? AND ((verified=0 AND checked<?) OR (verified=1 AND checked<?))
	ORDER BY verified,checked,btc LIMIT 4`, last.BTC, *ready.Height, now.Add(-time.Minute).UnixMilli(), now.Add(-time.Hour).UnixMilli())
	if err != nil {
		return s, err
	}
	var missing []anchorBlock
	for rows.Next() {
		var b anchorBlock
		if err = rows.Scan(&b.BTC, &b.Snapshot, &b.State); err != nil {
			rows.Close()
			return s, err
		}
		missing = append(missing, b)
	}
	rows.Close()
	if err = rows.Err(); err != nil {
		return s, err
	}
	for _, b := range missing {
		if ctx.Err() != nil {
			break
		}
		_, _ = a.resolve(ctx, g, b)
	}
	return s, nil
}

func (a *anchorIndex) resolve(ctx context.Context, g *gateway, b anchorBlock) (string, error) {
	hash, err := g.stateHash(ctx, b.BTC, b.Snapshot, b.State)
	if err == nil && a.core != nil {
		if e := a.core.match(ctx, b.BTC, hash); e != nil {
			err = e
		}
	}
	// A selector commits to an exact BTC state. Never replace its first hash
	// with a different hash, even when both upstream services report the change.
	if err != nil {
		hash = ""
	}
	var verified bool
	e := a.db.QueryRowContext(ctx, `UPDATE bindings SET
	hash=coalesce(hash,nullif(?,'')),verified=(?<>'' AND (hash IS NULL OR hash=?)),checked=?
	WHERE btc=? AND snapshot=? AND state=? RETURNING verified`, hash, hash, hash, time.Now().UnixMilli(), b.BTC, b.Snapshot, b.State).Scan(&verified)
	if errors.Is(e, sql.ErrNoRows) {
		return "", changed()
	}
	if e != nil {
		return "", e
	}
	if !verified {
		a.mu.Lock()
		if latest := a.summary.Latest; latest != nil && latest.BTC == b.BTC && latest.State == b.State {
			a.summary.BitcoinHash = ""
		}
		a.mu.Unlock()
		if err != nil {
			return "", err
		}
		return "", changed()
	}
	return hash, nil
}
