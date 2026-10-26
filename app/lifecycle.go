package app

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// Chain lifecycle guard (LOCAL, never consensus-critical).
//
// Why it exists (root cause of the observed "block.AppHash does not match AppHash after replay" panic):
// the application keeps no persistent state; after a restart CometBFT replays every stored block through
// InitChain+FinalizeBlock and compares the resulting AppHash with the one in the next block header. The
// AppHash commits to the controller state, which legitimately depends on the controller configuration
// (e.g. a `fixed` node never records a pending Synchrony decision that an `adaptive_v3` chain did record at
// height 1). Replaying a database created under one configuration with another therefore MUST fail - but with
// an unreadable panic after the node has already started. This guard turns it into an immediate, explicit
// refusal, and refuses to adopt an unmarked pre-existing database.
//
// A marker file <home>/entropychain_chain_meta.json is written when a fresh home (no chain database) is first
// started and is compared on every later start.

const ChainMetaFile = "entropychain_chain_meta.json"

type ChainMeta struct {
	ConfigHash    string `json:"config_hash"`
	Mode          string `json:"mode"`
	AppVersion    string `json:"app_version"`
	GenesisSHA256 string `json:"genesis_sha256"`
	CreatedUTC    string `json:"created_utc"`
	Adopted       bool   `json:"adopted_existing_database,omitempty"`
}

// ConfigHash is the SHA-256 of the canonical JSON of the fully resolved controller Config.
func ConfigHash(c Config) string {
	bz, _ := json.Marshal(c)
	h := sha256.Sum256(bz)
	return hex.EncodeToString(h[:])
}

func sha256Hex(b []byte) string { h := sha256.Sum256(b); return hex.EncodeToString(h[:]) }

// ErrLifecycle is returned for every refusal so callers can map it to a distinct exit code.
type ErrLifecycle struct{ Msg string }

func (e *ErrLifecycle) Error() string { return "chain lifecycle guard: " + e.Msg }

func chainDBExists(home string) bool {
	for _, n := range []string{"blockstore.db", "state.db"} {
		if _, err := os.Stat(filepath.Join(home, "data", n)); err == nil {
			return true
		}
	}
	return false
}

// CheckOrCreateChainMeta enforces the fresh-vs-resume rule. adopt=true lets an operator explicitly mark an
// unmarked existing database as belonging to the current configuration (operator asserts it is identical).
func CheckOrCreateChainMeta(home string, cfg Config, genesis []byte, adopt bool, now time.Time) (ChainMeta, bool, error) {
	cur := ChainMeta{ConfigHash: ConfigHash(cfg), Mode: string(cfg.Mode), AppVersion: AppVersionString,
		GenesisSHA256: sha256Hex(genesis), CreatedUTC: now.UTC().Format(time.RFC3339)}
	path := filepath.Join(home, ChainMetaFile)
	raw, err := os.ReadFile(path)
	switch {
	case err == nil:
		var old ChainMeta
		if jerr := json.Unmarshal(raw, &old); jerr != nil {
			return old, false, &ErrLifecycle{"unreadable " + path + ": " + jerr.Error()}
		}
		var diffs []string
		if old.ConfigHash != cur.ConfigHash {
			diffs = append(diffs, fmt.Sprintf("controller configuration differs (database created with mode=%s config_hash=%s; now mode=%s config_hash=%s)", old.Mode, old.ConfigHash[:12], cur.Mode, cur.ConfigHash[:12]))
		}
		if old.GenesisSHA256 != cur.GenesisSHA256 {
			diffs = append(diffs, fmt.Sprintf("genesis differs (database genesis_sha256=%s, now %s)", old.GenesisSHA256[:12], cur.GenesisSHA256[:12]))
		}
		if old.AppVersion != cur.AppVersion {
			diffs = append(diffs, fmt.Sprintf("application version differs (database %s, now %s)", old.AppVersion, cur.AppVersion))
		}
		if len(diffs) > 0 {
			return old, false, &ErrLifecycle{"REFUSING to resume this database: " + strings.Join(diffs, "; ") +
				". Replaying it would produce a different AppHash. Resume with the ORIGINAL mode/config, or create a FRESH experiment home."}
		}
		return old, false, nil // legitimate resume
	case errors.Is(err, os.ErrNotExist):
		if chainDBExists(home) && !adopt {
			return cur, false, &ErrLifecycle{"REFUSING to start: " + home + " already contains chain data (data/blockstore.db) but no " + ChainMetaFile +
				", so the configuration that created it is unknown. Create a FRESH experiment home, or (only if you are certain it was created with exactly this configuration) pass -adopt-existing-db."}
		}
		cur.Adopted = chainDBExists(home)
		bz, _ := json.MarshalIndent(cur, "", "  ")
		tmp := path + ".tmp"
		if err := os.WriteFile(tmp, bz, 0o644); err != nil {
			return cur, false, err
		}
		if err := os.Rename(tmp, path); err != nil {
			return cur, false, err
		}
		return cur, true, nil // fresh chain marked
	default:
		return cur, false, err
	}
}
