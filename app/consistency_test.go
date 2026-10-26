package app

import (
	"bufio"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func loadCanonical(t *testing.T) map[string]string {
	t.Helper()
	f, err := os.Open(filepath.Join("..", "experiments", "canonical.env"))
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	m := map[string]string{}
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		l := strings.TrimSpace(sc.Text())
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		kv := strings.SplitN(l, "=", 2)
		m[kv[0]] = strings.Trim(kv[1], `"`)
	}
	return m
}

func ms(t *testing.T, m map[string]string, k string) time.Duration {
	v, err := strconv.Atoi(m[k])
	if err != nil {
		t.Fatalf("%s: %v", k, err)
	}
	return time.Duration(v) * time.Millisecond
}

// The app's compiled-in defaults MUST equal the artifact's single source of truth
// (the same file the Docker and native testnet scripts read), so the genesis and
// the application can never carry contradictory Synchrony defaults.
func TestDefaultsMatchCanonicalEnv(t *testing.T) {
	m := loadCanonical(t)
	for _, mode := range []Mode{ModeFixed, ModeV1, ModeV3} {
		c, err := ConfigForMode(mode)
		if err != nil {
			t.Fatal(err)
		}
		if c.InitialMessageDelay != ms(t, m, "INITIAL_MESSAGE_DELAY_MS") || c.InitialPrecision != ms(t, m, "INITIAL_PRECISION_MS") {
			t.Fatalf("%s initial synchrony %v/%v != canonical", mode, c.InitialMessageDelay, c.InitialPrecision)
		}
		if c.MessageDelayMin != ms(t, m, "ADAPTIVE_MESSAGE_DELAY_MIN_MS") || c.MessageDelayMax != ms(t, m, "ADAPTIVE_MESSAGE_DELAY_MAX_MS") ||
			c.PrecisionMin != ms(t, m, "ADAPTIVE_PRECISION_MIN_MS") || c.PrecisionMax != ms(t, m, "ADAPTIVE_PRECISION_MAX_MS") {
			t.Fatalf("%s adaptive bounds != canonical", mode)
		}
	}
}
