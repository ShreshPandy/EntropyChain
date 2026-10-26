package app

import (
	"fmt"
	"math"
	"sort"
	"time"
)

// =========================================================================
// Config — every tunable named in the design document, with the doc's own
// "initial experimental choice" as the default. None of these are claimed
// to be optimal; see Section 17.
// =========================================================================

// Mode selects the controller arm of the matched experiment.
type Mode string

const (
	// ModeFixed: fixed CometBFT baseline. The v3 telemetry pipeline still runs
	// (entropy is computed for analysis) but NO ConsensusParamUpdates is ever
	// returned; Synchrony stays at the common initial value.
	ModeFixed Mode = "fixed"
	// ModeV1: original controller formulation — fixed weights, simple moving
	// average, fixed +/-0.05 hysteresis band, symmetric dwell, linear timing
	// map, no derivative. Mapped onto the SAME Synchrony mechanism as v3.
	ModeV1 Mode = "adaptive_v1"
	// ModeV3: variance-adaptive weights, adaptive EWMA, statistical
	// hysteresis, asymmetric severity-scaled dwell, sigmoid map, optional
	// bounded derivative term.
	ModeV3 Mode = "adaptive_v3"
)

type Config struct {
	// Mode: fixed | adaptive_v1 | adaptive_v3. Only the latter two ever
	// return ConsensusParamUpdates (see UpdatesEnabled).
	Mode Mode

	// --- feature switches (ablation support; presets in ConfigForMode) ----
	AdaptiveWeights    bool // variance-adaptive weights (false: fixed 0.25 each)
	AdaptiveEWMA       bool // adaptive-lambda EWMA (false: simple moving average of MAWindow)
	AdaptiveHysteresis bool // sigma-derived band (false: fixed +/-FixedHysteresis)
	AsymmetricDwell    bool // de-escalation slower than escalation
	SigmoidMapping     bool // sigmoid timing map (false: linear in Hs)
	DerivativeEnabled  bool // bounded anticipation term (explicit flag, default off)

	MAWindow        int     // moving-average length when AdaptiveEWMA=false (m~5, v1)
	FixedHysteresis float64 // band half-width when AdaptiveHysteresis=false

	// Section 3.2 / 3.3 minimum-reliability gates.
	RhoMin float64 // minimum reporting-power fraction to trust Hvote*,conf this height
	NLMin  int64   // minimum latency sample count to trust HL* this height

	// Section 3.5 adaptive weighting.
	VarianceWindow int     // Wv: rolling window length, in heights, for component variance
	ReweightEvery  int     // re-weight on a slower cadence than per-block, in heights
	WeightMin      float64 // shared lower clamp
	WeightMax      float64 // shared upper clamp

	// Section 5.2 EWMA.
	LambdaBase float64
	Kappa      float64
	LambdaMin  float64
	LambdaMax  float64

	// Section 5.3 hysteresis.
	HysteresisC float64 // band half-width in std-devs of Hs(t)

	// Section 5.4 dwell-time.
	DwellBase          int
	DwellAsymmetryMu   float64
	DeescalationFactor float64

	// Section 5.1 sigmoid timing map.
	HC0 float64
	K   float64

	// Common INITIAL effective Synchrony for fixed, v1 and v3 (matched
	// experiment). InitChain verifies genesis carries exactly these values.
	InitialMessageDelay time.Duration
	InitialPrecision    time.Duration

	// Hard bounds of the adaptive envelope.
	MessageDelayMin time.Duration
	MessageDelayMax time.Duration
	PrecisionMin    time.Duration
	PrecisionMax    time.Duration

	// Update policy (DOCUMENTED ADDITION, see README "Update policy"): the
	// target is quantised to UpdateQuantum (guards against float last-digit
	// divergence) and a ConsensusParamUpdates is only decided when the target
	// moved by >= MinUpdateStep in either field (or snaps onto a bound), and
	// at least MinUpdateIntervalHeights after the previous decision.
	UpdateQuantum            time.Duration
	MinUpdateStep            time.Duration
	MinUpdateIntervalHeights int64

	// Section 5.5 derivative term.
	Kd           float64
	DmaxFraction float64 // cap on added sigmoid-fraction

	// Section 4 thresholds.
	ThresholdLow    float64
	ThresholdMedium float64
	ThresholdHigh   float64
}

// UpdatesEnabled reports whether this mode may return ConsensusParamUpdates.
func (c Config) UpdatesEnabled() bool { return c.Mode == ModeV1 || c.Mode == ModeV3 }

// DefaultConfig returns the v3 research defaults (Mode = adaptive_v3).
func DefaultConfig() Config {
	return Config{
		Mode:               ModeV3,
		AdaptiveWeights:    true,
		AdaptiveEWMA:       true,
		AdaptiveHysteresis: true,
		AsymmetricDwell:    true,
		SigmoidMapping:     true,
		DerivativeEnabled:  false,
		MAWindow:           5,
		FixedHysteresis:    0.05,

		RhoMin:         0.50,
		NLMin:          10,
		VarianceWindow: 40,
		ReweightEvery:  40,
		WeightMin:      0.05,
		WeightMax:      0.70,

		LambdaBase: 0.2,
		Kappa:      2.0,
		LambdaMin:  0.05,
		LambdaMax:  0.6,

		HysteresisC: 0.75,

		DwellBase:          5,
		DwellAsymmetryMu:   0.5,
		DeescalationFactor: 2.0,

		HC0: 0.6,
		K:   10,

		InitialMessageDelay: 1 * time.Second,
		InitialPrecision:    500 * time.Millisecond,

		MessageDelayMin: 500 * time.Millisecond,
		MessageDelayMax: 3 * time.Second,
		PrecisionMin:    250 * time.Millisecond,
		PrecisionMax:    1500 * time.Millisecond,

		UpdateQuantum:            10 * time.Millisecond,
		MinUpdateStep:            50 * time.Millisecond,
		MinUpdateIntervalHeights: 1,

		Kd:           0.1,
		DmaxFraction: 0.15,

		ThresholdLow:    0.30,
		ThresholdMedium: 0.60,
		ThresholdHigh:   0.80,
	}
}

// ConfigForMode returns the preset for a controller arm.
func ConfigForMode(m Mode) (Config, error) {
	c := DefaultConfig()
	switch m {
	case ModeV3:
	case ModeFixed:
		// Same v3 telemetry pipeline, but UpdatesEnabled() is false.
		c.Mode = ModeFixed
	case ModeV1:
		c.Mode = ModeV1
		c.AdaptiveWeights = false
		c.AdaptiveEWMA = false
		c.AdaptiveHysteresis = false
		c.AsymmetricDwell = false
		c.SigmoidMapping = false
		c.DerivativeEnabled = false
	default:
		return c, fmt.Errorf("unknown mode %q (want fixed|adaptive_v1|adaptive_v3)", m)
	}
	return c, c.Validate()
}

// Validate checks internal consistency, including that the common initial
// Synchrony lies inside the adaptive envelope.
func (c Config) Validate() error {
	if c.InitialMessageDelay < c.MessageDelayMin || c.InitialMessageDelay > c.MessageDelayMax {
		return fmt.Errorf("initial MessageDelay %v outside [%v,%v]", c.InitialMessageDelay, c.MessageDelayMin, c.MessageDelayMax)
	}
	if c.InitialPrecision < c.PrecisionMin || c.InitialPrecision > c.PrecisionMax {
		return fmt.Errorf("initial Precision %v outside [%v,%v]", c.InitialPrecision, c.PrecisionMin, c.PrecisionMax)
	}
	if c.UpdateQuantum <= 0 || c.MinUpdateStep <= 0 || c.MinUpdateIntervalHeights < 1 {
		return fmt.Errorf("invalid update policy")
	}
	if c.VarianceWindow < 2 || c.ReweightEvery < 1 || c.MAWindow < 1 {
		return fmt.Errorf("invalid window settings")
	}
	return nil
}

// =========================================================================
// Section 3: composite entropy components (pure, deterministic)
//
// Determinism rules applied everywhere below: no map iteration feeds a float
// sum (callers pass sorted slices / sorted keys), and no wall-clock or
// randomness is used.
// =========================================================================

func shannonEntropyBits(probs []float64) float64 {
	h := 0.0
	for _, p := range probs {
		if p <= 0 {
			continue
		}
		h -= p * math.Log2(p)
	}
	return h
}

func normalize(h float64, numOutcomes int) float64 {
	if numOutcomes < 2 {
		return 0
	}
	v := h / math.Log2(float64(numOutcomes))
	if v < 0 {
		return 0
	}
	if v > 1 {
		return 1
	}
	return v
}

// ComputeHv: Section 3.1 validator voting-power distribution entropy,
// normalised by log2(N). It is a power-distribution measure, NOT live
// availability. powers MUST be in a deterministic order (sorted by address).
func ComputeHv(powers []int64) float64 {
	total := int64(0)
	for _, w := range powers {
		total += w
	}
	if total <= 0 || len(powers) < 2 {
		return 0
	}
	probs := make([]float64, len(powers))
	for i, w := range powers {
		probs[i] = float64(w) / float64(total)
	}
	return normalize(shannonEntropyBits(probs), len(powers))
}

// ComputeHvoteConf: Section 3.2. Holds prevValue when rho < RhoMin.
// The tally keys are iterated in sorted order. NOTE: |B| is the number of
// distinct outcomes observed (see README "Known limitation: Hvote").
func ComputeHvoteConf(obs *AggregatedObservation, cfg Config, prevValue float64) (value float64, rho float64) {
	rho = obs.ReportingFraction()
	if rho < cfg.RhoMin || obs.ReportingPower <= 0 {
		return prevValue, rho
	}
	keys := make([]string, 0, len(obs.WeightedTally))
	for k := range obs.WeightedTally {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	probs := make([]float64, 0, len(keys))
	for _, k := range keys {
		power := obs.WeightedTally[k]
		if power <= 0 {
			continue
		}
		probs = append(probs, float64(power)/float64(obs.ReportingPower))
	}
	raw := normalize(shannonEntropyBits(probs), len(probs))
	return rho * raw, rho
}

// LatencyWindow: ring buffer of recent per-height network-median latencies.
type LatencyWindow struct {
	samples  []int64
	capacity int
}

func NewLatencyWindow(capacity int) *LatencyWindow { return &LatencyWindow{capacity: capacity} }

func (w *LatencyWindow) Add(v int64) {
	w.samples = append(w.samples, v)
	if len(w.samples) > w.capacity {
		w.samples = w.samples[len(w.samples)-w.capacity:]
	}
}
func (w *LatencyWindow) Len() int { return len(w.samples) }

// ComputeHL: Section 3.3, K equal-width bins over the window's [min,max];
// holds prevValue until the window has NLMin samples.
func ComputeHL(w *LatencyWindow, cfg Config, bins int, prevValue float64) float64 {
	if int64(len(w.samples)) < cfg.NLMin {
		return prevValue
	}
	minV, maxV := w.samples[0], w.samples[0]
	for _, s := range w.samples {
		if s < minV {
			minV = s
		}
		if s > maxV {
			maxV = s
		}
	}
	if maxV == minV {
		return 0
	}
	counts := make([]int64, bins)
	span := float64(maxV - minV)
	for _, s := range w.samples {
		idx := int(float64(s-minV) / span * float64(bins))
		if idx >= bins {
			idx = bins - 1
		}
		counts[idx]++
	}
	probs := make([]float64, bins)
	n := float64(len(w.samples))
	for i, c := range counts {
		probs[i] = float64(c) / n
	}
	return normalize(shannonEntropyBits(probs), bins)
}

// RoundWindow: recent per-height commit rounds for Section 3.4's HR.
type RoundWindow struct {
	samples  []int64
	capacity int
}

func NewRoundWindow(capacity int) *RoundWindow { return &RoundWindow{capacity: capacity} }

func (w *RoundWindow) Add(round int64) {
	w.samples = append(w.samples, round)
	if len(w.samples) > w.capacity {
		w.samples = w.samples[len(w.samples)-w.capacity:]
	}
}

// ComputeHR: exact-round bins 0..maxRoundBin (9 bins when maxRoundBin=8;
// rounds >= maxRoundBin share the last bin).
func ComputeHR(w *RoundWindow, maxRoundBin int) float64 {
	if len(w.samples) == 0 {
		return 0
	}
	bins := maxRoundBin + 1
	counts := make([]int64, bins)
	for _, r := range w.samples {
		idx := int(r)
		if idx >= bins {
			idx = bins - 1
		}
		if idx < 0 {
			idx = 0
		}
		counts[idx]++
	}
	probs := make([]float64, bins)
	n := float64(len(w.samples))
	for i, c := range counts {
		probs[i] = float64(c) / n
	}
	return normalize(shannonEntropyBits(probs), bins)
}

// =========================================================================
// Section 3.5: variance-informed adaptive weighting
// =========================================================================

type componentHistory struct {
	values []float64
	cap    int
}

func (c *componentHistory) add(v float64) {
	c.values = append(c.values, v)
	if len(c.values) > c.cap {
		c.values = c.values[len(c.values)-c.cap:]
	}
}

func (c *componentHistory) variance() float64 {
	n := len(c.values)
	if n < 2 {
		return 0
	}
	mean := 0.0
	for _, v := range c.values {
		mean += v
	}
	mean /= float64(n)
	ss := 0.0
	for _, v := range c.values {
		d := v - mean
		ss += d * d
	}
	return ss / float64(n-1)
}

type Weights struct{ Alpha, Beta, Gamma, Delta float64 }

// AdaptiveWeighting: variance-proportional weights, clamped then
// renormalised, recomputed every ReweightEvery heights. With
// cfg.AdaptiveWeights=false it always returns the fixed uniform weights.
type AdaptiveWeighting struct {
	hv, hvote, hl, hr    componentHistory
	current              Weights
	heightsSinceReweight int
	cfg                  Config
}

func NewAdaptiveWeighting(cfg Config) *AdaptiveWeighting {
	mk := func() componentHistory { return componentHistory{cap: cfg.VarianceWindow} }
	return &AdaptiveWeighting{
		hv: mk(), hvote: mk(), hl: mk(), hr: mk(),
		current: Weights{Alpha: 0.25, Beta: 0.25, Gamma: 0.25, Delta: 0.25},
		cfg:     cfg,
	}
}

// Observe returns the weights to use for THIS height (those in force before
// this sample was added) and then feeds the sample in.
func (a *AdaptiveWeighting) Observe(hv, hvote, hl, hr float64) Weights {
	w := a.current
	if !a.cfg.AdaptiveWeights {
		return w
	}
	a.hv.add(hv)
	a.hvote.add(hvote)
	a.hl.add(hl)
	a.hr.add(hr)
	a.heightsSinceReweight++
	if a.heightsSinceReweight >= a.cfg.ReweightEvery {
		a.heightsSinceReweight = 0
		a.recompute()
	}
	return w
}

func clampF(x, lo, hi float64) float64 {
	if x < lo {
		return lo
	}
	if x > hi {
		return hi
	}
	return x
}

func (a *AdaptiveWeighting) recompute() {
	vv, vvote, vl, vr := a.hv.variance(), a.hvote.variance(), a.hl.variance(), a.hr.variance()
	sum := vv + vvote + vl + vr
	if sum <= 0 {
		return // zero variance everywhere: keep current weights
	}
	alpha := clampF(vv/sum, a.cfg.WeightMin, a.cfg.WeightMax)
	beta := clampF(vvote/sum, a.cfg.WeightMin, a.cfg.WeightMax)
	gamma := clampF(vl/sum, a.cfg.WeightMin, a.cfg.WeightMax)
	delta := clampF(vr/sum, a.cfg.WeightMin, a.cfg.WeightMax)
	t := alpha + beta + gamma + delta
	a.current = Weights{Alpha: alpha / t, Beta: beta / t, Gamma: gamma / t, Delta: delta / t}
}

// CompositeScore: HC = alpha*Hv + beta*Hvote_conf + gamma*HL + delta*HR, in [0,1].
func CompositeScore(hv, hvote, hl, hr float64, w Weights) float64 {
	return clampF(w.Alpha*hv+w.Beta*hvote+w.Gamma*hl+w.Delta*hr, 0, 1)
}

// =========================================================================
// Section 5.2: smoothing. v3: adaptive-lambda EWMA. v1: simple moving average.
// =========================================================================

type Smoother struct {
	value       float64
	prevValue   float64
	initialized bool
	prevHC      float64
	recent      []float64 // moving-average window (v1)
	cfg         Config
}

func NewSmoother(cfg Config) *Smoother { return &Smoother{cfg: cfg} }

// Update returns (Hs(t), dHC/dt, dHs/dt), derivatives per height (dt=1).
// dHC/dt (raw) drives lambda_t; dHs/dt is the Section 5.5 anticipation input.
func (e *Smoother) Update(hc float64) (hs, dHCdt, dHsdt float64) {
	if !e.initialized {
		e.value, e.prevValue, e.prevHC, e.initialized = hc, hc, hc, true
		e.recent = []float64{hc}
		return hc, 0, 0
	}
	dHCdt = hc - e.prevHC
	e.prevValue = e.value
	if e.cfg.AdaptiveEWMA {
		lambda := clampF(e.cfg.LambdaBase*(1+e.cfg.Kappa*math.Abs(dHCdt)), e.cfg.LambdaMin, e.cfg.LambdaMax)
		e.value = lambda*hc + (1-lambda)*e.value
	} else {
		e.recent = append(e.recent, hc)
		if len(e.recent) > e.cfg.MAWindow {
			e.recent = e.recent[len(e.recent)-e.cfg.MAWindow:]
		}
		sum := 0.0
		for _, v := range e.recent {
			sum += v
		}
		e.value = sum / float64(len(e.recent))
	}
	e.prevHC = hc
	return e.value, dHCdt, e.value - e.prevValue
}
func (e *Smoother) Value() float64 { return e.value }

// =========================================================================
// Section 4: state classification
// =========================================================================

type NetworkState int

const (
	StateLow NetworkState = iota
	StateMedium
	StateHigh
	StateCritical
)

func (s NetworkState) String() string {
	switch s {
	case StateLow:
		return "LOW"
	case StateMedium:
		return "MEDIUM"
	case StateHigh:
		return "HIGH"
	case StateCritical:
		return "CRITICAL"
	}
	return "UNKNOWN"
}

func ClassifyState(hc float64, cfg Config) NetworkState {
	switch {
	case hc < cfg.ThresholdLow:
		return StateLow
	case hc < cfg.ThresholdMedium:
		return StateMedium
	case hc < cfg.ThresholdHigh:
		return StateHigh
	}
	return StateCritical
}

// boundaryBetween returns the threshold separating state k from k+1.
func boundaryBetween(k NetworkState, cfg Config) float64 {
	switch k {
	case StateLow:
		return cfg.ThresholdLow
	case StateMedium:
		return cfg.ThresholdMedium
	}
	return cfg.ThresholdHigh
}

// =========================================================================
// Section 5.3: hysteresis bounds
// =========================================================================

// RunningStats: Welford online mean/variance of Hs(t).
type RunningStats struct {
	n    int64
	mean float64
	m2   float64
}

func (r *RunningStats) Update(x float64) {
	r.n++
	d := x - r.mean
	r.mean += d / float64(r.n)
	r.m2 += d * (x - r.mean)
}

func (r *RunningStats) StdDev() float64 {
	if r.n < 2 {
		return 0
	}
	return math.Sqrt(r.m2 / float64(r.n-1))
}

// HysteresisBounds returns (Hup, Hdown) = boundary +/- c*sigma_H. With
// fewer than 2 observations (or AdaptiveHysteresis=false) the fixed
// +/-FixedHysteresis band is used.
func HysteresisBounds(boundary float64, stats *RunningStats, cfg Config) (up, down float64) {
	if !cfg.AdaptiveHysteresis || stats.n < 2 {
		return boundary + cfg.FixedHysteresis, boundary - cfg.FixedHysteresis
	}
	sigma := stats.StdDev()
	return boundary + cfg.HysteresisC*sigma, boundary - cfg.HysteresisC*sigma
}

// =========================================================================
// Section 5.4: dwell-gated state machine
// =========================================================================

// DwellInfo is the observable state of one DwellController.Step.
type DwellInfo struct {
	Raw        NetworkState
	Reported   NetworkState
	HysUp      float64 // Hup of the boundary just above the reported state
	HysDown    float64 // Hdown of the boundary just below the reported state
	Counter    int
	Required   int
	Transition NetworkState // candidate target (== Reported when none)
}

type DwellController struct {
	reportedState NetworkState
	counter       int
	pendingTarget NetworkState
	cfg           Config
}

func NewDwellController(cfg Config, initial NetworkState) *DwellController {
	return &DwellController{reportedState: initial, pendingTarget: initial, cfg: cfg}
}

// requiredDwell: D(s->s') = Dbase*(1+mu*|s'-s|); de-escalation additionally
// multiplied by DeescalationFactor when cfg.AsymmetricDwell.
func requiredDwell(from, to NetworkState, cfg Config) int {
	levels := math.Abs(float64(to) - float64(from))
	d := float64(cfg.DwellBase) * (1 + cfg.DwellAsymmetryMu*levels)
	if cfg.AsymmetricDwell && to < from {
		d *= cfg.DeescalationFactor
	}
	return int(math.Ceil(d))
}

// Step: hs is the smoothed entropy; stats is the running statistics of Hs
// BEFORE this sample is added (the caller adds it afterwards).
//
// Hysteresis semantic (corrects a boundary-selection bug in the supplied
// code, see AUDIT/CHANGELOG): leaving the reported state s upward requires
// Hs > T(s,s+1) + c*sigma; leaving downward requires Hs < T(s-1,s) - c*sigma.
// The raw classification of Hs then names the candidate target state, which
// must additionally persist for the required dwell.
func (d *DwellController) Step(hs float64, stats *RunningStats) DwellInfo {
	raw := ClassifyState(hs, d.cfg)
	info := DwellInfo{Raw: raw}
	var up, down float64
	haveUp, haveDown := d.reportedState < StateCritical, d.reportedState > StateLow
	if haveUp {
		up, _ = HysteresisBounds(boundaryBetween(d.reportedState, d.cfg), stats, d.cfg)
		info.HysUp = up
	}
	if haveDown {
		_, down = HysteresisBounds(boundaryBetween(d.reportedState-1, d.cfg), stats, d.cfg)
		info.HysDown = down
	}

	target := d.reportedState
	if raw > d.reportedState && haveUp && hs > up {
		target = raw
	} else if raw < d.reportedState && haveDown && hs < down {
		target = raw
	}

	if target == d.reportedState {
		d.counter = 0
		d.pendingTarget = d.reportedState
	} else {
		if target != d.pendingTarget {
			d.pendingTarget = target
			d.counter = 1
		} else {
			d.counter++
		}
		if d.counter >= requiredDwell(d.reportedState, target, d.cfg) {
			info.Required = requiredDwell(d.reportedState, target, d.cfg)
			info.Counter = d.counter
			info.Transition = target
			d.reportedState = target
			d.counter = 0
			d.pendingTarget = target
			info.Reported = d.reportedState
			return info
		}
	}
	info.Reported = d.reportedState
	info.Counter = d.counter
	info.Transition = d.pendingTarget
	if d.pendingTarget != d.reportedState {
		info.Required = requiredDwell(d.reportedState, d.pendingTarget, d.cfg)
	}
	return info
}

// =========================================================================
// Section 5.1 / 5.5: timing map -> Synchrony target
// =========================================================================

func sigmoid(hc, hc0, k float64) float64 { return 1.0 / (1.0 + math.Exp(-k*(hc-hc0))) }

type SynchronyTarget struct {
	MessageDelay time.Duration
	Precision    time.Duration
	SigmoidFrac  float64 // fraction in [0,1] used for logging/plots
}

func quantize(d, q time.Duration) time.Duration {
	if q <= 0 {
		return d
	}
	return (d + q/2) / q * q
}

// ComputeSynchronyTarget maps Hs (and optionally dHs/dt) to a bounded,
// quantised Synchrony target. v3: sigmoid(Hs); v1: linear in Hs. The
// derivative term is clipped to [0,DmaxFraction] and only nudges the target.
func ComputeSynchronyTarget(hs, dHsdt float64, cfg Config) SynchronyTarget {
	var frac float64
	if cfg.SigmoidMapping {
		frac = sigmoid(hs, cfg.HC0, cfg.K)
	} else {
		frac = clampF(hs, 0, 1)
	}
	if cfg.DerivativeEnabled {
		frac += clampF(cfg.Kd*dHsdt, 0, cfg.DmaxFraction)
	}
	frac = clampF(frac, 0, 1)
	lerp := func(lo, hi time.Duration) time.Duration {
		v := lo + time.Duration(frac*float64(hi-lo))
		v = quantize(v, cfg.UpdateQuantum)
		if v < lo {
			v = lo
		}
		if v > hi {
			v = hi
		}
		return v
	}
	return SynchronyTarget{
		MessageDelay: lerp(cfg.MessageDelayMin, cfg.MessageDelayMax),
		Precision:    lerp(cfg.PrecisionMin, cfg.PrecisionMax),
		SigmoidFrac:  frac,
	}
}

func absDur(a, b time.Duration) time.Duration {
	if a > b {
		return a - b
	}
	return b - a
}

// SynchronyChanged: true when next differs from prev by >= MinUpdateStep in a
// field, or next sits on a bound that prev does not.
func SynchronyChanged(prev, next SynchronyTarget, cfg Config) bool {
	snap := func(p, n, lo, hi time.Duration) bool { return p != n && (n == lo || n == hi) }
	return absDur(prev.MessageDelay, next.MessageDelay) >= cfg.MinUpdateStep ||
		absDur(prev.Precision, next.Precision) >= cfg.MinUpdateStep ||
		snap(prev.MessageDelay, next.MessageDelay, cfg.MessageDelayMin, cfg.MessageDelayMax) ||
		snap(prev.Precision, next.Precision, cfg.PrecisionMin, cfg.PrecisionMax)
}

type SynchronyDecision struct {
	UpdateDecided bool
	Target        SynchronyTarget
}

// DecideSynchronyUpdate is the single gate deciding whether FinalizeBlock
// returns a ConsensusParamUpdates. It knows nothing about effectiveness (an
// H+1 fact). sinceLastDecision = heights since the previous decision.
func DecideSynchronyUpdate(cfg Config, current, target SynchronyTarget, sinceLastDecision int64) SynchronyDecision {
	decided := cfg.UpdatesEnabled() &&
		sinceLastDecision >= cfg.MinUpdateIntervalHeights &&
		SynchronyChanged(current, target, cfg)
	return SynchronyDecision{UpdateDecided: decided, Target: target}
}
