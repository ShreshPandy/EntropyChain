package app

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"sort"

	abcitypes "github.com/cometbft/cometbft/abci/types"
	cmtproto "github.com/cometbft/cometbft/api/cometbft/types/v1"
	"github.com/cometbft/cometbft/crypto"
	cryptoenc "github.com/cometbft/cometbft/crypto/encoding"
	"github.com/cometbft/cometbft/types"
)

// -----------------------------------------------------------------------
// Vote-extension payload (ExtendVote)
//
// Fixed-width binary, strictly decoded (no trailing bytes, no unknown flags):
//
//	[0]    version = 1
//	[1]    flags   bit0 = latency sample present (else latency MUST be 0)
//	[2:6]  latency_ms, big-endian uint32
//	[6]    outcome length n (<= MaxOutcomeLen)
//	[7:]   outcome bytes (the block hash this validator precommitted)
//
// "Latency" is the validator's LOCAL wall-clock delta between its
// ProcessProposal and ExtendVote calls for the same (height, block hash):
// a propose-to-precommit proxy, not a network-latency measurement.
// "Outcome" is the block hash being precommitted. See README "Known
// limitation: Hvote" for what this implies for the vote-entropy component.
// -----------------------------------------------------------------------

const (
	extVersion             = 1
	extFlagHasLatency      = 0x01
	extFixedLen            = 7
	MaxOutcomeLen          = 32
	MaxPayloadBytes        = extFixedLen + MaxOutcomeLen
	MaxReasonableLatencyMs = uint32(5 * 60 * 1000)
)

type VoteExtensionPayload struct {
	HasLatency bool
	LatencyMs  uint32
	Outcome    []byte
}

func (p VoteExtensionPayload) Marshal() ([]byte, error) {
	if len(p.Outcome) > MaxOutcomeLen {
		return nil, fmt.Errorf("outcome too long: %d", len(p.Outcome))
	}
	if !p.HasLatency && p.LatencyMs != 0 {
		return nil, errors.New("latency set without HasLatency")
	}
	if p.LatencyMs > MaxReasonableLatencyMs {
		return nil, fmt.Errorf("latency out of bounds: %d ms", p.LatencyMs)
	}
	b := make([]byte, extFixedLen+len(p.Outcome))
	b[0] = extVersion
	if p.HasLatency {
		b[1] = extFlagHasLatency
	}
	binary.BigEndian.PutUint32(b[2:6], p.LatencyMs)
	b[6] = byte(len(p.Outcome))
	copy(b[extFixedLen:], p.Outcome)
	return b, nil
}

// UnmarshalVoteExtensionPayload is the single source of truth for payload
// validity, used by VerifyVoteExtension, PrepareProposal, ProcessProposal
// and FinalizeBlock alike.
func UnmarshalVoteExtensionPayload(raw []byte) (VoteExtensionPayload, error) {
	var p VoteExtensionPayload
	if len(raw) < extFixedLen {
		return p, errors.New("vote extension too short or empty")
	}
	if len(raw) > MaxPayloadBytes {
		return p, fmt.Errorf("vote extension too large: %d", len(raw))
	}
	if raw[0] != extVersion {
		return p, fmt.Errorf("unsupported vote extension version %d", raw[0])
	}
	if raw[1]&^extFlagHasLatency != 0 {
		return p, errors.New("unknown vote extension flags")
	}
	n := int(raw[6])
	if n > MaxOutcomeLen || len(raw) != extFixedLen+n {
		return p, errors.New("malformed vote extension length")
	}
	p.HasLatency = raw[1]&extFlagHasLatency != 0
	p.LatencyMs = binary.BigEndian.Uint32(raw[2:6])
	if p.LatencyMs > MaxReasonableLatencyMs {
		return p, fmt.Errorf("latency out of bounds: %d ms", p.LatencyMs)
	}
	if !p.HasLatency && p.LatencyMs != 0 {
		return p, errors.New("latency present without flag")
	}
	p.Outcome = append([]byte(nil), raw[extFixedLen:]...)
	return p, nil
}

// -----------------------------------------------------------------------
// Aggregated observation: a PURE FUNCTION of authenticated evidence.
// -----------------------------------------------------------------------

type AggregatedObservation struct {
	Height            int64            // height whose extended commit this summarises
	MedianLatencyMs   int64            // lower median over reported latency samples
	NumLatencySamples int64            // validators that reported a latency sample
	WeightedTally     map[string]int64 // hex(outcome) -> summed voting power
	ReportingPower    int64            // power of validators with verified extensions
	TotalPower        int64            // total voting power of the set
}

func (a *AggregatedObservation) ReportingFraction() float64 {
	if a.TotalPower <= 0 {
		return 0
	}
	return float64(a.ReportingPower) / float64(a.TotalPower)
}

func emptyObservation(height, total int64) *AggregatedObservation {
	return &AggregatedObservation{Height: height, WeightedTally: map[string]int64{}, TotalPower: total}
}

// -----------------------------------------------------------------------
// Evidence transaction (txs[0] of every block)
//
// The proposer does NOT send a computed aggregate. It sends the raw signed
// vote extensions it collected for the previous height; every validator
// (in ProcessProposal AND again in FinalizeBlock, so blocksync/replay is
// covered) verifies each signature against the validator's registered
// public key, cross-checks membership in the canonical last commit, and
// recomputes the aggregate itself. A Byzantine proposer can therefore only
// choose WHICH genuine signed extensions to include (documented residual
// risk), never invent values.
//
// Wire format (all integers big-endian):
//
//	"ECAGG2:" | version u8=2 | height i64 | round i32 | count u16 |
//	count * { addrLen u8 | addr | extLen u16 | ext | sigLen u16 | sig }
//
// Entries MUST be strictly ascending by address bytes (this forbids
// duplicates and fixes the ordering canonically).
// -----------------------------------------------------------------------

var aggTxPrefix = []byte("ECAGG2:")

const (
	aggVersion     = 2
	maxEvidenceCnt = 1024
	maxSigLen      = 96
)

type EvidenceEntry struct {
	Address   []byte
	Extension []byte
	Signature []byte
}

type AggEvidence struct {
	Height  int64
	Round   int32
	Entries []EvidenceEntry
}

func IsAggTx(tx []byte) bool { return bytes.HasPrefix(tx, aggTxPrefix) }

func EncodeAggTx(ev *AggEvidence) []byte {
	var b bytes.Buffer
	b.Write(aggTxPrefix)
	b.WriteByte(aggVersion)
	_ = binary.Write(&b, binary.BigEndian, ev.Height)
	_ = binary.Write(&b, binary.BigEndian, ev.Round)
	_ = binary.Write(&b, binary.BigEndian, uint16(len(ev.Entries)))
	for _, e := range ev.Entries {
		b.WriteByte(byte(len(e.Address)))
		b.Write(e.Address)
		_ = binary.Write(&b, binary.BigEndian, uint16(len(e.Extension)))
		b.Write(e.Extension)
		_ = binary.Write(&b, binary.BigEndian, uint16(len(e.Signature)))
		b.Write(e.Signature)
	}
	return b.Bytes()
}

type reader struct {
	b   []byte
	err error
}

func (r *reader) take(n int) []byte {
	if r.err != nil {
		return nil
	}
	if n < 0 || len(r.b) < n {
		r.err = errors.New("truncated aggregation tx")
		return nil
	}
	out := r.b[:n]
	r.b = r.b[n:]
	return out
}

// DecodeAggTx strictly decodes an aggregation tx.
func DecodeAggTx(tx []byte) (*AggEvidence, error) {
	if !IsAggTx(tx) {
		return nil, errors.New("not an aggregation tx")
	}
	r := &reader{b: tx[len(aggTxPrefix):]}
	if v := r.take(1); r.err != nil || v[0] != aggVersion {
		return nil, errors.New("unsupported aggregation tx version")
	}
	hb := r.take(8)
	rb := r.take(4)
	cb := r.take(2)
	if r.err != nil {
		return nil, r.err
	}
	ev := &AggEvidence{
		Height: int64(binary.BigEndian.Uint64(hb)),
		Round:  int32(binary.BigEndian.Uint32(rb)),
	}
	count := int(binary.BigEndian.Uint16(cb))
	if count > maxEvidenceCnt {
		return nil, errors.New("too many evidence entries")
	}
	for i := 0; i < count; i++ {
		al := r.take(1)
		if r.err != nil {
			return nil, r.err
		}
		addr := r.take(int(al[0]))
		el := r.take(2)
		if r.err != nil {
			return nil, r.err
		}
		elen := int(binary.BigEndian.Uint16(el))
		if elen > MaxPayloadBytes {
			return nil, errors.New("extension too large")
		}
		ext := r.take(elen)
		sl := r.take(2)
		if r.err != nil {
			return nil, r.err
		}
		slen := int(binary.BigEndian.Uint16(sl))
		if slen > maxSigLen {
			return nil, errors.New("signature too large")
		}
		sig := r.take(slen)
		if r.err != nil {
			return nil, r.err
		}
		ev.Entries = append(ev.Entries, EvidenceEntry{
			Address:   append([]byte(nil), addr...),
			Extension: append([]byte(nil), ext...),
			Signature: append([]byte(nil), sig...),
		})
	}
	if len(r.b) != 0 {
		return nil, errors.New("trailing bytes in aggregation tx")
	}
	return ev, nil
}

// -----------------------------------------------------------------------
// Validator registry (deterministic: sorted by address)
// -----------------------------------------------------------------------

type ValInfo struct {
	Address []byte
	Power   int64
	PubKey  crypto.PubKey
}

type ValidatorSet struct {
	ChainID string
	Vals    []ValInfo // sorted ascending by Address
}

func NewValidatorSet(chainID string, updates []abcitypes.ValidatorUpdate) (*ValidatorSet, error) {
	vs := &ValidatorSet{ChainID: chainID}
	seen := map[string]bool{}
	for _, vu := range updates {
		pk, err := cryptoenc.PubKeyFromTypeAndBytes(vu.PubKeyType, vu.PubKeyBytes)
		if err != nil {
			return nil, fmt.Errorf("decoding validator pubkey: %w", err)
		}
		addr := pk.Address().Bytes()
		if seen[string(addr)] {
			return nil, errors.New("duplicate validator in set")
		}
		seen[string(addr)] = true
		vs.Vals = append(vs.Vals, ValInfo{Address: addr, Power: vu.Power, PubKey: pk})
	}
	sort.Slice(vs.Vals, func(i, j int) bool { return bytes.Compare(vs.Vals[i].Address, vs.Vals[j].Address) < 0 })
	return vs, nil
}

func (vs *ValidatorSet) Total() int64 {
	var t int64
	for _, v := range vs.Vals {
		t += v.Power
	}
	return t
}

func (vs *ValidatorSet) Powers() []int64 {
	out := make([]int64, len(vs.Vals))
	for i, v := range vs.Vals {
		out[i] = v.Power
	}
	return out
}

func (vs *ValidatorSet) find(addr []byte) *ValInfo {
	i := sort.Search(len(vs.Vals), func(i int) bool { return bytes.Compare(vs.Vals[i].Address, addr) >= 0 })
	if i < len(vs.Vals) && bytes.Equal(vs.Vals[i].Address, addr) {
		return &vs.Vals[i]
	}
	return nil
}

// extensionSignBytes returns exactly what CometBFT's own ExtendVote signature
// covers: the canonical vote extension (chain id, height, round, extension).
func extensionSignBytes(chainID string, height int64, round int32, ext []byte) []byte {
	return types.VoteExtensionSignBytes(chainID, &cmtproto.Vote{Height: height, Round: round, Extension: ext})
}

// CommitView is the canonical last commit (deterministic, from the block
// itself): its round and the set of validators whose precommit was for the
// committed block.
type CommitView struct {
	Round     int32
	Committed map[string]bool // string(address) -> voted for the block
}

func NewCommitView(ci abcitypes.CommitInfo) CommitView {
	cv := CommitView{Round: ci.Round, Committed: map[string]bool{}}
	for _, v := range ci.Votes {
		if v.BlockIdFlag == cmtproto.BlockIDFlagCommit {
			cv.Committed[string(v.Validator.Address)] = true
		}
	}
	return cv
}

// VerifyAndAggregate validates every claim in ev and, only if all hold,
// returns the aggregate computed from it. Any violation returns an error
// (ProcessProposal rejects; FinalizeBlock falls back to an empty observation
// deterministically).
//
// Checks: ev.Height == expectHeight; ev.Round == canonical commit round;
// entries strictly ascending by address (no duplicates); each address is a
// registered validator AND a commit voter in the canonical last commit;
// payload strictly decodes (missing/malformed/out-of-range -> invalid);
// the extension signature verifies against the registered public key over
// the canonical vote-extension sign bytes for (chainID, height, round).
func VerifyAndAggregate(ev *AggEvidence, vs *ValidatorSet, expectHeight int64, cv CommitView) (*AggregatedObservation, error) {
	if ev.Height != expectHeight {
		return nil, fmt.Errorf("wrong height: got %d want %d", ev.Height, expectHeight)
	}
	if len(ev.Entries) > 0 && ev.Round != cv.Round {
		return nil, fmt.Errorf("wrong round: got %d want %d", ev.Round, cv.Round)
	}
	obs := emptyObservation(expectHeight, vs.Total())
	var lat []int64
	var prev []byte
	for i, e := range ev.Entries {
		if i > 0 && bytes.Compare(prev, e.Address) >= 0 {
			return nil, errors.New("entries not strictly ascending (duplicate or misordered validator)")
		}
		prev = e.Address
		val := vs.find(e.Address)
		if val == nil {
			return nil, errors.New("evidence from unknown validator")
		}
		if !cv.Committed[string(e.Address)] {
			return nil, errors.New("evidence from validator not in canonical commit")
		}
		p, err := UnmarshalVoteExtensionPayload(e.Extension)
		if err != nil {
			return nil, fmt.Errorf("invalid extension payload: %w", err)
		}
		if !val.PubKey.VerifySignature(extensionSignBytes(vs.ChainID, ev.Height, ev.Round, e.Extension), e.Signature) {
			return nil, errors.New("invalid extension signature")
		}
		obs.ReportingPower += val.Power
		obs.WeightedTally[hex.EncodeToString(p.Outcome)] += val.Power
		if p.HasLatency {
			lat = append(lat, int64(p.LatencyMs))
		}
	}
	obs.NumLatencySamples = int64(len(lat))
	obs.MedianLatencyMs = medianInt64(lat)
	return obs, nil
}

// BuildEvidence (proposer side) collects genuine signed extensions from the
// proposer's extended commit. Anything that would not verify is dropped, so
// an honest proposer always produces a valid tx.
func BuildEvidence(height int64, eci abcitypes.ExtendedCommitInfo, vs *ValidatorSet) *AggEvidence {
	ev := &AggEvidence{Height: height, Round: eci.Round}
	seen := map[string]bool{}
	for _, v := range eci.Votes {
		if v.BlockIdFlag != cmtproto.BlockIDFlagCommit || len(v.VoteExtension) == 0 {
			continue
		}
		if seen[string(v.Validator.Address)] {
			continue
		}
		val := vs.find(v.Validator.Address)
		if val == nil {
			continue
		}
		if _, err := UnmarshalVoteExtensionPayload(v.VoteExtension); err != nil {
			continue
		}
		if !val.PubKey.VerifySignature(extensionSignBytes(vs.ChainID, height, eci.Round, v.VoteExtension), v.ExtensionSignature) {
			continue
		}
		seen[string(v.Validator.Address)] = true
		ev.Entries = append(ev.Entries, EvidenceEntry{
			Address:   append([]byte(nil), v.Validator.Address...),
			Extension: append([]byte(nil), v.VoteExtension...),
			Signature: append([]byte(nil), v.ExtensionSignature...),
		})
	}
	sort.Slice(ev.Entries, func(i, j int) bool { return bytes.Compare(ev.Entries[i].Address, ev.Entries[j].Address) < 0 })
	return ev
}

// medianInt64: lower median (integer, platform-independent).
func medianInt64(vals []int64) int64 {
	if len(vals) == 0 {
		return 0
	}
	cp := append([]int64(nil), vals...)
	sort.Slice(cp, func(i, j int) bool { return cp[i] < cp[j] })
	return cp[(len(cp)-1)/2]
}
