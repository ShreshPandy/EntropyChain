package app

import (
	"bytes"
	"context"
	"testing"
	"time"

	abcitypes "github.com/cometbft/cometbft/abci/types"
	cmtproto "github.com/cometbft/cometbft/api/cometbft/types/v1"
	"github.com/cometbft/cometbft/crypto/ed25519"
	gtypes "github.com/cosmos/gogoproto/types"
)

const testChain = "ec-test"

type tv struct {
	priv ed25519.PrivKey
	addr []byte
}

func testSet(t *testing.T, n int) ([]tv, *ValidatorSet, []abcitypes.ValidatorUpdate) {
	t.Helper()
	var vals []tv
	var ups []abcitypes.ValidatorUpdate
	for i := 0; i < n; i++ {
		p := ed25519.GenPrivKey()
		vals = append(vals, tv{p, p.PubKey().Address().Bytes()})
		ups = append(ups, abcitypes.ValidatorUpdate{Power: 100, PubKeyBytes: p.PubKey().Bytes(), PubKeyType: "ed25519"})
	}
	vs, err := NewValidatorSet(testChain, ups)
	if err != nil {
		t.Fatal(err)
	}
	return vals, vs, ups
}

func signedExt(t *testing.T, v tv, height int64, round int32, p VoteExtensionPayload) ([]byte, []byte) {
	t.Helper()
	ext, err := p.Marshal()
	if err != nil {
		t.Fatal(err)
	}
	sig, err := v.priv.Sign(extensionSignBytes(testChain, height, round, ext))
	if err != nil {
		t.Fatal(err)
	}
	return ext, sig
}

func commitAll(vals []tv) abcitypes.CommitInfo {
	ci := abcitypes.CommitInfo{Round: 0}
	for _, v := range vals {
		ci.Votes = append(ci.Votes, abcitypes.VoteInfo{Validator: abcitypes.Validator{Address: v.addr, Power: 100}, BlockIdFlag: cmtproto.BlockIDFlagCommit})
	}
	return ci
}

func goodEvidence(t *testing.T, vals []tv, vs *ValidatorSet, height int64, lat []uint32) *AggEvidence {
	ev := &AggEvidence{Height: height, Round: 0}
	for i, v := range vals {
		ext, sig := signedExt(t, v, height, 0, VoteExtensionPayload{HasLatency: true, LatencyMs: lat[i], Outcome: []byte("blockhash")})
		ev.Entries = append(ev.Entries, EvidenceEntry{v.addr, ext, sig})
	}
	sortEntries(ev)
	return ev
}

func sortEntries(ev *AggEvidence) {
	for i := 1; i < len(ev.Entries); i++ {
		for j := i; j > 0 && bytes.Compare(ev.Entries[j-1].Address, ev.Entries[j].Address) > 0; j-- {
			ev.Entries[j-1], ev.Entries[j] = ev.Entries[j], ev.Entries[j-1]
		}
	}
}

func TestPayloadRoundTripAndStrictness(t *testing.T) {
	p := VoteExtensionPayload{HasLatency: true, LatencyMs: 42, Outcome: []byte{1, 2, 3}}
	raw, _ := p.Marshal()
	q, err := UnmarshalVoteExtensionPayload(raw)
	if err != nil || q.LatencyMs != 42 || !q.HasLatency || !bytes.Equal(q.Outcome, p.Outcome) {
		t.Fatalf("%v %+v", err, q)
	}
	bad := map[string][]byte{
		"empty":      {},
		"short":      raw[:3],
		"trailing":   append(append([]byte{}, raw...), 0),
		"version":    append([]byte{9}, raw[1:]...),
		"flags":      append([]byte{raw[0], 0x80}, raw[2:]...),
		"outcomeLen": append(append([]byte{}, raw[:6]...), 200),
	}
	for name, b := range bad {
		if _, err := UnmarshalVoteExtensionPayload(b); err == nil {
			t.Fatalf("%s accepted", name)
		}
	}
	if _, err := (VoteExtensionPayload{HasLatency: true, LatencyMs: MaxReasonableLatencyMs + 1}).Marshal(); err == nil {
		t.Fatal("out-of-range latency marshalled")
	}
	oor := append([]byte{}, raw...)
	oor[2], oor[3], oor[4], oor[5] = 0xff, 0xff, 0xff, 0xff
	if _, err := UnmarshalVoteExtensionPayload(oor); err == nil {
		t.Fatal("out-of-range latency decoded")
	}
	if _, err := UnmarshalVoteExtensionPayload(func() []byte { b := append([]byte{}, raw...); b[1] = 0; return b }()); err == nil {
		t.Fatal("latency without flag accepted")
	}
}

func TestAggTxCodecRoundTripAndMalformed(t *testing.T) {
	vals, vs, _ := testSet(t, 4)
	ev := goodEvidence(t, vals, vs, 9, []uint32{10, 20, 30, 40})
	tx := EncodeAggTx(ev)
	got, err := DecodeAggTx(tx)
	if err != nil || got.Height != 9 || len(got.Entries) != 4 {
		t.Fatalf("%v %+v", err, got)
	}
	if !bytes.Equal(EncodeAggTx(got), tx) {
		t.Fatal("encoding not canonical")
	}
	for i := 0; i < len(tx); i += 7 {
		if _, err := DecodeAggTx(tx[:i]); err == nil && i != len(tx) {
			t.Fatalf("truncated tx at %d accepted", i)
		}
	}
	if _, err := DecodeAggTx(append(append([]byte{}, tx...), 0)); err == nil {
		t.Fatal("trailing bytes accepted")
	}
	if _, err := DecodeAggTx([]byte("garbage")); err == nil {
		t.Fatal("garbage accepted")
	}
}

func TestVerifyAndAggregateValid(t *testing.T) {
	vals, vs, _ := testSet(t, 7)
	ev := goodEvidence(t, vals, vs, 5, []uint32{10, 30, 20, 50, 40, 60, 70})
	obs, err := VerifyAndAggregate(ev, vs, 5, NewCommitView(commitAll(vals)))
	if err != nil {
		t.Fatal(err)
	}
	if obs.ReportingPower != 700 || obs.TotalPower != 700 || obs.NumLatencySamples != 7 {
		t.Fatalf("%+v", obs)
	}
	if obs.MedianLatencyMs != 40 { // sorted 10..70 -> index 3
		t.Fatalf("median %d", obs.MedianLatencyMs)
	}
	if obs.WeightedTally["626c6f636b68617368"] != 700 {
		t.Fatalf("tally %+v", obs.WeightedTally)
	}
}

func TestVerifyRejections(t *testing.T) {
	vals, vs, _ := testSet(t, 4)
	cv := NewCommitView(commitAll(vals))
	fresh := func() *AggEvidence { return goodEvidence(t, vals, vs, 5, []uint32{1, 2, 3, 4}) }
	check := func(name string, ev *AggEvidence, h int64, view CommitView) {
		if _, err := VerifyAndAggregate(ev, vs, h, view); err == nil {
			t.Fatalf("%s: accepted", name)
		}
	}
	check("wrong height", fresh(), 6, cv)
	wr := fresh()
	wr.Round = 3
	check("wrong round", wr, 5, cv)

	dup := fresh()
	dup.Entries = append(dup.Entries, dup.Entries[len(dup.Entries)-1])
	check("duplicate validator", dup, 5, cv)

	rev := fresh()
	rev.Entries[0], rev.Entries[1] = rev.Entries[1], rev.Entries[0]
	check("misordered", rev, 5, cv)

	sig := fresh()
	sig.Entries[0].Signature[0] ^= 0xff
	check("invalid signature", sig, 5, cv)

	// Fabricated value: proposer edits a latency but cannot re-sign.
	fab := fresh()
	p, _ := UnmarshalVoteExtensionPayload(fab.Entries[0].Extension)
	p.LatencyMs = 4999
	fab.Entries[0].Extension, _ = p.Marshal()
	check("fabricated latency (sig mismatch)", fab, 5, cv)

	// Signature valid for a different round.
	other := fresh()
	ext, s := signedExt(t, vals[0], 5, 2, VoteExtensionPayload{HasLatency: true, LatencyMs: 9, Outcome: []byte("x")})
	for i := range other.Entries {
		if bytes.Equal(other.Entries[i].Address, vals[0].addr) {
			other.Entries[i].Extension, other.Entries[i].Signature = ext, s
		}
	}
	check("signature for other round", other, 5, cv)

	// Valid-signature entry from outsider key.
	out := tv{ed25519.GenPrivKey(), nil}
	out.addr = out.priv.PubKey().Address().Bytes()
	ext, s = signedExt(t, out, 5, 0, VoteExtensionPayload{Outcome: []byte("x")})
	unk := &AggEvidence{Height: 5, Entries: []EvidenceEntry{{out.addr, ext, s}}}
	check("unknown validator", unk, 5, cv)

	// Missing extension (empty) in an entry.
	miss := fresh()
	miss.Entries[0].Extension = nil
	check("missing extension", miss, 5, cv)

	// Out-of-range latency signed by the validator itself (can't be produced by Marshal).
	raw, _ := VoteExtensionPayload{HasLatency: true, LatencyMs: 1, Outcome: []byte("x")}.Marshal()
	raw[2], raw[3], raw[4], raw[5] = 0xff, 0xff, 0xff, 0xff
	sg, _ := vals[0].priv.Sign(extensionSignBytes(testChain, 5, 0, raw))
	oor := &AggEvidence{Height: 5, Entries: []EvidenceEntry{{vals[0].addr, raw, sg}}}
	check("out-of-range latency", oor, 5, cv)

	// Validator not in the canonical commit.
	ci := commitAll(vals)
	ci.Votes[0].BlockIdFlag = cmtproto.BlockIDFlagNil
	absent := fresh()
	check("not in canonical commit", absent, 5, NewCommitView(ci))
}

func TestMissingEvidenceIsValidEmptyObservation(t *testing.T) {
	vals, vs, _ := testSet(t, 4)
	obs, err := VerifyAndAggregate(&AggEvidence{Height: 5}, vs, 5, NewCommitView(commitAll(vals)))
	if err != nil || obs.ReportingPower != 0 || obs.ReportingFraction() != 0 {
		t.Fatalf("%v %+v", err, obs)
	}
}

func TestBuildEvidenceDropsInvalidAndIsDeterministic(t *testing.T) {
	vals, vs, _ := testSet(t, 5)
	eci := abcitypes.ExtendedCommitInfo{Round: 1}
	for i, v := range vals {
		ext, sig := signedExt(t, v, 8, 1, VoteExtensionPayload{HasLatency: true, LatencyMs: uint32(i + 1), Outcome: []byte("h")})
		eci.Votes = append(eci.Votes, abcitypes.ExtendedVoteInfo{Validator: abcitypes.Validator{Address: v.addr, Power: 100}, VoteExtension: ext, ExtensionSignature: sig, BlockIdFlag: cmtproto.BlockIDFlagCommit})
	}
	eci.Votes[0].ExtensionSignature[0] ^= 1            // forged
	eci.Votes[1].BlockIdFlag = cmtproto.BlockIDFlagNil // nil vote
	eci.Votes[2].VoteExtension = nil                   // missing
	eci.Votes = append(eci.Votes, eci.Votes[3])        // duplicate
	ev := BuildEvidence(8, eci, vs)
	if len(ev.Entries) != 2 {
		t.Fatalf("kept %d entries want 2", len(ev.Entries))
	}
	a := EncodeAggTx(ev)
	for i := 0; i < 20; i++ {
		if !bytes.Equal(a, EncodeAggTx(BuildEvidence(8, eci, vs))) {
			t.Fatal("non-deterministic evidence")
		}
	}
	ci := abcitypes.CommitInfo{Round: 1}
	for _, v := range eci.Votes {
		ci.Votes = append(ci.Votes, abcitypes.VoteInfo{Validator: v.Validator, BlockIdFlag: v.BlockIdFlag})
	}
	if _, err := VerifyAndAggregate(ev, vs, 8, NewCommitView(ci)); err != nil {
		t.Fatalf("honest proposer's tx must verify: %v", err)
	}
}

func TestMedianDeterministic(t *testing.T) {
	if medianInt64(nil) != 0 || medianInt64([]int64{5}) != 5 || medianInt64([]int64{9, 1, 5, 3}) != 3 {
		t.Fatal("median")
	}
}

// ---------------------------------------------------------------- ABCI level

func newInitApp(t *testing.T, mode Mode, ups []abcitypes.ValidatorUpdate) *EntropyChainApp {
	cfg, err := ConfigForMode(mode)
	if err != nil {
		t.Fatal(err)
	}
	a, err := NewEntropyChainApp(cfg)
	if err != nil {
		t.Fatal(err)
	}
	md, pr := time.Second, 500*time.Millisecond
	_, err = a.InitChain(context.Background(), &abcitypes.InitChainRequest{
		ChainId: testChain, InitialHeight: 1, Validators: ups,
		ConsensusParams: &cmtproto.ConsensusParams{
			Synchrony: &cmtproto.SynchronyParams{MessageDelay: &md, Precision: &pr},
			Feature: &cmtproto.FeatureParams{
				VoteExtensionsEnableHeight: &gtypes.Int64Value{Value: 1},
				PbtsEnableHeight:           &gtypes.Int64Value{Value: 1},
			},
		},
	})
	if err == nil {
		return a
	}
	t.Fatalf("InitChain: %v", err)
	return nil
}

func TestInitChainRejectsWrongGenesis(t *testing.T) {
	_, _, ups := testSet(t, 4)
	cfg, _ := ConfigForMode(ModeV3)
	a, _ := NewEntropyChainApp(cfg)
	md, pr := 12*time.Second, 505*time.Millisecond
	_, err := a.InitChain(context.Background(), &abcitypes.InitChainRequest{ChainId: testChain, Validators: ups,
		ConsensusParams: &cmtproto.ConsensusParams{Synchrony: &cmtproto.SynchronyParams{MessageDelay: &md, Precision: &pr}}})
	if err == nil {
		t.Fatal("mismatched genesis synchrony must fail loudly")
	}
}
