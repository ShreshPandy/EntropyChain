package app

import (
	"context"
	"fmt"
	"testing"
	"time"

	abcitypes "github.com/cometbft/cometbft/abci/types"
)

// blockInputs builds deterministic, valid aggregation evidence and an ordinary
// transaction unique to this height unless a test explicitly supplies another.
func blockInputs(t *testing.T, vals []tv, height int64, lat uint32, round int32, ordinaryTx []byte) ([][]byte, abcitypes.CommitInfo) {
	t.Helper()
	ev := &AggEvidence{Height: height - 1, Round: round}
	ci := abcitypes.CommitInfo{Round: round}
	if height-1 >= 1 {
		for _, v := range vals {
			ext, sig := signedExt(t, v, height-1, round, VoteExtensionPayload{HasLatency: true, LatencyMs: lat, Outcome: []byte("h")})
			ev.Entries = append(ev.Entries, EvidenceEntry{v.addr, ext, sig})
		}
		sortEntries(ev)
		ci = commitAll(vals)
		ci.Round = round
	}
	if ordinaryTx == nil {
		ordinaryTx = []byte(fmt.Sprintf("user=tx:%d", height))
	}
	return [][]byte{EncodeAggTx(ev), ordinaryTx}, ci
}

// driveBlock runs ProcessProposal-equivalent verification and FinalizeBlock for
// one height with healthy, signed evidence whose per-validator latency is lat.
func driveBlock(t *testing.T, a *EntropyChainApp, vals []tv, height int64, lat uint32, round int32) *abcitypes.FinalizeBlockResponse {
	t.Helper()
	txs, ci := blockInputs(t, vals, height, lat, round, nil)
	pp, err := a.ProcessProposal(context.Background(), &abcitypes.ProcessProposalRequest{
		Height: height, Hash: []byte(fmt.Sprintf("block-%d", height)),
		Txs: txs, ProposedLastCommit: ci,
	})
	if err != nil {
		t.Fatalf("height %d ProcessProposal error: %v", height, err)
	}
	if pp.Status != abcitypes.PROCESS_PROPOSAL_STATUS_ACCEPT {
		t.Fatalf("height %d: honest proposal rejected", height)
	}
	resp, err := a.FinalizeBlock(context.Background(), &abcitypes.FinalizeBlockRequest{
		Height: height, Txs: txs, DecidedLastCommit: ci,
	})
	if err != nil {
		t.Fatal(err)
	}
	return resp
}

func TestProcessProposalRejectsDuplicateWithinProposal(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	txs, ci := blockInputs(t, vals, 1, 0, 0, []byte("duplicate-me"))
	txs = append(txs, []byte("duplicate-me"))

	pp, err := a.ProcessProposal(context.Background(), &abcitypes.ProcessProposalRequest{
		Height: 1, Hash: []byte("duplicate-proposal"), Txs: txs, ProposedLastCommit: ci,
	})
	if err != nil {
		t.Fatal(err)
	}
	if pp.Status != abcitypes.PROCESS_PROPOSAL_STATUS_REJECT {
		t.Fatal("proposal containing duplicate ordinary transactions was accepted")
	}
}

func TestProcessProposalRejectsPreviouslyCommittedTransaction(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	firstTx := []byte("replay-me")
	txs1, ci1 := blockInputs(t, vals, 1, 0, 0, firstTx)
	pp, err := a.ProcessProposal(context.Background(), &abcitypes.ProcessProposalRequest{
		Height: 1, Hash: []byte("block-1"), Txs: txs1, ProposedLastCommit: ci1,
	})
	if err != nil || pp.Status != abcitypes.PROCESS_PROPOSAL_STATUS_ACCEPT {
		t.Fatalf("first proposal should be accepted: response=%+v err=%v", pp, err)
	}
	if _, err := a.FinalizeBlock(context.Background(), &abcitypes.FinalizeBlockRequest{
		Height: 1, Txs: txs1, DecidedLastCommit: ci1,
	}); err != nil {
		t.Fatal(err)
	}

	txs2, ci2 := blockInputs(t, vals, 2, 10, 0, firstTx)
	pp, err = a.ProcessProposal(context.Background(), &abcitypes.ProcessProposalRequest{
		Height: 2, Hash: []byte("block-2"), Txs: txs2, ProposedLastCommit: ci2,
	})
	if err != nil {
		t.Fatal(err)
	}
	if pp.Status != abcitypes.PROCESS_PROPOSAL_STATUS_REJECT {
		t.Fatal("transaction committed at an earlier height was accepted again")
	}
}

func TestFinalizeBlockMarksPreviouslyCommittedTransactionAsFailed(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	tx := []byte("finalize-replay-me")
	txs1, ci1 := blockInputs(t, vals, 1, 0, 0, tx)
	if _, err := a.FinalizeBlock(context.Background(), &abcitypes.FinalizeBlockRequest{
		Height: 1, Txs: txs1, DecidedLastCommit: ci1,
	}); err != nil {
		t.Fatal(err)
	}

	// Simulate a replay/sync path that reaches FinalizeBlock without first
	// invoking ProcessProposal for the duplicate transaction.
	txs2, ci2 := blockInputs(t, vals, 2, 10, 0, tx)
	resp, err := a.FinalizeBlock(context.Background(), &abcitypes.FinalizeBlockRequest{
		Height: 2, Txs: txs2, DecidedLastCommit: ci2,
	})
	if err != nil {
		t.Fatal(err)
	}
	if len(resp.TxResults) != len(txs2) {
		t.Fatalf("got %d tx results for %d transactions", len(resp.TxResults), len(txs2))
	}
	if resp.TxResults[1].Code == 0 {
		t.Fatal("duplicate transaction was marked successful during FinalizeBlock")
	}
}

func TestProcessProposalRejectsFabricatedAggregate(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	driveBlock(t, a, vals, 1, 0, 0)
	ev := &AggEvidence{Height: 1}
	ci := commitAll(vals)
	for _, v := range vals {
		ext, sig := signedExt(t, v, 1, 0, VoteExtensionPayload{HasLatency: true, LatencyMs: 10, Outcome: []byte("h")})
		ev.Entries = append(ev.Entries, EvidenceEntry{v.addr, ext, sig})
	}
	sortEntries(ev)
	// Byzantine proposer rewrites a latency to drive entropy.
	p, _ := UnmarshalVoteExtensionPayload(ev.Entries[0].Extension)
	p.LatencyMs = 299000
	ev.Entries[0].Extension, _ = p.Marshal()
	pp, _ := a.ProcessProposal(context.Background(), &abcitypes.ProcessProposalRequest{
		Height: 2, Hash: []byte{2}, Txs: [][]byte{EncodeAggTx(ev)}, ProposedLastCommit: ci})
	if pp.Status != abcitypes.PROCESS_PROPOSAL_STATUS_REJECT {
		t.Fatal("fabricated aggregate accepted")
	}
	// Missing aggregation tx entirely.
	pp, _ = a.ProcessProposal(context.Background(), &abcitypes.ProcessProposalRequest{Height: 2, Hash: []byte{2}, Txs: [][]byte{[]byte("x")}, ProposedLastCommit: ci})
	if pp.Status != abcitypes.PROCESS_PROPOSAL_STATUS_REJECT {
		t.Fatal("missing aggregation tx accepted")
	}
}

func TestFixedModeNeverReturnsParamUpdate(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeFixed, ups)
	for h := int64(1); h <= 300; h++ {
		lat := uint32(50)
		if h > 100 && h < 200 {
			lat = uint32(50 + (h%7)*400)
		}
		if resp := driveBlock(t, a, vals, h, lat, int32(h%3)); resp.ConsensusParamUpdates != nil {
			t.Fatalf("fixed mode returned ConsensusParamUpdates at %d", h)
		}
	}
	if a.ctrl.Last().Target.MessageDelay == 0 {
		t.Fatal("telemetry must still be computed in fixed mode")
	}
}

func TestAdaptiveUpdateIsOnlySynchronyAndEffectiveAtHPlusOne(t *testing.T) {
	vals, _, ups := testSet(t, 7)
	a := newInitApp(t, ModeV3, ups)
	var decisions []int64
	for h := int64(1); h <= 400; h++ {
		round := int32(0)
		lat := uint32(40)
		if h > 60 && h <= 260 { // stress: rounds and latency vary
			round = int32(h % 5)
			lat = uint32(40 + (h*37)%900)
		}
		resp := driveBlock(t, a, vals, h, lat, round)
		r := a.ctrl.Last()
		if resp.ConsensusParamUpdates != nil {
			u := resp.ConsensusParamUpdates
			if u.Block != nil || u.Evidence != nil || u.Validator != nil || u.Version != nil || u.Feature != nil || u.Abci != nil {
				t.Fatal("update must touch only Synchrony (partial-update semantics)")
			}
			if u.Synchrony == nil || u.Synchrony.MessageDelay == nil || u.Synchrony.Precision == nil {
				t.Fatal("both Synchrony fields must be set")
			}
			cfg := a.cfg
			if *u.Synchrony.MessageDelay < cfg.MessageDelayMin || *u.Synchrony.MessageDelay > cfg.MessageDelayMax ||
				*u.Synchrony.Precision < cfg.PrecisionMin || *u.Synchrony.Precision > cfg.PrecisionMax {
				t.Fatalf("update out of bounds: %v %v", *u.Synchrony.MessageDelay, *u.Synchrony.Precision)
			}
			if !r.UpdateDecided || r.DecisionHeight != h || r.PendingEffectiveFrom != h+1 {
				t.Fatalf("telemetry inconsistent with returned update: %+v", r)
			}
			// SAME-HEIGHT: bookkeeping must still show the previous effective value.
			if r.EffectiveNow.MessageDelay == *u.Synchrony.MessageDelay && r.EffectiveNow.Precision == *u.Synchrony.Precision {
				t.Fatal("update treated as effective at its own decision height")
			}
			decisions = append(decisions, h)
			want := SynchronyTarget{*u.Synchrony.MessageDelay, *u.Synchrony.Precision, 0}
			// Next block: effective_since must be h+1 and equal to the returned values.
			driveBlock(t, a, vals, h+1, lat, round)
			n := a.ctrl.Last()
			if n.EffectiveNow.MessageDelay != want.MessageDelay || n.EffectiveNow.Precision != want.Precision || n.EffectiveFromNow != h+1 {
				t.Fatalf("not effective at H+1: %+v want %+v", n, want)
			}
			h++
			if n.UpdateDecided { // allowed to chain another decision at H+1
				decisions = append(decisions, h)
			}
		} else if r.UpdateDecided {
			t.Fatalf("update_decided=true without returning ConsensusParamUpdates at %d", h)
		}
	}
	if len(decisions) == 0 {
		t.Fatal("expected at least one adaptive decision under stress")
	}
}

func TestReplayProducesIdenticalStateAndAppHash(t *testing.T) {
	vals, _, ups := testSet(t, 7)
	type step struct {
		lat   uint32
		round int32
	}
	var plan []step
	for h := 1; h <= 250; h++ {
		s := step{40, 0}
		if h > 50 && h < 180 {
			s = step{uint32(40 + (h*53)%800), int32(h % 4)}
		}
		plan = append(plan, s)
	}
	run := func() ([]string, [32]byte) {
		a := newInitApp(t, ModeV3, ups)
		var hashes []string
		for i, s := range plan {
			resp := driveBlock(t, a, vals, int64(i+1), s.lat, s.round)
			hashes = append(hashes, string(resp.AppHash))
		}
		return hashes, a.ctrl.Digest()
	}
	h1, d1 := run()
	h2, d2 := run() // a "restarted/replaying" validator re-applies the same committed blocks
	if d1 != d2 {
		t.Fatal("controller digest diverged after replay")
	}
	for i := range h1 {
		if h1[i] != h2[i] {
			t.Fatalf("AppHash diverged at height %d", i+1)
		}
	}
}

func TestV1AndV3DifferButShareMechanism(t *testing.T) {
	vals, _, ups := testSet(t, 7)
	a1 := newInitApp(t, ModeV1, ups)
	a3 := newInitApp(t, ModeV3, ups)
	var u1, u3 int
	for h := int64(1); h <= 300; h++ {
		lat, round := uint32(40), int32(0)
		if h > 50 && h < 200 {
			lat, round = uint32(40+(h*53)%800), int32(h%5)
		}
		if driveBlock(t, a1, vals, h, lat, round).ConsensusParamUpdates != nil {
			u1++
		}
		if driveBlock(t, a3, vals, h, lat, round).ConsensusParamUpdates != nil {
			u3++
		}
	}
	if u1 == 0 || u3 == 0 {
		t.Fatalf("both adaptive arms must act under stress: v1=%d v3=%d", u1, u3)
	}
	if a1.ctrl.Digest() == a3.ctrl.Digest() {
		t.Fatal("v1 and v3 must be distinct controllers")
	}
}

func TestVerifyVoteExtensionABCI(t *testing.T) {
	_, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	good, _ := VoteExtensionPayload{HasLatency: true, LatencyMs: 5, Outcome: []byte("x")}.Marshal()
	r, _ := a.VerifyVoteExtension(context.Background(), &abcitypes.VerifyVoteExtensionRequest{VoteExtension: good})
	if r.Status != abcitypes.VERIFY_VOTE_EXTENSION_STATUS_ACCEPT {
		t.Fatal("valid extension rejected")
	}
	for _, bad := range [][]byte{nil, {1}, append(append([]byte{}, good...), 9)} {
		r, _ := a.VerifyVoteExtension(context.Background(), &abcitypes.VerifyVoteExtensionRequest{VoteExtension: bad})
		if r.Status != abcitypes.VERIFY_VOTE_EXTENSION_STATUS_REJECT {
			t.Fatalf("malformed extension %v accepted", bad)
		}
	}
}

func TestExtendVoteAnchorsByHeightAndHash(t *testing.T) {
	_, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	ctx := context.Background()
	// No anchor: explicit "no latency sample", never a fabricated zero.
	r, _ := a.ExtendVote(ctx, &abcitypes.ExtendVoteRequest{Height: 5, Hash: []byte("A")})
	p, err := UnmarshalVoteExtensionPayload(r.VoteExtension)
	if err != nil || p.HasLatency {
		t.Fatalf("unanchored extension must carry no latency: %+v %v", p, err)
	}
	a.mu.Lock()
	a.proposalSeenAt[proposalKey{5, hashKey([]byte("B"))}] = time.Now().Add(-250 * time.Millisecond)
	a.mu.Unlock()
	r, _ = a.ExtendVote(ctx, &abcitypes.ExtendVoteRequest{Height: 5, Hash: []byte("B")})
	p, _ = UnmarshalVoteExtensionPayload(r.VoteExtension)
	if !p.HasLatency || p.LatencyMs < 250 || p.LatencyMs > 2000 {
		t.Fatalf("latency %+v", p)
	}
	// A different block hash at the same height (another round) must not reuse B's anchor.
	r, _ = a.ExtendVote(ctx, &abcitypes.ExtendVoteRequest{Height: 5, Hash: []byte("C")})
	p, _ = UnmarshalVoteExtensionPayload(r.VoteExtension)
	if p.HasLatency {
		t.Fatal("anchor leaked across block hashes")
	}
}

func TestQueryJSON(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a := newInitApp(t, ModeV3, ups)
	driveBlock(t, a, vals, 1, 0, 0)
	q, _ := a.Query(context.Background(), &abcitypes.QueryRequest{Path: "/entropy/state"})
	if q.Code != 0 || len(q.Value) == 0 || q.Value[0] != '{' {
		t.Fatalf("query: %+v", q)
	}
}

func TestEnvConfig(t *testing.T) {
	env := func(m map[string]string) func(string) string { return func(k string) string { return m[k] } }
	c, ov, err := ConfigFromEnv(env(map[string]string{"ENTROPYCHAIN_MODE": "adaptive_v1"}))
	if err != nil || c.Mode != ModeV1 || len(ov) != 0 {
		t.Fatal(err, c.Mode, ov)
	}
	c, _, _ = ConfigFromEnv(env(map[string]string{"ENTROPYCHAIN_ADAPTIVE": "false"})) // legacy switch
	if c.Mode != ModeFixed {
		t.Fatal("legacy switch")
	}
	c, ov, _ = ConfigFromEnv(env(map[string]string{"ENTROPYCHAIN_DERIVATIVE": "true"}))
	if !c.DerivativeEnabled || len(ov) != 1 {
		t.Fatal("override not applied/logged")
	}
	if _, _, err = ConfigFromEnv(env(map[string]string{"ENTROPYCHAIN_MODE": "x"})); err == nil {
		t.Fatal("bad mode accepted")
	}
}
