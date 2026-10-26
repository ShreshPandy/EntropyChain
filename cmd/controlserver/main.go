package main

import (
	"encoding/base64"
	"flag"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"time"
)

func base64Decode(s string) ([]byte, error) { return base64.StdEncoding.DecodeString(s) }

func main() {
	addr := flag.String("addr", "127.0.0.1:8080", "listen address (localhost by default; do not expose)")
	repo := flag.String("repo", ".", "repository root")
	results := flag.String("results", "", "results directory (default <repo>/results)")
	runner := flag.String("runner", "native", "experiment runner adapter: native (bash, Linux/WSL2)")
	flag.Parse()
	host, _, err := net.SplitHostPort(*addr)
	if err != nil || (host != "127.0.0.1" && host != "localhost" && host != "::1") {
		log.Fatalf("refusing to bind %q: the control server must listen on a loopback address", *addr)
	}
	root, _ := filepath.Abs(*repo)
	res := *results
	if res == "" {
		res = filepath.Join(root, "results")
	}
	res, _ = filepath.Abs(res)
	if _, err := os.Stat(filepath.Join(root, "experiments", "canonical.env")); err != nil {
		log.Fatalf("%s does not look like the EntropyChain repository (experiments/canonical.env missing)", root)
	}
	s := &Server{Repo: root, Results: res, Runner: *runner, httpClient: &http.Client{Timeout: 1500 * time.Millisecond}}
	log.Printf("EntropyChain control server on http://%s  repo=%s results=%s runner=%s", *addr, root, res, *runner)
	log.Fatal(http.ListenAndServe(*addr, s.Routes()))
}
