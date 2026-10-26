package app

import (
	"crypto/sha256"
	"encoding/binary"
	"math"
	"time"
)

// Controller is the complete EntropyChain control state machine. It is a
// pure function of (config, validator powers, the sequence of
// (height, observation, commit round) inputs): no clocks, no randomness, no
// I/O, no map-order dependence. That is what lets every validator — and a
// replaying/restarted validator — reach bit-identical state.
//
// Synchrony bookkeeping (NOT proof of effectiveness; the proof is the RPC
// /consensus_params check):
//
//	current              what this app believes is in force for the block at
//	                     `height` (after rolling a pending update forward)
//	pending              an update RETURNED by FinalizeBlock(pendingDecision)
//	                     that takes effect at pendingDecision+1
type Controller struct {
	cfg    Config
	powers []int64

	weighting *AdaptiveWeighting
	smoother  *Smoother
	hsStats   RunningStats
	dwell     *DwellController

	latencyWindow *LatencyWindow
	roundWindow   *RoundWindow
	prevHvoteConf float64
	prevHL        float64

	current     SynchronyTarget
	currentFrom int64

	havePending     bool
	pending         SynchronyTarget
	pendingDecision int64
	lastDecision    int64 // 0 = never

	lastHeight int64
	last       StepResult
}

func NewController(cfg Config, powers []int64, initialHeight int64) *Controller {
	if initialHeight < 1 {
		initialHeight = 1
	}
	return &Controller{
		cfg:           cfg,
		powers:        append([]int64(nil), powers...),
		weighting:     NewAdaptiveWeighting(cfg),
		smoother:      NewSmoother(cfg),
		dwell:         NewDwellController(cfg, StateLow),
		latencyWindow: NewLatencyWindow(50),
		roundWindow:   NewRoundWindow(50),
		current: SynchronyTarget{
			MessageDelay: cfg.InitialMessageDelay,
			Precision:    cfg.InitialPrecision,
		},
		currentFrom: initialHeight,
	}
}

// StepResult is the full per-height telemetry record.
type StepResult struct {
	Height int64

	Hv, HvoteConf, HL, HR float64
	Rho                   float64
	ObsLatencySamples     int64 // validators reporting a latency sample this height
	LatencyWindowLen      int   // samples in the HL window (NL)
	MedianLatencyMs       int64
	CommitRound           int32
	AggValid              bool

	Weights Weights
	HC, Hs  float64
	DHCdt   float64
	DHsdt   float64

	DwellInfo

	Target SynchronyTarget

	// Effective-state bookkeeping.
	EffectiveNow         SynchronyTarget // in force for this height's block
	EffectiveFromNow     int64
	PreviousEffective    SynchronyTarget // in force at the previous height
	UpdateDecided        bool            // FinalizeBlock(this height) RETURNS an update
	DecisionHeight       int64           // == Height if UpdateDecided else 0
	PendingEffectiveFrom int64           // Height+1 if UpdateDecided else 0
	NewSynchrony         SynchronyTarget // the values returned (valid iff UpdateDecided)
	LastDecisionHeight   int64
}

// Step advances the controller by one finalized block.
func (c *Controller) Step(height int64, obs *AggregatedObservation, aggValid bool, commitRound int32) StepResult {
	prevEffective := c.current
	// Roll a previously decided update into effect at its H+1.
	if c.havePending && c.pendingDecision+1 <= height {
		c.current = c.pending
		c.currentFrom = c.pendingDecision + 1
		c.havePending = false
	}

	hv := ComputeHv(c.powers)
	hvoteConf, rho := ComputeHvoteConf(obs, c.cfg, c.prevHvoteConf)
	c.prevHvoteConf = hvoteConf
	if obs.NumLatencySamples > 0 {
		c.latencyWindow.Add(obs.MedianLatencyMs)
	}
	hl := ComputeHL(c.latencyWindow, c.cfg, 5, c.prevHL)
	c.prevHL = hl
	c.roundWindow.Add(int64(commitRound))
	hr := ComputeHR(c.roundWindow, 8)

	w := c.weighting.Observe(hv, hvoteConf, hl, hr)
	hc := CompositeScore(hv, hvoteConf, hl, hr, w)
	hs, dHC, dHs := c.smoother.Update(hc)

	di := c.dwell.Step(hs, &c.hsStats)
	c.hsStats.Update(hs)

	target := ComputeSynchronyTarget(hs, dHs, c.cfg)
	since := int64(math.MaxInt32)
	if c.lastDecision > 0 {
		since = height - c.lastDecision
	}
	dec := DecideSynchronyUpdate(c.cfg, c.current, target, since)

	r := StepResult{
		Height: height,
		Hv:     hv, HvoteConf: hvoteConf, HL: hl, HR: hr, Rho: rho,
		ObsLatencySamples: obs.NumLatencySamples, LatencyWindowLen: c.latencyWindow.Len(),
		MedianLatencyMs: obs.MedianLatencyMs, CommitRound: commitRound, AggValid: aggValid,
		Weights: w, HC: hc, Hs: hs, DHCdt: dHC, DHsdt: dHs,
		DwellInfo: di, Target: target,
		EffectiveNow: c.current, EffectiveFromNow: c.currentFrom, PreviousEffective: prevEffective,
	}
	if dec.UpdateDecided {
		c.havePending = true
		c.pending = dec.Target
		c.pendingDecision = height
		c.lastDecision = height
		r.UpdateDecided = true
		r.DecisionHeight = height
		r.PendingEffectiveFrom = height + 1
		r.NewSynchrony = dec.Target
	}
	r.LastDecisionHeight = c.lastDecision
	c.lastHeight = height
	c.last = r
	return r
}

func (c *Controller) Last() StepResult { return c.last }

// Digest is a SHA-256 over every piece of replicated controller state, with
// floats quantised to 1e-9. It is returned as the block's AppHash, so a
// validator whose controller state ever diverged (restart bug, platform
// float difference) produces a different AppHash and halts loudly instead of
// silently disagreeing about Synchrony.
func (c *Controller) Digest() [32]byte {
	h := sha256.New()
	pi := func(v int64) { var b [8]byte; binary.BigEndian.PutUint64(b[:], uint64(v)); h.Write(b[:]) }
	pf := func(v float64) { pi(int64(math.Round(v * 1e9))) }
	pb := func(v bool) {
		if v {
			pi(1)
		} else {
			pi(0)
		}
	}
	pd := func(d time.Duration) { pi(int64(d)) }
	pi(c.lastHeight)
	pf(c.last.HC)
	pf(c.last.Hs)
	pf(c.prevHvoteConf)
	pf(c.prevHL)
	for _, v := range c.weighting.hv.values {
		pf(v)
	}
	for _, v := range c.weighting.hvote.values {
		pf(v)
	}
	for _, v := range c.weighting.hl.values {
		pf(v)
	}
	for _, v := range c.weighting.hr.values {
		pf(v)
	}
	pf(c.weighting.current.Alpha)
	pf(c.weighting.current.Beta)
	pf(c.weighting.current.Gamma)
	pf(c.weighting.current.Delta)
	pi(int64(c.weighting.heightsSinceReweight))
	pf(c.smoother.value)
	pf(c.smoother.prevHC)
	pb(c.smoother.initialized)
	for _, v := range c.smoother.recent {
		pf(v)
	}
	pi(c.hsStats.n)
	pf(c.hsStats.mean)
	pf(c.hsStats.m2)
	pi(int64(c.dwell.reportedState))
	pi(int64(c.dwell.pendingTarget))
	pi(int64(c.dwell.counter))
	for _, v := range c.latencyWindow.samples {
		pi(v)
	}
	for _, v := range c.roundWindow.samples {
		pi(v)
	}
	pd(c.current.MessageDelay)
	pd(c.current.Precision)
	pi(c.currentFrom)
	pb(c.havePending)
	pd(c.pending.MessageDelay)
	pd(c.pending.Precision)
	pi(c.pendingDecision)
	pi(c.lastDecision)
	var out [32]byte
	copy(out[:], h.Sum(nil))
	return out
}
