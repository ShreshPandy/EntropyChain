package app

import (
	"math"
	"testing"
	"time"
)

func near(a, b, eps float64) bool { return math.Abs(a-b) <= eps }

func TestHvEqualPowerIsOne(t *testing.T) {
	if v := ComputeHv([]int64{100, 100, 100, 100, 100, 100, 100}); !near(v, 1, 1e-12) {
		t.Fatalf("Hv=%v want 1", v)
	}
	if v := ComputeHv([]int64{1000, 1, 1}); v >= 0.2 {
		t.Fatalf("skewed Hv=%v should be low", v)
	}
	if ComputeHv([]int64{100}) != 0 || ComputeHv(nil) != 0 {
		t.Fatal("degenerate Hv must be 0")
	}
}

func obsOf(total, reporting int64, tally map[string]int64) *AggregatedObservation {
	return &AggregatedObservation{TotalPower: total, ReportingPower: reporting, WeightedTally: tally}
}

func TestHvoteAndConfidence(t *testing.T) {
	cfg := DefaultConfig()
	// two outcomes 50/50, full reporting -> 1.
	v, rho := ComputeHvoteConf(obsOf(700, 700, map[string]int64{"a": 350, "b": 350}), cfg, 0.9)
	if !near(v, 1, 1e-12) || !near(rho, 1, 1e-12) {
		t.Fatalf("v=%v rho=%v", v, rho)
	}
	// rho 0.6 scales the value.
	v, _ = ComputeHvoteConf(obsOf(1000, 600, map[string]int64{"a": 300, "b": 300}), cfg, 0.9)
	if !near(v, 0.6, 1e-12) {
		t.Fatalf("v=%v want 0.6", v)
	}
	// rho below RhoMin holds previous.
	v, _ = ComputeHvoteConf(obsOf(1000, 400, map[string]int64{"a": 400}), cfg, 0.123)
	if v != 0.123 {
		t.Fatalf("held=%v", v)
	}
	// single outcome -> 0 entropy.
	v, _ = ComputeHvoteConf(obsOf(700, 700, map[string]int64{"a": 700}), cfg, 0.5)
	if v != 0 {
		t.Fatalf("single outcome v=%v", v)
	}
}

func TestHvoteIterationOrderInvariant(t *testing.T) {
	cfg := DefaultConfig()
	m := map[string]int64{"a": 100, "b": 200, "c": 300, "d": 50, "e": 50}
	first, _ := ComputeHvoteConf(obsOf(700, 700, m), cfg, 0)
	for i := 0; i < 200; i++ {
		got, _ := ComputeHvoteConf(obsOf(700, 700, m), cfg, 0)
		if got != first {
			t.Fatalf("non-deterministic: %v vs %v", got, first)
		}
	}
}

func TestHLGuardAndBins(t *testing.T) {
	cfg := DefaultConfig()
	w := NewLatencyWindow(50)
	for i := 0; i < 9; i++ {
		w.Add(int64(100 + i))
	}
	if v := ComputeHL(w, cfg, 5, 0.77); v != 0.77 {
		t.Fatalf("below NLMin must hold prev, got %v", v)
	}
	// 10 samples evenly spread across 5 bins -> HL* = 1.
	w = NewLatencyWindow(50)
	for _, s := range []int64{0, 1, 20, 21, 40, 41, 60, 61, 80, 100} {
		w.Add(s)
	}
	v := ComputeHL(w, cfg, 5, 0)
	if v <= 0.9 || v > 1 {
		t.Fatalf("spread HL=%v", v)
	}
	// constant samples -> 0.
	w = NewLatencyWindow(50)
	for i := 0; i < 12; i++ {
		w.Add(500)
	}
	if ComputeHL(w, cfg, 5, 0.5) != 0 {
		t.Fatal("constant latency must give 0")
	}
}

func TestHRNineBins(t *testing.T) {
	w := NewRoundWindow(50)
	if ComputeHR(w, 8) != 0 {
		t.Fatal("empty")
	}
	for i := 0; i < 20; i++ {
		w.Add(0)
	}
	if ComputeHR(w, 8) != 0 {
		t.Fatal("all round 0 must be 0")
	}
	w = NewRoundWindow(50)
	for r := 0; r <= 8; r++ {
		w.Add(int64(r))
	}
	if v := ComputeHR(w, 8); !near(v, 1, 1e-12) {
		t.Fatalf("uniform over 9 bins = %v", v)
	}
	w = NewRoundWindow(50)
	w.Add(20) // clamps into last bin, must not panic
	_ = ComputeHR(w, 8)
}

func TestCompositeBounds(t *testing.T) {
	w := Weights{0.25, 0.25, 0.25, 0.25}
	if v := CompositeScore(1, 1, 1, 1, w); !near(v, 1, 1e-12) {
		t.Fatal(v)
	}
	if v := CompositeScore(0, 0, 0, 0, w); v != 0 {
		t.Fatal(v)
	}
}

func TestAdaptiveWeights(t *testing.T) {
	cfg := DefaultConfig()
	cfg.ReweightEvery = 10
	a := NewAdaptiveWeighting(cfg)
	// Before first reweight: uniform.
	for i := 0; i < 9; i++ {
		w := a.Observe(1, 0, float64(i%2), 0)
		if w != (Weights{0.25, 0.25, 0.25, 0.25}) {
			t.Fatalf("weights changed before cadence: %+v", w)
		}
	}
	a.Observe(1, 0, 1, 0) // 10th sample triggers reweight
	w := a.Observe(1, 0, 0, 0)
	sum := w.Alpha + w.Beta + w.Gamma + w.Delta
	if !near(sum, 1, 1e-12) {
		t.Fatalf("sum=%v", sum)
	}
	// only HL varies: raw share 1.0 clamps to 0.70 then renormalises; others clamp to 0.05.
	if !(w.Gamma > w.Alpha && w.Gamma > w.Beta && w.Gamma > w.Delta) {
		t.Fatalf("highest-variance component must dominate: %+v", w)
	}
	for _, x := range []float64{w.Alpha, w.Beta, w.Gamma, w.Delta} {
		if x <= 0 {
			t.Fatalf("non-positive weight %+v", w)
		}
	}
	// zero variance keeps weights.
	b := NewAdaptiveWeighting(cfg)
	for i := 0; i < 25; i++ {
		b.Observe(1, 0.5, 0.5, 0)
	}
	if b.current != (Weights{0.25, 0.25, 0.25, 0.25}) {
		t.Fatalf("zero variance changed weights: %+v", b.current)
	}
}

func TestFixedWeightsMode(t *testing.T) {
	cfg, _ := ConfigForMode(ModeV1)
	a := NewAdaptiveWeighting(cfg)
	for i := 0; i < 100; i++ {
		a.Observe(1, 0, float64(i%2), float64(i%3))
	}
	if a.current != (Weights{0.25, 0.25, 0.25, 0.25}) {
		t.Fatal("v1 must keep fixed weights")
	}
}

func TestWeightClampBounds(t *testing.T) {
	cfg := DefaultConfig()
	cfg.ReweightEvery = 5
	a := NewAdaptiveWeighting(cfg)
	for i := 0; i < 5; i++ {
		a.Observe(1, 0, float64(i%2), 0)
	}
	w := a.current
	if w.Gamma > cfg.WeightMax+1e-9 && !near(w.Gamma, cfg.WeightMax/(cfg.WeightMax+3*cfg.WeightMin), 1e-9) {
		t.Fatalf("clamp/renormalise wrong: %+v", w)
	}
}

func TestEWMA(t *testing.T) {
	cfg := DefaultConfig()
	s := NewSmoother(cfg)
	if hs, _, _ := s.Update(0.4); hs != 0.4 {
		t.Fatal("init")
	}
	for i := 0; i < 20; i++ {
		if hs, _, _ := s.Update(0.4); !near(hs, 0.4, 1e-12) {
			t.Fatalf("stable drift %v", hs)
		}
	}
	// sudden jump: lambda grows, hence moves faster than lambdaBase alone.
	hs, dHC, _ := s.Update(1.0)
	slow := cfg.LambdaBase*1.0 + (1-cfg.LambdaBase)*0.4
	if !(hs > slow) || !near(dHC, 0.6, 1e-12) {
		t.Fatalf("hs=%v slow=%v dHC=%v", hs, slow, dHC)
	}
	// lambda never exceeds LambdaMax.
	s = NewSmoother(cfg)
	s.Update(0)
	hs, _, _ = s.Update(1)
	if hs > cfg.LambdaMax+1e-12 {
		t.Fatalf("lambda not clipped: hs=%v", hs)
	}
}

func TestMovingAverageV1(t *testing.T) {
	cfg, _ := ConfigForMode(ModeV1)
	s := NewSmoother(cfg)
	for _, x := range []float64{0, 0, 0, 0, 0} {
		s.Update(x)
	}
	hs, _, _ := s.Update(1)
	if !near(hs, 0.2, 1e-12) { // window of 5: (0,0,0,0,1)
		t.Fatalf("MA=%v", hs)
	}
}

func TestClassifyStates(t *testing.T) {
	cfg := DefaultConfig()
	cases := map[float64]NetworkState{0: StateLow, 0.29: StateLow, 0.30: StateMedium, 0.59: StateMedium, 0.60: StateHigh, 0.79: StateHigh, 0.80: StateCritical, 1: StateCritical}
	for hc, want := range cases {
		if got := ClassifyState(hc, cfg); got != want {
			t.Fatalf("hc=%v got %v want %v", hc, got, want)
		}
	}
}

func TestHysteresisBand(t *testing.T) {
	cfg := DefaultConfig()
	var st RunningStats
	up, down := HysteresisBounds(0.6, &st, cfg)
	if !near(up, 0.65, 1e-12) || !near(down, 0.55, 1e-12) {
		t.Fatalf("fallback band %v %v", up, down)
	}
	for _, x := range []float64{0.2, 0.4, 0.6, 0.8} {
		st.Update(x)
	}
	up, down = HysteresisBounds(0.6, &st, cfg)
	if !(up > 0.6 && down < 0.6) || !near(up-0.6, 0.6-down, 1e-12) {
		t.Fatalf("band %v %v", up, down)
	}
}

func TestDwellNoOneSampleJumpAndNoise(t *testing.T) {
	cfg := DefaultConfig()
	d := NewDwellController(cfg, StateLow)
	var st RunningStats
	// A single spike must not transition.
	info := d.Step(0.95, &st)
	if info.Reported != StateLow {
		t.Fatal("one-sample jump")
	}
	d.Step(0.1, &st)
	// Noise hovering just around the boundary (inside the +/-0.05 band) never transitions.
	for i := 0; i < 50; i++ {
		x := 0.30 + 0.03*float64(1-2*(i%2))
		if r := d.Step(x, &st).Reported; r != StateLow {
			t.Fatalf("noise caused transition at i=%d", i)
		}
	}
}

func TestDwellEscalationFasterThanDeescalation(t *testing.T) {
	cfg := DefaultConfig()
	up := requiredDwell(StateLow, StateMedium, cfg)
	down := requiredDwell(StateMedium, StateLow, cfg)
	if !(down > up) {
		t.Fatalf("asym: up=%d down=%d", up, down)
	}
	two := requiredDwell(StateLow, StateHigh, cfg)
	if !(two > up) {
		t.Fatalf("severity scaling: %d vs %d", two, up)
	}
	sym := cfg
	sym.AsymmetricDwell = false
	if requiredDwell(StateMedium, StateLow, sym) != requiredDwell(StateLow, StateMedium, sym) {
		t.Fatal("symmetric mode must be symmetric")
	}
	// real escalation after dwell
	d := NewDwellController(cfg, StateLow)
	var st RunningStats
	var final DwellInfo
	n := 0
	for ; n < 200; n++ {
		final = d.Step(0.5, &st)
		if final.Reported == StateMedium {
			break
		}
	}
	if final.Reported != StateMedium || n+1 != up {
		t.Fatalf("escalated after %d steps want %d", n+1, up)
	}
	// de-escalation takes the longer dwell
	m := 0
	for ; m < 200; m++ {
		final = d.Step(0.05, &st)
		if final.Reported == StateLow {
			break
		}
	}
	if m+1 != down {
		t.Fatalf("de-escalated after %d want %d", m+1, down)
	}
}

func TestSigmoidBoundsMonotone(t *testing.T) {
	cfg := DefaultConfig()
	lo := ComputeSynchronyTarget(0, 0, cfg)
	hi := ComputeSynchronyTarget(1, 0, cfg)
	if lo.MessageDelay < cfg.MessageDelayMin || hi.MessageDelay > cfg.MessageDelayMax ||
		lo.Precision < cfg.PrecisionMin || hi.Precision > cfg.PrecisionMax {
		t.Fatalf("bounds violated %+v %+v", lo, hi)
	}
	mid := ComputeSynchronyTarget(cfg.HC0, 0, cfg)
	wantMid := cfg.MessageDelayMin + (cfg.MessageDelayMax-cfg.MessageDelayMin)/2
	if absDur(mid.MessageDelay, wantMid) > cfg.UpdateQuantum {
		t.Fatalf("HC0 midpoint %v want ~%v", mid.MessageDelay, wantMid)
	}
	prev := time.Duration(0)
	for i := 0; i <= 100; i++ {
		x := ComputeSynchronyTarget(float64(i)/100, 0, cfg)
		if x.MessageDelay < prev {
			t.Fatalf("non-monotone at %d", i)
		}
		prev = x.MessageDelay
	}
	// Extreme inputs never escape bounds.
	for _, hs := range []float64{-5, 5, math.NaN()} {
		x := ComputeSynchronyTarget(hs, 10, cfg)
		if x.MessageDelay < cfg.MessageDelayMin || x.MessageDelay > cfg.MessageDelayMax {
			t.Fatalf("hs=%v escaped: %+v", hs, x)
		}
	}
}

func TestLinearMappingV1(t *testing.T) {
	cfg, _ := ConfigForMode(ModeV1)
	x := ComputeSynchronyTarget(0.5, 0, cfg)
	want := cfg.MessageDelayMin + (cfg.MessageDelayMax-cfg.MessageDelayMin)/2
	if absDur(x.MessageDelay, want) > cfg.UpdateQuantum {
		t.Fatalf("linear mid %v want %v", x.MessageDelay, want)
	}
}

func TestDerivativeTerm(t *testing.T) {
	cfg := DefaultConfig()
	cfg.DerivativeEnabled = true
	base := ComputeSynchronyTarget(0.5, 0, cfg)
	rising := ComputeSynchronyTarget(0.5, 0.3, cfg)
	falling := ComputeSynchronyTarget(0.5, -0.3, cfg)
	if !(rising.MessageDelay > base.MessageDelay) {
		t.Fatal("rising must nudge up")
	}
	if falling != base {
		t.Fatalf("no negative anticipation: %+v vs %+v", falling, base)
	}
	huge := ComputeSynchronyTarget(0.5, 1000, cfg)
	capped := sigmoid(0.5, cfg.HC0, cfg.K) + cfg.DmaxFraction
	want := cfg.MessageDelayMin + time.Duration(capped*float64(cfg.MessageDelayMax-cfg.MessageDelayMin))
	if absDur(huge.MessageDelay, want) > cfg.UpdateQuantum {
		t.Fatalf("Dmax bound: %v want %v", huge.MessageDelay, want)
	}
	off := DefaultConfig()
	if ComputeSynchronyTarget(0.5, 0.3, off) != base {
		t.Fatal("derivative must be inert when disabled")
	}
}

func TestDecideUpdatePolicy(t *testing.T) {
	cfg := DefaultConfig()
	cur := SynchronyTarget{MessageDelay: time.Second, Precision: 500 * time.Millisecond}
	// unchanged -> no update
	if DecideSynchronyUpdate(cfg, cur, cur, 100).UpdateDecided {
		t.Fatal("unchanged target must not update")
	}
	// sub-step change -> no update
	small := SynchronyTarget{MessageDelay: time.Second + 20*time.Millisecond, Precision: 500 * time.Millisecond}
	if DecideSynchronyUpdate(cfg, cur, small, 100).UpdateDecided {
		t.Fatal("sub-step must not update")
	}
	big := SynchronyTarget{MessageDelay: 2 * time.Second, Precision: time.Second}
	if !DecideSynchronyUpdate(cfg, cur, big, 100).UpdateDecided {
		t.Fatal("changed target must update")
	}
	fixed, _ := ConfigForMode(ModeFixed)
	if DecideSynchronyUpdate(fixed, cur, big, 100).UpdateDecided {
		t.Fatal("fixed mode must never update")
	}
	cfg.MinUpdateIntervalHeights = 5
	if DecideSynchronyUpdate(cfg, cur, big, 2).UpdateDecided {
		t.Fatal("min interval ignored")
	}
}

func TestConfigValidation(t *testing.T) {
	for _, m := range []Mode{ModeFixed, ModeV1, ModeV3} {
		c, err := ConfigForMode(m)
		if err != nil {
			t.Fatal(err)
		}
		if c.InitialMessageDelay != time.Second || c.InitialPrecision != 500*time.Millisecond {
			t.Fatalf("%s: common initial synchrony must be 1s/500ms", m)
		}
		if c.MessageDelayMin != 500*time.Millisecond || c.MessageDelayMax != 3*time.Second ||
			c.PrecisionMin != 250*time.Millisecond || c.PrecisionMax != 1500*time.Millisecond {
			t.Fatalf("%s: adaptive bounds changed", m)
		}
	}
	if _, err := ConfigForMode("bogus"); err == nil {
		t.Fatal("bogus mode accepted")
	}
	c := DefaultConfig()
	c.InitialMessageDelay = 12 * time.Second
	if c.Validate() == nil {
		t.Fatal("initial outside bounds must fail")
	}
}
