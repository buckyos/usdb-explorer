package main

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"strconv"
	"sync/atomic"
	"time"
)

// Only the background sampler requests economic replays. A reader verifies one
// checkpoint, independent of the sample length or the user's selected window.
const trendLimit = 120
const trendBatch = 4

type trendPoint struct {
	Height       uint64          `json:"height,string"`
	Hash         string          `json:"hash"`
	Parent       string          `json:"parent_hash"`
	Timestamp    uint64          `json:"timestamp,string"`
	Transactions int             `json:"transactions"`
	Failed       int             `json:"failed"`
	Gas          string          `json:"gas_used"`
	Amounts      economicAmounts `json:"amounts"`
}

type trendSnapshot struct {
	Schema  string       `json:"schema_version"`
	Status  string       `json:"status"`
	Updated time.Time    `json:"updated_at"`
	Points  []trendPoint `json:"items"`
	Issue   string       `json:"issue,omitempty"`
}

type trendSampler struct {
	current atomic.Pointer[trendSnapshot]
	// Only the sampler goroutine accesses the cache and retry deadline.
	cache      map[string]trendPoint
	retryHash  string
	retryAfter time.Time
	retryCode  string
}

func (g *gateway) trendHead(ctx context.Context, ref string) (uint64, string, error) {
	var head *struct {
		Number json.RawMessage `json:"number"`
		Hash   string          `json:"hash"`
	}
	if err := g.readRPCValue(ctx, "eth_getBlockByNumber", []any{ref, false}, &head, true); err != nil {
		return 0, "", err
	}
	if head == nil {
		if ref == "latest" {
			return 0, "", unavailable()
		}
		return 0, "", changed()
	}
	n, err := hexNumber(head.Number)
	if err != nil || !chainHash.MatchString(head.Hash) || n == 0 && head.Hash != g.genesis {
		return 0, "", invalidResponse()
	}
	return n, head.Hash, nil
}

func (g *gateway) checkTrendTip(ctx context.Context, tip trendPoint) error {
	n, hash, err := g.trendHead(ctx, quantity(tip.Height))
	if err != nil {
		return err
	}
	if n != tip.Height || hash != tip.Hash {
		return changed()
	}
	return nil
}

func (g *gateway) trendPoint(ctx context.Context, n uint64, hash string) (trendPoint, error) {
	report, block, err := g.verifyEconomics(ctx, strconv.FormatUint(n, 10))
	if err != nil {
		return trendPoint{}, err
	}
	if report.Hash != hash {
		return trendPoint{}, changed()
	}
	stamp, err := hexNumber(json.RawMessage(strconv.Quote(block.Timestamp)))
	if err != nil || stamp > 253402300799 || block.Transactions == nil || report.Parent == hash ||
		((n == 1) != (report.Parent == g.genesis)) {
		return trendPoint{}, invalidResponse()
	}
	point := trendPoint{Height: n, Hash: hash, Parent: report.Parent, Timestamp: stamp,
		Transactions: len(report.Transactions), Amounts: *report.Amounts}
	for _, tx := range report.Transactions {
		if *tx.Status == 0 {
			point.Failed++
		}
	}
	gas, err := hexNumber(json.RawMessage(strconv.Quote(block.Gas)))
	if err != nil {
		return trendPoint{}, invalidResponse()
	}
	point.Gas = strconv.FormatUint(gas, 10)
	return point, nil
}

func trendIssue(err error) string {
	var failure *publicFailure
	if errors.As(err, &failure) {
		switch failure.code {
		case "STATE_CHANGED", "BLOCK_NOT_CANONICAL":
			return "STATE_CHANGED"
		case "TRENDS_EMPTY", "ECONOMICS_HISTORY_UNAVAILABLE", "ECONOMICS_NODE_UPGRADE_REQUIRED",
			"ECONOMICS_POLICY_UNSUPPORTED", "ECONOMICS_REPLAY_LIMIT", "ECONOMICS_VERIFICATION_FAILED",
			"ECONOMICS_TIMEOUT", "BUSY":
			return failure.code
		}
	}
	return "TRENDS_UNAVAILABLE"
}

// Walk backwards from the live head. A fork can reuse only rows reachable by
// parent hash. Never splice around a missing height or a discontinuous counter.
func (s *trendSampler) sample(ctx context.Context, g *gateway) (*trendSnapshot, error) {
	if !g.identity(ctx, false) {
		return nil, unavailable()
	}
	n, hash, err := g.trendHead(ctx, "latest")
	if err != nil {
		return nil, err
	}
	if n == 0 {
		s.cache = nil
		return nil, &publicFailure{503, "TRENDS_EMPTY"}
	}
	out := &trendSnapshot{Schema: publicSchema, Status: "ready"}
	next := make(map[string]trendPoint, trendLimit)
	budget := trendBatch
	for n > 0 && len(out.Points) < trendLimit {
		if _, duplicate := next[hash]; duplicate {
			return nil, invalidResponse()
		}
		point, ok := s.cache[hash]
		if !ok {
			if hash == s.retryHash && time.Now().Before(s.retryAfter) {
				out.Issue = s.retryCode
				break
			}
			deadline, limited := ctx.Deadline()
			if budget == 0 || (len(out.Points) > 0 && limited && time.Until(deadline) < 14*time.Second) {
				out.Status = "collecting"
				break
			}
			budget--
			// Leave time to confirm the checkpoint even on slow archive nodes.
			probe, cancel := context.WithTimeout(ctx, 12*time.Second)
			point, err = g.trendPoint(probe, n, hash)
			cancel()
			if err != nil {
				out.Issue = trendIssue(err)
				if out.Issue == "STATE_CHANGED" {
					return nil, changed()
				}
				s.retryHash, s.retryAfter, s.retryCode = hash, time.Now().Add(30*time.Second), out.Issue
				break
			}
		}
		if point.Height != n || point.Hash == g.genesis {
			return nil, changed()
		}
		if len(out.Points) > 0 {
			child := out.Points[len(out.Points)-1]
			if child.Timestamp <= point.Timestamp || child.Amounts.Before != point.Amounts.After {
				return nil, invalidResponse()
			}
		}
		next[hash] = point
		out.Points = append(out.Points, point)
		hash, n = point.Parent, n-1
	}
	if len(out.Points) == 0 {
		return nil, &publicFailure{503, out.Issue}
	}
	if _, cycle := next[out.Points[len(out.Points)-1].Parent]; cycle {
		return nil, invalidResponse()
	}
	if err = g.checkTrendTip(ctx, out.Points[0]); err != nil {
		return nil, err
	}
	if out.Issue != "" {
		out.Status = "partial"
	}
	s.cache = next
	out.Updated = time.Now().UTC().Truncate(time.Second)
	return out, nil
}

func (s *trendSampler) run(ctx context.Context, g *gateway) {
	previous := ""
	for ctx.Err() == nil {
		cycle, cancel := context.WithTimeout(ctx, 20*time.Second)
		out, err := s.sample(cycle, g)
		cancel()
		if ctx.Err() != nil {
			return
		}
		if err != nil {
			out = &trendSnapshot{Status: "unavailable", Issue: trendIssue(err), Updated: time.Now()}
		}
		s.current.Store(out)
		if key := out.Status + out.Issue; previous != key {
			log.Printf("Trend sampling status=%s blocks=%d issue=%s", out.Status, len(out.Points), out.Issue)
			previous = key
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(4 * time.Second):
		}
	}
}

func (g *gateway) trendPage(ctx context.Context) (*trendSnapshot, error) {
	if g.trends == nil {
		return nil, &publicFailure{503, "TRENDS_DISABLED"}
	}
	out := g.trends.current.Load()
	if out == nil || time.Since(out.Updated) > 45*time.Second {
		return nil, &publicFailure{503, "TRENDS_UNAVAILABLE"}
	}
	if len(out.Points) == 0 {
		if out.Issue == "STATE_CHANGED" {
			return nil, changed()
		}
		return nil, &publicFailure{503, out.Issue}
	}
	if err := g.checkTrendTip(ctx, out.Points[0]); err != nil {
		return nil, err
	}
	return out, nil
}
