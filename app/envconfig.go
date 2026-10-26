package app

import (
	"fmt"
	"strconv"
	"time"
)

// ConfigFromEnv builds the controller config from environment variables.
//
//	ENTROPYCHAIN_MODE            fixed | adaptive_v1 | adaptive_v3 (default adaptive_v3)
//	ENTROPYCHAIN_ADAPTIVE        LEGACY: true->adaptive_v3, false->fixed (used only if MODE unset)
//
// Ablation overrides (bool) applied on top of the mode preset; any use is
// logged by main so it cannot be silent:
//
//	ENTROPYCHAIN_ADAPTIVE_WEIGHTS, ENTROPYCHAIN_ADAPTIVE_EWMA,
//	ENTROPYCHAIN_ADAPTIVE_HYSTERESIS, ENTROPYCHAIN_ASYMMETRIC_DWELL,
//	ENTROPYCHAIN_SIGMOID, ENTROPYCHAIN_DERIVATIVE
//
// Initial Synchrony (must match genesis; identical across arms):
//
//	ENTROPYCHAIN_INITIAL_MESSAGE_DELAY_MS, ENTROPYCHAIN_INITIAL_PRECISION_MS
func ConfigFromEnv(getenv func(string) string) (Config, []string, error) {
	mode := Mode(getenv("ENTROPYCHAIN_MODE"))
	if mode == "" {
		mode = ModeV3
		if v := getenv("ENTROPYCHAIN_ADAPTIVE"); v != "" { // legacy compatibility only
			b, err := strconv.ParseBool(v)
			if err != nil {
				return Config{}, nil, fmt.Errorf("invalid legacy ENTROPYCHAIN_ADAPTIVE %q: %w", v, err)
			}
			if !b {
				mode = ModeFixed
			}
		}
	}
	cfg, err := ConfigForMode(mode)
	if err != nil {
		return cfg, nil, err
	}
	var applied []string
	boolOv := func(name string, dst *bool) error {
		v := getenv(name)
		if v == "" {
			return nil
		}
		b, err := strconv.ParseBool(v)
		if err != nil {
			return fmt.Errorf("invalid %s %q: %w", name, v, err)
		}
		*dst = b
		applied = append(applied, fmt.Sprintf("%s=%t", name, b))
		return nil
	}
	for _, o := range []struct {
		n string
		d *bool
	}{
		{"ENTROPYCHAIN_ADAPTIVE_WEIGHTS", &cfg.AdaptiveWeights},
		{"ENTROPYCHAIN_ADAPTIVE_EWMA", &cfg.AdaptiveEWMA},
		{"ENTROPYCHAIN_ADAPTIVE_HYSTERESIS", &cfg.AdaptiveHysteresis},
		{"ENTROPYCHAIN_ASYMMETRIC_DWELL", &cfg.AsymmetricDwell},
		{"ENTROPYCHAIN_SIGMOID", &cfg.SigmoidMapping},
		{"ENTROPYCHAIN_DERIVATIVE", &cfg.DerivativeEnabled},
	} {
		if err := boolOv(o.n, o.d); err != nil {
			return cfg, nil, err
		}
	}
	msOv := func(name string, dst *time.Duration) error {
		v := getenv(name)
		if v == "" {
			return nil
		}
		n, err := strconv.ParseInt(v, 10, 64)
		if err != nil || n <= 0 {
			return fmt.Errorf("invalid %s %q", name, v)
		}
		*dst = time.Duration(n) * time.Millisecond
		applied = append(applied, fmt.Sprintf("%s=%d", name, n))
		return nil
	}
	if err := msOv("ENTROPYCHAIN_INITIAL_MESSAGE_DELAY_MS", &cfg.InitialMessageDelay); err != nil {
		return cfg, nil, err
	}
	if err := msOv("ENTROPYCHAIN_INITIAL_PRECISION_MS", &cfg.InitialPrecision); err != nil {
		return cfg, nil, err
	}
	return cfg, applied, cfg.Validate()
}
