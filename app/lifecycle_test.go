package app

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func mkCfg(t *testing.T, m Mode) Config {
	c, err := ConfigForMode(m)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

var gen1 = []byte(`{"chain_id":"x"}`)

func TestFreshHomeIsMarkedThenResumeAllowed(t *testing.T) {
	home := t.TempDir()
	_, fresh, err := CheckOrCreateChainMeta(home, mkCfg(t, ModeV3), gen1, false, time.Now())
	if err != nil || !fresh {
		t.Fatalf("fresh: %v %v", fresh, err)
	}
	if _, err := os.Stat(filepath.Join(home, ChainMetaFile)); err != nil {
		t.Fatal("marker not written")
	}
	_, fresh, err = CheckOrCreateChainMeta(home, mkCfg(t, ModeV3), gen1, false, time.Now())
	if err != nil || fresh {
		t.Fatalf("resume with identical config must be allowed: %v fresh=%v", err, fresh)
	}
}

func TestModeChangeOnExistingDatabaseIsRefused(t *testing.T) {
	home := t.TempDir()
	if _, _, err := CheckOrCreateChainMeta(home, mkCfg(t, ModeV3), gen1, false, time.Now()); err != nil {
		t.Fatal(err)
	}
	for _, m := range []Mode{ModeFixed, ModeV1} {
		_, _, err := CheckOrCreateChainMeta(home, mkCfg(t, m), gen1, false, time.Now())
		var le *ErrLifecycle
		if !errors.As(err, &le) {
			t.Fatalf("mode %s must be refused, got %v", m, err)
		}
	}
	// ablation override on the same mode is also a configuration change
	c := mkCfg(t, ModeV3)
	c.DerivativeEnabled = true
	if _, _, err := CheckOrCreateChainMeta(home, c, gen1, false, time.Now()); err == nil {
		t.Fatal("ablation change accepted on existing database")
	}
	if _, _, err := CheckOrCreateChainMeta(home, mkCfg(t, ModeV3), []byte(`{"chain_id":"y"}`), false, time.Now()); err == nil {
		t.Fatal("different genesis accepted")
	}
}

func TestUnmarkedExistingDatabaseRefusedUnlessAdopted(t *testing.T) {
	home := t.TempDir()
	if err := os.MkdirAll(filepath.Join(home, "data", "blockstore.db"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, _, err := CheckOrCreateChainMeta(home, mkCfg(t, ModeFixed), gen1, false, time.Now()); err == nil {
		t.Fatal("unmarked existing DB accepted silently")
	}
	m, _, err := CheckOrCreateChainMeta(home, mkCfg(t, ModeFixed), gen1, true, time.Now())
	if err != nil || !m.Adopted {
		t.Fatalf("explicit adoption failed: %v %+v", err, m)
	}
}

// Documents the ROOT CAUSE: the same first block yields different AppHash digests under fixed vs adaptive_v3
// because the digest commits to the pending Synchrony decision that only adaptive modes make.
func TestAppHashDependsOnControllerModeAfterFirstBlock(t *testing.T) {
	vals, _, ups := testSet(t, 4)
	a3 := newInitApp(t, ModeV3, ups)
	af := newInitApp(t, ModeFixed, ups)
	r3 := driveBlock(t, a3, vals, 1, 0, 0)
	rf := driveBlock(t, af, vals, 1, 0, 0)
	if string(r3.AppHash) == string(rf.AppHash) {
		t.Fatal("expected different AppHash between fixed and adaptive_v3 after block 1")
	}
	if r3.ConsensusParamUpdates == nil || rf.ConsensusParamUpdates != nil {
		t.Fatal("test premise: v3 decides at height 1, fixed never does")
	}
	// ... and identical configuration reproduces the identical hash (replay determinism).
	a3b := newInitApp(t, ModeV3, ups)
	r3b := driveBlock(t, a3b, vals, 1, 0, 0)
	if string(r3.AppHash) != string(r3b.AppHash) {
		t.Fatal("same config must replay to the same AppHash")
	}
}

func TestConfigHashStableAndSensitive(t *testing.T) {
	a, b := ConfigHash(mkCfg(t, ModeV3)), ConfigHash(mkCfg(t, ModeV3))
	if a != b || len(a) != 64 {
		t.Fatal("unstable hash")
	}
	if a == ConfigHash(mkCfg(t, ModeFixed)) {
		t.Fatal("mode must change hash")
	}
}
