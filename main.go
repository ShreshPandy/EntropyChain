// Command entropychain-node runs CometBFT with the EntropyChain ABCI++
// application wired in-process (no separate abci-cli socket/gRPC hop).
//
// It expects a standard CometBFT home directory to already exist (created
// via `cometbft init` or equivalent), containing config/config.toml,
// config/genesis.json, config/priv_validator_key.json,
// config/node_key.json, and a data/ directory. This mirrors how the
// upstream kvstore reference application is normally run: EntropyChain is
// an ABCI application, not a replacement node binary, so it reuses
// CometBFT's own config/key loading rather than reinventing it.
//
// Version note: this file targets the CometBFT v1.0.x Go API pinned in
// go.mod (previously v0.38.x — see go.mod's comment for why v1.0.x is
// required for Tier-1's Synchrony ConsensusParams). node.NewNode's exact
// signature (and whether it takes a context.Context as its first argument)
// has changed across CometBFT releases — if `go build` reports a mismatch
// here, run `go doc github.com/cometbft/cometbft/node NewNode` against the
// version actually in go.sum and adjust this call accordingly; nothing
// else in this repo depends on which variant is used.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"runtime/debug"
	"syscall"
	"time"

	cfg "github.com/cometbft/cometbft/config"
	"github.com/cometbft/cometbft/crypto"
	"github.com/cometbft/cometbft/crypto/ed25519"
	cmtflags "github.com/cometbft/cometbft/libs/cli/flags"
	cmtlog "github.com/cometbft/cometbft/libs/log"
	"github.com/cometbft/cometbft/node"
	"github.com/cometbft/cometbft/p2p"
	"github.com/cometbft/cometbft/privval"
	"github.com/cometbft/cometbft/proxy"
	"github.com/cometbft/cometbft/types"
	cmttime "github.com/cometbft/cometbft/types/time"
	"github.com/example/entropychain/app"
	"github.com/spf13/viper"
)

// cometbftRuntimeVersion reads the ACTUALLY-linked github.com/cometbft/cometbft
// module version out of the compiled binary's own build info, rather than
// printing whatever go.mod happens to say (which could drift from what a
// given binary was actually built against, e.g. via a replace directive or
// a stale build). This is what `entropychain-node -version` and the
// docker-compose startup log line (Requirement 3) both call — every
// validator container running the same image is thus independently
// checkable rather than merely assumed to match.
func cometbftRuntimeVersion() string {
	info, ok := debug.ReadBuildInfo()
	if !ok {
		return "unknown (no build info embedded — build with `go build`, not `go run`)"
	}
	for _, dep := range info.Deps {
		if dep.Path == "github.com/cometbft/cometbft" {
			if dep.Replace != nil {
				return fmt.Sprintf("%s (replaced by %s@%s)", dep.Version, dep.Replace.Path, dep.Replace.Version)
			}
			return dep.Version
		}
	}
	return "unknown (github.com/cometbft/cometbft not found in build deps)"
}

func main() {
	showVersion := flag.Bool("version", false, "print the linked CometBFT module version and exit")
	printConfig := flag.Bool("print-config", false, "print the resolved controller config (from ENTROPYCHAIN_* env) as JSON and exit")
	initHome := flag.String("init-home", "", "initialise a NEW node home (keys, config.toml, single-validator genesis) at this path and exit; refuses a non-empty directory")
	adopt := flag.Bool("adopt-existing-db", false, "DANGEROUS: mark an unmarked existing database as created with the current configuration")
	homeDir := flag.String("cmt-home", os.Getenv("CMTHOME"), "CometBFT home directory (config/, data/)")
	flag.Parse()

	if *showVersion {
		fmt.Printf("entropychain-node built with github.com/cometbft/cometbft@%s\n", cometbftRuntimeVersion())
		return
	}

	if *initHome != "" {
		if err := initNodeHome(*initHome); err != nil {
			fmt.Fprintln(os.Stderr, "entropychain-node init-home:", err)
			os.Exit(1)
		}
		return
	}

	if *printConfig {
		c, ov, err := app.ConfigFromEnv(os.Getenv)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		bz, _ := json.MarshalIndent(map[string]any{"config": c, "config_hash": app.ConfigHash(c), "env_overrides": ov, "app_version": app.AppVersionString, "cometbft_version": cometbftRuntimeVersion()}, "", "  ")
		fmt.Println(string(bz))
		return
	}

	if *homeDir == "" {
		fmt.Fprintln(os.Stderr, "must set -cmt-home or $CMTHOME to a directory produced by `cometbft init`")
		os.Exit(1)
	}

	if err := run(*homeDir, *adopt); err != nil {
		var le *app.ErrLifecycle
		if errors.As(err, &le) {
			fmt.Fprintln(os.Stderr, "entropychain-node:", err)
			os.Exit(3)
		}
		fmt.Fprintln(os.Stderr, "entropychain-node:", err)
		os.Exit(1)
	}
}

func run(homeDir string, adopt bool) error {
	config := cfg.DefaultConfig()
	config.SetRoot(homeDir)

	viper.SetConfigFile(homeDir + "/config/config.toml")
	if err := viper.ReadInConfig(); err != nil {
		return fmt.Errorf("reading config: %w", err)
	}
	if err := viper.Unmarshal(config); err != nil {
		return fmt.Errorf("unmarshaling config: %w", err)
	}
	logger, err := cmtflags.ParseLogLevel(config.LogLevel, cmtlog.NewTMLogger(cmtlog.NewSyncWriter(os.Stdout)), cfg.DefaultLogLevel)
	if err != nil {
		return fmt.Errorf("parsing log level: %w", err)
	}

	pv := privval.LoadFilePV(
		config.PrivValidatorKeyFile(),
		config.PrivValidatorStateFile(),
	)

	nodeKey, err := p2p.LoadNodeKey(config.NodeKeyFile())
	if err != nil {
		return fmt.Errorf("loading node key from %s: %w", config.NodeKeyFile(), err)
	}

	// All controller constants live in app.DefaultConfig(); the arm is chosen
	// by ENTROPYCHAIN_MODE (fixed | adaptive_v1 | adaptive_v3) and any
	// ablation override is logged explicitly.
	entropyCfg, overrides, err := app.ConfigFromEnv(os.Getenv)
	if err != nil {
		return fmt.Errorf("controller config: %w", err)
	}
	genesisBytes, err := os.ReadFile(config.GenesisFile())
	if err != nil {
		return fmt.Errorf("reading genesis: %w", err)
	}
	meta, fresh, err := app.CheckOrCreateChainMeta(homeDir, entropyCfg, genesisBytes, adopt, time.Now())
	if err != nil {
		return err
	}
	logger.Info("chain lifecycle", "fresh_chain", fresh, "config_hash", meta.ConfigHash, "genesis_sha256", meta.GenesisSHA256, "mode", meta.Mode)
	application, err := app.NewEntropyChainApp(entropyCfg)
	if err != nil {
		return err
	}

	cometNode, err := node.NewNode(
		context.Background(),
		config,
		pv,
		nodeKey,
		proxy.NewLocalClientCreator(application),
		node.DefaultGenesisDocProviderFunc(config),
		cfg.DefaultDBProvider,
		node.DefaultMetricsProvider(config.Instrumentation),
		logger,
	)
	if err != nil {
		return fmt.Errorf("creating node: %w", err)
	}

	if err := cometNode.Start(); err != nil {
		return fmt.Errorf("starting node: %w", err)
	}
	defer func() {
		_ = cometNode.Stop()
	}()

	logger.Info("EntropyChain (Tier 1) node started", "home", homeDir,
		"cometbft_version", cometbftRuntimeVersion(), "controller_mode", string(entropyCfg.Mode), "overrides", fmt.Sprint(overrides),
		"updates_enabled", entropyCfg.UpdatesEnabled(), "app_version", app.AppVersionString)

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGTERM, syscall.SIGINT)
	<-sigCh
	logger.Info("shutting down EntropyChain node")
	return nil
}

// initNodeHome creates a NEW node home without needing the upstream cometbft CLI/image.
// It refuses to touch a directory that already contains anything under config/ or data/.
func initNodeHome(home string) error {
	for _, sub := range []string{"config", "data"} {
		if ents, err := os.ReadDir(home + "/" + sub); err == nil && len(ents) > 0 {
			return fmt.Errorf("%s/%s is not empty; refusing to overwrite an existing node home", home, sub)
		}
	}
	c := cfg.DefaultConfig()
	c.SetRoot(home)
	cfg.EnsureRoot(home) // creates dirs and a default config.toml
	cfg.WriteConfigFile(home+"/config/config.toml", c)
	pv, err := privval.GenFilePV(c.PrivValidatorKeyFile(), c.PrivValidatorStateFile(), func() (crypto.PrivKey, error) { return ed25519.GenPrivKey(), nil })
	if err != nil {
		return err
	}
	pv.Save()
	if _, err := p2p.LoadOrGenNodeKey(c.NodeKeyFile()); err != nil {
		return err
	}
	pub, err := pv.GetPubKey()
	if err != nil {
		return err
	}
	gen := types.GenesisDoc{ChainID: "init-placeholder", GenesisTime: cmttime.Now(), ConsensusParams: types.DefaultConsensusParams(),
		Validators: []types.GenesisValidator{{Address: pub.Address(), PubKey: pub, Power: 100, Name: "init"}}}
	if err := gen.SaveAs(c.GenesisFile()); err != nil {
		return err
	}
	fmt.Println("initialised", home)
	return nil
}
