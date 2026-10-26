// Package app implements the EntropyChain adaptive control layer as a
// CometBFT v1.0.1 ABCI++ application ("Tier 1": unmodified CometBFT).
//
// The only consensus lever pulled is ConsensusParams.Synchrony
// (MessageDelay, Precision), returned from FinalizeBlock at height H and
// applied by CometBFT from height H+1 (verified in cometbft v1.0.1
// state/execution.go: LastHeightConsensusParamsChanged = header.Height+1).
// The node-local timeout_* config values are never touched.
//
// Safety: the vote/validator/quorum/locking rules are CometBFT's own and are
// not modified in any way.
package app

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"log"
	"strconv"
	"sync"
	"time"

	abcitypes "github.com/cometbft/cometbft/abci/types"
	cmtproto "github.com/cometbft/cometbft/api/cometbft/types/v1"
)

// AppVersionString is reported through Info and the validation report.
const AppVersionString = "entropychain-tier1-v1.0.1"

type proposalKey struct {
	height int64
	hash   string
}

type EntropyChainApp struct {
	abcitypes.BaseApplication

	mu  sync.Mutex
	cfg Config

	// Reconstructed deterministically from committed blocks during replay.
	committedTxs map[[32]byte]struct{}
	replayDigest [32]byte
	// --- replicated (consensus-critical) state: a pure function of block data ---
	vs            *ValidatorSet
	initialHeight int64
	ctrl          *Controller
	height        int64
	appHash       []byte

	// --- purely local: only used to build THIS node's own vote extension ---
	proposalSeenAt map[proposalKey]time.Time
}

func NewEntropyChainApp(cfg Config) (*EntropyChainApp, error) {
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return &EntropyChainApp{
		cfg:            cfg,
		proposalSeenAt: make(map[proposalKey]time.Time),
		committedTxs:   make(map[[32]byte]struct{}),
	}, nil
}

// ---------------------------------------------------------------- Info / Query

// Info deliberately reports height 0: all controller state lives in memory
// and is reconstructed by CometBFT replaying committed blocks (InitChain then
// FinalizeBlock for every stored block). Because the controller is a pure
// function of block contents, replay reproduces identical state; the AppHash
// (a digest of that state) lets CometBFT detect any divergence.
func (app *EntropyChainApp) Info(_ context.Context, _ *abcitypes.InfoRequest) (*abcitypes.InfoResponse, error) {
	app.mu.Lock()
	defer app.mu.Unlock()
	return &abcitypes.InfoResponse{
		Data:             "entropychain",
		Version:          AppVersionString,
		AppVersion:       1,
		LastBlockHeight:  0,
		LastBlockAppHash: nil,
	}, nil
}

// EntropyStateJSON is the machine-readable monitoring view (NOT consensus-critical).
type EntropyStateJSON struct {
	ControllerMode             string  `json:"controller_mode"`
	Height                     int64   `json:"height"`
	HC                         float64 `json:"hc"`
	Hs                         float64 `json:"hs"`
	RawState                   string  `json:"raw_state"`
	ReportedState              string  `json:"reported_state"`
	TargetMessageDelayMs       int64   `json:"target_message_delay_ms"`
	TargetPrecisionMs          int64   `json:"target_precision_ms"`
	EffectiveMessageDelayMs    int64   `json:"effective_message_delay_ms"`
	EffectivePrecisionMs       int64   `json:"effective_precision_ms"`
	EffectiveFromHeight        int64   `json:"effective_from_height"`
	PendingUpdate              bool    `json:"pending_update"`
	PendingMessageDelayMs      int64   `json:"pending_message_delay_ms"`
	PendingPrecisionMs         int64   `json:"pending_precision_ms"`
	PendingEffectiveFromHeight int64   `json:"pending_effective_from_height"`
	LastDecisionHeight         int64   `json:"last_decision_height"`
	StateDigest                string  `json:"state_digest"`
	Note                       string  `json:"note"`
}

func (app *EntropyChainApp) Query(_ context.Context, req *abcitypes.QueryRequest) (*abcitypes.QueryResponse, error) {
	app.mu.Lock()
	defer app.mu.Unlock()
	if req.Path != "/entropy/state" || app.ctrl == nil {
		return &abcitypes.QueryResponse{Code: 1, Log: "unknown path or not initialised"}, nil
	}
	l := app.ctrl.Last()
	d := app.ctrl.Digest()
	out := EntropyStateJSON{
		ControllerMode: string(app.cfg.Mode), Height: app.height,
		HC: l.HC, Hs: l.Hs, RawState: l.Raw.String(), ReportedState: l.Reported.String(),
		TargetMessageDelayMs: l.Target.MessageDelay.Milliseconds(), TargetPrecisionMs: l.Target.Precision.Milliseconds(),
		EffectiveMessageDelayMs: app.ctrl.current.MessageDelay.Milliseconds(),
		EffectivePrecisionMs:    app.ctrl.current.Precision.Milliseconds(),
		EffectiveFromHeight:     app.ctrl.currentFrom,
		PendingUpdate:           app.ctrl.havePending,
		LastDecisionHeight:      app.ctrl.lastDecision,
		StateDigest:             fmt.Sprintf("%x", d[:]),
		Note:                    "app-side bookkeeping only; verify against RPC /consensus_params",
	}
	if app.ctrl.havePending {
		out.PendingMessageDelayMs = app.ctrl.pending.MessageDelay.Milliseconds()
		out.PendingPrecisionMs = app.ctrl.pending.Precision.Milliseconds()
		out.PendingEffectiveFromHeight = app.ctrl.pendingDecision + 1
	}
	bz, _ := json.Marshal(out)
	return &abcitypes.QueryResponse{Code: 0, Value: bz}, nil
}

func (app *EntropyChainApp) CheckTx(
	_ context.Context,
	req *abcitypes.CheckTxRequest,
) (*abcitypes.CheckTxResponse, error) {
	if IsAggTx(req.Tx) {
		return &abcitypes.CheckTxResponse{
			Code: 1,
			Log:  "reserved transaction prefix",
		}, nil
	}

	// Serialize the lookup with FinalizeBlock, which updates committedTxs.
	// This also rejects late-arriving transactions that were committed already.
	txHash := sha256.Sum256(req.Tx)

	app.mu.Lock()
	defer app.mu.Unlock()

	if _, exists := app.committedTxs[txHash]; exists {
		return &abcitypes.CheckTxResponse{
			Code: 1,
			Log:  "duplicate transaction already committed",
		}, nil
	}

	return &abcitypes.CheckTxResponse{Code: 0}, nil
}

// ---------------------------------------------------------------- InitChain

func (app *EntropyChainApp) InitChain(_ context.Context, req *abcitypes.InitChainRequest) (*abcitypes.InitChainResponse, error) {
	app.mu.Lock()
	defer app.mu.Unlock()
	app.committedTxs = make(map[[32]byte]struct{})
	app.replayDigest = [32]byte{}

	vs, err := NewValidatorSet(req.ChainId, req.Validators)
	if err != nil {
		return nil, err
	}
	if len(vs.Vals) == 0 {
		return nil, fmt.Errorf("InitChain: empty validator set")
	}
	cp := req.ConsensusParams
	if cp == nil {
		return nil, fmt.Errorf("InitChain: nil consensus params")
	}
	// Fail loudly rather than fabricate: the genesis MUST carry the common
	// initial Synchrony and enable both PBTS and vote extensions.
	if cp.Synchrony == nil || cp.Synchrony.MessageDelay == nil || cp.Synchrony.Precision == nil {
		return nil, fmt.Errorf("InitChain: genesis consensus_params.synchrony missing")
	}
	if *cp.Synchrony.MessageDelay != app.cfg.InitialMessageDelay || *cp.Synchrony.Precision != app.cfg.InitialPrecision {
		return nil, fmt.Errorf("InitChain: genesis synchrony (%v/%v) != configured common initial (%v/%v)",
			*cp.Synchrony.MessageDelay, *cp.Synchrony.Precision, app.cfg.InitialMessageDelay, app.cfg.InitialPrecision)
	}
	if cp.Feature == nil || cp.Feature.PbtsEnableHeight.GetValue() <= 0 {
		return nil, fmt.Errorf("InitChain: PBTS not enabled in genesis (feature.pbts_enable_height)")
	}
	if cp.Feature.VoteExtensionsEnableHeight.GetValue() <= 0 {
		return nil, fmt.Errorf("InitChain: vote extensions not enabled in genesis (feature.vote_extensions_enable_height)")
	}

	app.vs = vs
	app.initialHeight = req.InitialHeight
	if app.initialHeight < 1 {
		app.initialHeight = 1
	}
	app.ctrl = NewController(app.cfg, vs.Powers(), app.initialHeight)
	app.height = 0
	app.appHash = nil
	log.Printf("level=info msg=init_chain chain_id=%s validators=%d total_power=%d mode=%s initial_message_delay_ms=%d initial_precision_ms=%d",
		req.ChainId, len(vs.Vals), vs.Total(), app.cfg.Mode, app.cfg.InitialMessageDelay.Milliseconds(), app.cfg.InitialPrecision.Milliseconds())
	// Empty response: keep genesis params and validators exactly as given.
	return &abcitypes.InitChainResponse{}, nil
}

// ---------------------------------------------------------------- Vote extensions

func hashKey(h []byte) string { return fmt.Sprintf("%x", h) }

// ExtendVote attaches this validator's local observation. v1.0.1's request
// carries only (height, block hash): no round field exists, so the local
// timing anchor is keyed by (height, block hash) — which identifies the
// proposal uniquely across rounds, unlike a hard-coded round 0.
func (app *EntropyChainApp) ExtendVote(_ context.Context, req *abcitypes.ExtendVoteRequest) (*abcitypes.ExtendVoteResponse, error) {
	app.mu.Lock()
	seenAt, ok := app.proposalSeenAt[proposalKey{req.Height, hashKey(req.Hash)}]
	for k := range app.proposalSeenAt {
		if k.height < req.Height-3 {
			delete(app.proposalSeenAt, k)
		}
	}
	app.mu.Unlock()

	p := VoteExtensionPayload{Outcome: req.Hash}
	if len(p.Outcome) > MaxOutcomeLen {
		p.Outcome = p.Outcome[:MaxOutcomeLen]
	}
	if ok {
		ms := time.Since(seenAt).Milliseconds()
		if ms < 0 {
			ms = 0
		}
		if ms > int64(MaxReasonableLatencyMs) {
			ms = int64(MaxReasonableLatencyMs)
		}
		p.HasLatency, p.LatencyMs = true, uint32(ms)
	} // else: no local anchor -> explicitly "no latency sample", never a fabricated 0
	bz, err := p.Marshal()
	if err != nil {
		return &abcitypes.ExtendVoteResponse{VoteExtension: []byte{}}, nil
	}
	return &abcitypes.ExtendVoteResponse{VoteExtension: bz}, nil
}

func (app *EntropyChainApp) VerifyVoteExtension(_ context.Context, req *abcitypes.VerifyVoteExtensionRequest) (*abcitypes.VerifyVoteExtensionResponse, error) {
	reject := &abcitypes.VerifyVoteExtensionResponse{Status: abcitypes.VERIFY_VOTE_EXTENSION_STATUS_REJECT}
	if _, err := UnmarshalVoteExtensionPayload(req.VoteExtension); err != nil {
		return reject, nil
	}
	return &abcitypes.VerifyVoteExtensionResponse{Status: abcitypes.VERIFY_VOTE_EXTENSION_STATUS_ACCEPT}, nil
}

// ---------------------------------------------------------------- Proposal

func (app *EntropyChainApp) PrepareProposal(_ context.Context, req *abcitypes.PrepareProposalRequest) (*abcitypes.PrepareProposalResponse, error) {
	app.mu.Lock()
	vs, initial := app.vs, app.initialHeight
	committed := make(map[[32]byte]struct{}, len(app.committedTxs))
	for hash := range app.committedTxs {
		committed[hash] = struct{}{}
	}
	committedCount := len(app.committedTxs)
	app.mu.Unlock()
	if vs == nil {
		log.Printf("level=error msg=prepare_proposal_before_init height=%d", req.Height)
		return nil, fmt.Errorf("PrepareProposal before InitChain")
	}

	ev := &AggEvidence{Height: req.Height - 1}
	if req.Height-1 >= initial {
		ev = BuildEvidence(req.Height-1, req.LocalLastCommit, vs)
	}
	aggTx := EncodeAggTx(ev)
	aggFallback := false
	if int64(len(aggTx)) > req.MaxTxBytes {
		aggTx = EncodeAggTx(&AggEvidence{Height: req.Height - 1}) // drop evidence rather than overflow
		aggFallback = true
	}

	txs := [][]byte{aggTx}
	remaining := req.MaxTxBytes - int64(len(aggTx))
	seen := make(map[[32]byte]struct{})
	inputOrdinary := 0
	skippedAgg := 0
	skippedCommitted := 0
	skippedDuplicate := 0
	stoppedByBytes := false
	selectedOrdinary := 0
	selectedBytes := int64(0)

	for _, tx := range req.Txs {
		if IsAggTx(tx) {
			skippedAgg++
			continue
		}
		inputOrdinary++
		txHash := sha256.Sum256(tx)
		if _, exists := committed[txHash]; exists {
			skippedCommitted++
			continue
		}
		if _, exists := seen[txHash]; exists {
			skippedDuplicate++
			continue
		}
		if int64(len(tx)) > remaining {
			stoppedByBytes = true
			break
		}
		txs = append(txs, tx)
		seen[txHash] = struct{}{}
		remaining -= int64(len(tx))
		selectedOrdinary++
		selectedBytes += int64(len(tx))
	}

	log.Printf(
		"level=info msg=prepare_proposal_diagnostics height=%d input_txs=%d input_ordinary=%d skipped_agg=%d skipped_committed=%d skipped_duplicate=%d stopped_by_max_tx_bytes=%t committed_history_size=%d selected_ordinary=%d selected_total=%d selected_ordinary_bytes=%d agg_tx_bytes=%d total_selected_bytes=%d max_tx_bytes=%d remaining_bytes=%d agg_evidence_fallback=%t",
		req.Height, len(req.Txs), inputOrdinary, skippedAgg, skippedCommitted,
		skippedDuplicate, stoppedByBytes, committedCount, selectedOrdinary,
		len(txs), selectedBytes, len(aggTx), selectedBytes+int64(len(aggTx)),
		req.MaxTxBytes, remaining, aggFallback,
	)

	return &abcitypes.PrepareProposalResponse{Txs: txs}, nil
}

// verifyAggTx is shared by ProcessProposal and FinalizeBlock.
func (app *EntropyChainApp) verifyAggTx(txs [][]byte, height int64, ci abcitypes.CommitInfo) (*AggregatedObservation, error) {
	if len(txs) == 0 {
		return nil, fmt.Errorf("no transactions: aggregation tx missing")
	}
	ev, err := DecodeAggTx(txs[0])
	if err != nil {
		return nil, err
	}
	if height-1 < app.initialHeight && len(ev.Entries) != 0 {
		return nil, fmt.Errorf("evidence present at initial height")
	}
	return VerifyAndAggregate(ev, app.vs, height-1, NewCommitView(ci))
}

func (app *EntropyChainApp) ProcessProposal(_ context.Context, req *abcitypes.ProcessProposalRequest) (*abcitypes.ProcessProposalResponse, error) {
	app.mu.Lock()
	defer app.mu.Unlock()
	app.proposalSeenAt[proposalKey{req.Height, hashKey(req.Hash)}] = time.Now()

	reject := func(reason string, ordinaryCount int, ordinaryBytes int64) *abcitypes.ProcessProposalResponse {
		log.Printf(
			"level=warn msg=process_proposal_diagnostics height=%d decision=reject reason=%q total_txs=%d ordinary_txs=%d ordinary_bytes=%d total_bytes=%d",
			req.Height, reason, len(req.Txs), ordinaryCount, ordinaryBytes, totalTxBytes(req.Txs),
		)
		return &abcitypes.ProcessProposalResponse{Status: abcitypes.PROCESS_PROPOSAL_STATUS_REJECT}
	}

	if app.vs == nil {
		return reject("validator set not initialized", 0, 0), nil
	}
	if _, err := app.verifyAggTx(req.Txs, req.Height, req.ProposedLastCommit); err != nil {
		return reject("aggregation verification failed: "+err.Error(), 0, 0), nil
	}

	seenInProposal := make(map[[32]byte]struct{})
	ordinaryCount := 0
	ordinaryBytes := int64(0)
	for _, tx := range req.Txs[1:] {
		if IsAggTx(tx) {
			return reject("unexpected aggregation transaction in ordinary transaction region", ordinaryCount, ordinaryBytes), nil
		}
		ordinaryCount++
		ordinaryBytes += int64(len(tx))
		txHash := sha256.Sum256(tx)
		if _, exists := app.committedTxs[txHash]; exists {
			return reject("ordinary transaction already committed", ordinaryCount, ordinaryBytes), nil
		}
		if _, exists := seenInProposal[txHash]; exists {
			return reject("duplicate ordinary transaction within proposal", ordinaryCount, ordinaryBytes), nil
		}
		seenInProposal[txHash] = struct{}{}
	}

	log.Printf(
		"level=info msg=process_proposal_diagnostics height=%d decision=accept total_txs=%d ordinary_txs=%d ordinary_bytes=%d total_bytes=%d",
		req.Height, len(req.Txs), ordinaryCount, ordinaryBytes, totalTxBytes(req.Txs),
	)
	return &abcitypes.ProcessProposalResponse{Status: abcitypes.PROCESS_PROPOSAL_STATUS_ACCEPT}, nil
}

func totalTxBytes(txs [][]byte) int64 {
	var total int64
	for _, tx := range txs {
		total += int64(len(tx))
	}
	return total
}

// ---------------------------------------------------------------- FinalizeBlock

func attr(k string, v any) abcitypes.EventAttribute {
	var s string
	switch x := v.(type) {
	case float64:
		s = strconv.FormatFloat(x, 'f', 6, 64)
	case bool:
		s = strconv.FormatBool(x)
	default:
		s = fmt.Sprint(v)
	}
	return abcitypes.EventAttribute{Key: k, Value: s, Index: true}
}

func (app *EntropyChainApp) FinalizeBlock(_ context.Context, req *abcitypes.FinalizeBlockRequest) (*abcitypes.FinalizeBlockResponse, error) {
	app.mu.Lock()
	defer app.mu.Unlock()
	if app.ctrl == nil {
		return nil, fmt.Errorf("FinalizeBlock before InitChain")
	}
	app.height = req.Height

	// Re-verify the evidence here (not just in ProcessProposal): nodes that
	// catch up by blocksync or replay never run ProcessProposal, and the
	// outcome must be identical on every node. Invalid -> empty observation.
	obs, err := app.verifyAggTx(req.Txs, req.Height, req.DecidedLastCommit)
	aggValid := err == nil
	if err != nil {
		log.Printf("level=warn msg=invalid_aggregation height=%d reason=%q", req.Height, err.Error())
		obs = emptyObservation(req.Height-1, app.vs.Total())
	}

	r := app.ctrl.Step(req.Height, obs, aggValid, req.DecidedLastCommit.Round)

	// Replay protection is reconstructed by deterministic block replay because
	// Info reports height 0 and Commit does not persist separate app state.
	if app.committedTxs == nil {
		app.committedTxs = make(map[[32]byte]struct{})
	}
	resp := &abcitypes.FinalizeBlockResponse{TxResults: make([]*abcitypes.ExecTxResult, len(req.Txs))}
	ordinaryTxCount := 0
	ordinaryAccepted := 0
	ordinaryRejected := 0
	duplicateCommitted := 0
	duplicateSameBlock := 0
	ordinaryBytes := int64(0)
	totalBytes := totalTxBytes(req.Txs)
	seenInBlock := make(map[[32]byte]struct{}, len(req.Txs))
	for i, tx := range req.Txs {
		// The first transaction slot is reserved for the aggregation transaction.
		// Its validity is handled above; do not misclassify a missing/invalid
		// aggregation transaction as an ordinary user transaction.
		if i == 0 {
			if IsAggTx(tx) {
				resp.TxResults[i] = &abcitypes.ExecTxResult{Code: 0}
			} else {
				resp.TxResults[i] = &abcitypes.ExecTxResult{Code: 1, Log: "aggregation transaction missing or invalid"}
			}
			continue
		}
		if IsAggTx(tx) {
			ordinaryRejected++
			resp.TxResults[i] = &abcitypes.ExecTxResult{Code: 1, Log: "unexpected aggregation transaction"}
			continue
		}
		ordinaryTxCount++
		ordinaryBytes += int64(len(tx))
		txHash := sha256.Sum256(tx)
		if _, exists := app.committedTxs[txHash]; exists {
			ordinaryRejected++
			if _, sameBlock := seenInBlock[txHash]; sameBlock {
				duplicateSameBlock++
			} else {
				duplicateCommitted++
			}
			resp.TxResults[i] = &abcitypes.ExecTxResult{Code: 1, Log: "duplicate transaction already committed"}
			continue
		}
		seenInBlock[txHash] = struct{}{}
		app.committedTxs[txHash] = struct{}{}
		ordinaryAccepted++
		resp.TxResults[i] = &abcitypes.ExecTxResult{Code: 0}
		// Ordered rolling digest: deterministic across validators and replay.
		h := sha256.New()
		_, _ = h.Write([]byte("entropychain-tx-history-v1"))
		_, _ = h.Write(app.replayDigest[:])
		_, _ = h.Write(txHash[:])
		copy(app.replayDigest[:], h.Sum(nil))
	}

	log.Printf(
		"level=info msg=finalize_block_diagnostics height=%d total_txs=%d total_bytes=%d agg_valid=%t ordinary_txs=%d ordinary_accepted=%d ordinary_rejected=%d duplicate_committed=%d duplicate_same_block=%d ordinary_bytes=%d committed_history_size=%d",
		req.Height, len(req.Txs), totalBytes, aggValid, ordinaryTxCount,
		ordinaryAccepted, ordinaryRejected, duplicateCommitted, duplicateSameBlock,
		ordinaryBytes, len(app.committedTxs),
	)

	if r.UpdateDecided {
		// Only Synchrony is non-nil: per v1.0.1 ConsensusParams.Update every
		// other sub-message (Block, Evidence, Validator, Version, Feature) is
		// left untouched. Both Synchrony fields are set explicitly.
		md, pr := r.NewSynchrony.MessageDelay, r.NewSynchrony.Precision
		resp.ConsensusParamUpdates = &cmtproto.ConsensusParams{
			Synchrony: &cmtproto.SynchronyParams{MessageDelay: &md, Precision: &pr},
		}
	}

	d := app.ctrl.Digest()
	h := sha256.New()
	_, _ = h.Write([]byte("entropychain-apphash-v2"))
	_, _ = h.Write(d[:])
	_, _ = h.Write(app.replayDigest[:])
	resp.AppHash = h.Sum(nil)
	app.appHash = resp.AppHash

	ms := func(t SynchronyTarget) (int64, int64) {
		return t.MessageDelay.Milliseconds(), t.Precision.Milliseconds()
	}
	tMD, tP := ms(r.Target)
	eMD, eP := ms(r.EffectiveNow)
	pMD, pP := ms(r.PreviousEffective)
	nMD, nP := ms(r.NewSynchrony)
	resp.Events = []abcitypes.Event{{
		Type: "entropychain",
		Attributes: []abcitypes.EventAttribute{
			attr("controller_mode", string(app.cfg.Mode)),
			attr("hv", r.Hv), attr("hvote_conf", r.HvoteConf), attr("hl", r.HL), attr("hr", r.HR),
			attr("rho_vote", r.Rho), attr("num_latency_samples", r.LatencyWindowLen),
			attr("obs_latency_samples", r.ObsLatencySamples), attr("median_latency_ms", r.MedianLatencyMs),
			attr("agg_valid", r.AggValid),
			attr("alpha", r.Weights.Alpha), attr("beta", r.Weights.Beta), attr("gamma", r.Weights.Gamma), attr("delta", r.Weights.Delta),
			attr("hc", r.HC), attr("hs", r.Hs), attr("dhcdt", r.DHCdt), attr("dhsdt", r.DHsdt),
			attr("raw_state", r.Raw.String()), attr("reported_state", r.Reported.String()),
			attr("hysteresis_up", r.HysUp), attr("hysteresis_down", r.HysDown),
			attr("dwell_counter", r.Counter), attr("dwell_required", r.Required), attr("transition_target", r.Transition.String()),
			// target_*: what the controller computed THIS height. Never "effective".
			attr("target_message_delay_ms", tMD), attr("target_precision_ms", tP),
			// effective_*: what this app's bookkeeping says is IN FORCE at this height.
			attr("effective_message_delay_ms", eMD), attr("effective_precision_ms", eP),
			attr("effective_since_height", r.EffectiveFromNow),
			attr("previous_effective_message_delay_ms", pMD), attr("previous_effective_precision_ms", pP),
			// update_decided: FinalizeBlock at THIS height RETURNED ConsensusParamUpdates.
			// It does NOT mean CometBFT already uses it at this height.
			attr("update_decided", r.UpdateDecided),
			attr("decision_height", r.DecisionHeight),
			attr("effective_from_height", r.PendingEffectiveFrom),
			attr("returned_message_delay_ms", nMD), attr("returned_precision_ms", nP),
			attr("last_decision_height", r.LastDecisionHeight),
			attr("state_digest", fmt.Sprintf("%x", d[:8])),
		},
	}}

	log.Printf("level=info msg=finalize height=%d mode=%s hc=%.4f hs=%.4f state=%s target_md_ms=%d target_prec_ms=%d effective_md_ms=%d effective_prec_ms=%d update_decided=%t effective_from=%d",
		req.Height, app.cfg.Mode, r.HC, r.Hs, r.Reported, tMD, tP, eMD, eP, r.UpdateDecided, r.PendingEffectiveFrom)
	return resp, nil
}

func (app *EntropyChainApp) Commit(_ context.Context, _ *abcitypes.CommitRequest) (*abcitypes.CommitResponse, error) {
	return &abcitypes.CommitResponse{}, nil
}
