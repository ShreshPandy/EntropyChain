// Command controlserver is the local operator interface for the EntropyChain testbed.
// It is NOT a source of scientific truth: it only launches allowlisted runner scripts with validated
// arguments and displays artifacts that those scripts (and the independent verifier) wrote to disk.
package main

import (
	"crypto/sha256"
	"embed"
	"encoding/csv"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

//go:embed web/*
var webFS embed.FS

var (
	runIDRe = regexp.MustCompile(`^[A-Za-z0-9._-]{1,64}$`)
	modes   = map[string]bool{"fixed": true, "adaptive_v1": true, "adaptive_v3": true}
	classes = map[string]bool{"pilot": true, "smoke": true, "research": true}
	// strict allowlist of downloadable artifacts (name -> relative path inside the run directory)
	downloads = map[string]string{
		"manifest.json": "manifest.json", "validity.json": "validity.json", "status.json": "status.json",
		"per_height.csv": "analysis/per_height.csv", "rpc_effective_synchrony.csv": "verification/rpc_effective_synchrony.csv",
		"verify_tier1.json": "verification/verify_tier1.json", "traffic_send_log.csv": "raw/traffic_send_log.csv",
		"traffic_manifest.json": "raw/traffic_manifest.json", "mempool_samples.csv": "raw/mempool_samples.csv",
		"chaos_events.log": "logs/chaos_events.log", "controller_config.json": "raw/controller_config.json",
	}
)

type Server struct {
	Repo       string
	Results    string
	Runner     string // native | docker-ps1
	mu         sync.Mutex
	active     *activeRun
	httpClient *http.Client
}

type activeRun struct {
	Mode, RunID, Root string
	Cmd               *exec.Cmd
	Started           time.Time
	Done              bool
	ExitErr           string
}

type RunRequest struct {
	Mode        string  `json:"mode"`
	RunID       string  `json:"run_id"`
	Class       string  `json:"class"`
	Seed        int64   `json:"seed"`
	MaxInFlight int     `json:"max_in_flight"`
	TxSizeBytes int     `json:"tx_size_bytes"`
	Phases      []Phase `json:"phases"`
	Fault       bool    `json:"fault"`
	FaultStart  float64 `json:"fault_start_s"`
	FaultEnd    float64 `json:"fault_end_s"`
}
type Phase struct {
	Start float64 `json:"start_s"`
	End   float64 `json:"end_s"`
	TPS   int     `json:"tps"`
}

// Validate is the single gatekeeper between browser input and any command line.
func (r *RunRequest) Validate(resultsRoot string) []string {
	var e []string
	if !modes[r.Mode] {
		e = append(e, "mode must be fixed, adaptive_v1 or adaptive_v3")
	}
	if !runIDRe.MatchString(r.RunID) {
		e = append(e, "run_id must match [A-Za-z0-9._-]{1,64}")
	} else if modes[r.Mode] {
		if _, err := os.Stat(filepath.Join(resultsRoot, r.Mode, r.RunID)); err == nil {
			e = append(e, "a run with this mode/run_id already exists; results are never overwritten")
		}
	}
	if !classes[r.Class] {
		e = append(e, "class must be pilot, smoke or research")
	}
	if r.Seed < 0 || r.Seed > 2147483647 {
		e = append(e, "seed must be in [0, 2147483647]")
	}
	if r.MaxInFlight < 1 || r.MaxInFlight > 2000 {
		e = append(e, "max_in_flight must be in [1, 2000]")
	}
	if r.TxSizeBytes < 64 || r.TxSizeBytes > 4096 {
		e = append(e, "tx_size_bytes must be in [64, 4096]")
	}
	if len(r.Phases) < 1 || len(r.Phases) > 8 {
		e = append(e, "1 to 8 workload phases required")
	}
	var total float64
	for i, p := range r.Phases {
		if p.Start < 0 || p.End <= p.Start || p.End > 1800 || p.TPS < 1 || p.TPS > 2000 {
			e = append(e, fmt.Sprintf("phase %d invalid (need 0<=start<end<=1800 s, 1<=tps<=2000)", i))
		}
		if i > 0 && p.Start < r.Phases[i-1].End {
			e = append(e, fmt.Sprintf("phase %d overlaps the previous phase", i))
		}
		if p.End > total {
			total = p.End
		}
	}
	if r.Fault {
		if r.FaultStart < 0 || r.FaultEnd <= r.FaultStart || r.FaultEnd > total {
			e = append(e, "fault window must satisfy 0 <= start < end <= total duration")
		}
	}
	return e
}

func (r *RunRequest) Args() []string {
	var ph []string
	for _, p := range r.Phases {
		ph = append(ph, fmt.Sprintf("%g:%g:%d", p.Start, p.End, p.TPS))
	}
	a := []string{r.Mode, r.RunID, "--class", r.Class, "--seed", strconv.FormatInt(r.Seed, 10), "--max-in-flight", strconv.Itoa(r.MaxInFlight),
		"--tx-size", strconv.Itoa(r.TxSizeBytes), "--phases", strings.Join(ph, ","), "--root", "RESULTS"}
	if r.Fault {
		a = append(a, "--fault-start", fmt.Sprint(r.FaultStart), "--fault-end", fmt.Sprint(r.FaultEnd))
	} else {
		a = append(a, "--no-fault")
	}
	return a
}

func writeJSON(w http.ResponseWriter, code int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(v)
}

func readJSONFile(p string) (map[string]any, error) {
	b, err := os.ReadFile(p)
	if err != nil {
		return nil, err
	}
	var m map[string]any
	return m, json.Unmarshal(b, &m)
}

func (s *Server) canonicalEnv() map[string]string {
	m := map[string]string{}
	b, err := os.ReadFile(filepath.Join(s.Repo, "experiments", "canonical.env"))
	if err != nil {
		return m
	}
	for _, l := range strings.Split(string(b), "\n") {
		l = strings.TrimSpace(l)
		if l == "" || strings.HasPrefix(l, "#") || !strings.Contains(l, "=") {
			continue
		}
		kv := strings.SplitN(l, "=", 2)
		m[kv[0]] = strings.Trim(kv[1], `"`)
	}
	return m
}

func (s *Server) fingerprint() string {
	h := sha256.New()
	for _, f := range []string{"experiments/canonical.env", "go.mod", "go.sum", "requirements.txt"} {
		b, _ := os.ReadFile(filepath.Join(s.Repo, f))
		h.Write([]byte(f))
		h.Write(b)
	}
	return hex.EncodeToString(h.Sum(nil))[:16]
}

func (s *Server) handleConfig(w http.ResponseWriter, _ *http.Request) {
	env := s.canonicalEnv()
	writeJSON(w, 200, map[string]any{
		"project":     "EntropyChain: entropy-driven adaptive consensus timing over CometBFT (ABCI++, Tier 1)",
		"app_version": "entropychain-tier1-v1.0.1", "dependency_config_fingerprint": s.fingerprint(), "canonical": env, "runner": s.Runner,
		"modes": []string{"fixed", "adaptive_v1", "adaptive_v3"}, "classes": []string{"pilot", "smoke", "research"},
		"defaults": RunRequest{Mode: "fixed", Class: "pilot", Seed: 1, MaxInFlight: 200, TxSizeBytes: 250, Fault: true, FaultStart: 100, FaultEnd: 150,
			Phases: []Phase{{0, 100, 100}, {100, 150, 500}, {150, 220, 100}}},
	})
}

func (s *Server) rpc(port int, path string, v any) error {
	resp, err := s.httpClient.Get(fmt.Sprintf("http://127.0.0.1:%d%s", port, path))
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	var env struct {
		Result json.RawMessage `json:"result"`
		Error  any             `json:"error"`
	}
	if err := json.Unmarshal(b, &env); err != nil {
		return err
	}
	if env.Error != nil {
		return fmt.Errorf("rpc error: %v", env.Error)
	}
	return json.Unmarshal(env.Result, v)
}

func (s *Server) handleTestbed(w http.ResponseWriter, _ *http.Request) {
	type V struct {
		Index      int    `json:"index"`
		Up         bool   `json:"up"`
		Height     string `json:"height"`
		CatchingUp bool   `json:"catching_up"`
		ChainID    string `json:"chain_id"`
		Mode       string `json:"controller_mode,omitempty"`
		MDms       *int64 `json:"rpc_effective_message_delay_ms,omitempty"`
		PRms       *int64 `json:"rpc_effective_precision_ms,omitempty"`
		Err        string `json:"error,omitempty"`
	}
	out := make([]V, 7)
	var wg sync.WaitGroup
	for i := 0; i < 7; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			v := V{Index: i}
			var st struct {
				NodeInfo struct {
					Network string `json:"network"`
				} `json:"node_info"`
				SyncInfo struct {
					H  string `json:"latest_block_height"`
					CU bool   `json:"catching_up"`
				} `json:"sync_info"`
			}
			if err := s.rpc(26657+i, "/status", &st); err != nil {
				v.Err = "RPC unreachable"
				out[i] = v
				return
			}
			v.Up, v.Height, v.CatchingUp, v.ChainID = true, st.SyncInfo.H, st.SyncInfo.CU, st.NodeInfo.Network
			var cp struct {
				CP struct {
					Sync *struct{ MD, PR string } `json:"synchrony"`
				} `json:"consensus_params"`
			}
			var raw struct {
				CP struct {
					Sync *struct {
						MD string `json:"message_delay"`
						PR string `json:"precision"`
					} `json:"synchrony"`
				} `json:"consensus_params"`
			}
			_ = cp
			if err := s.rpc(26657+i, "/consensus_params", &raw); err == nil && raw.CP.Sync != nil {
				md, _ := strconv.ParseInt(raw.CP.Sync.MD, 10, 64)
				pr, _ := strconv.ParseInt(raw.CP.Sync.PR, 10, 64)
				md, pr = md/1e6, pr/1e6
				v.MDms, v.PRms = &md, &pr
			}
			var q struct {
				Response struct {
					Value string `json:"value"`
				} `json:"response"`
			}
			if err := s.rpc(26657+i, `/abci_query?path="/entropy/state"`, &q); err == nil {
				if b, e := base64Decode(q.Response.Value); e == nil {
					var m map[string]any
					if json.Unmarshal(b, &m) == nil {
						v.Mode, _ = m["controller_mode"].(string)
					}
				}
			}
			out[i] = v
		}(i)
	}
	wg.Wait()
	up := 0
	for _, v := range out {
		if v.Up {
			up++
		}
	}
	writeJSON(w, 200, map[string]any{"validators": out, "online": up, "total": 7, "queried_utc": time.Now().UTC().Format(time.RFC3339),
		"note": "effective Synchrony is read live from CometBFT /consensus_params (independent of application bookkeeping)"})
}

func (s *Server) handlePreflight(w http.ResponseWriter, _ *http.Request) {
	type C struct {
		Name   string `json:"name"`
		Status string `json:"status"`
		Detail string `json:"detail"`
	}
	var cs []C
	add := func(n string, ok bool, d string) {
		st := "PASS"
		if !ok {
			st = "FAIL"
		}
		cs = append(cs, C{n, st, d})
	}
	for _, f := range []string{"scripts/run_experiment.sh", "scripts/verify_tier1.py", "scripts/traffic_generator.py", "scripts/classify_run.py", "chaos.sh", "experiments/canonical.env", "go.sum"} {
		_, err := os.Stat(filepath.Join(s.Repo, f))
		add("file present: "+f, err == nil, "")
	}
	node := os.Getenv("EC_NODE_BIN")
	if node == "" {
		node = "/tmp/ec-node"
	}
	_, err := os.Stat(node)
	add("entropychain-node binary ("+node+")", err == nil, "build with: go build -o "+node+" .")
	for _, t := range []string{"python3", "curl", "iptables", "bash"} {
		p, err := exec.LookPath(t)
		add("tool on PATH: "+t, err == nil, p)
	}
	up := 0
	for i := 0; i < 7; i++ {
		var st map[string]any
		if s.rpc(26657+i, "/status", &st) == nil {
			up++
		}
	}
	add("no validators already running on RPC ports 26657-26663 (fresh experiment requires a clean testbed)", up == 0, fmt.Sprintf("%d reachable", up))
	s.mu.Lock()
	busy := s.active != nil && !s.active.Done
	s.mu.Unlock()
	add("no experiment currently running", !busy, "")
	ok := true
	for _, c := range cs {
		if c.Status != "PASS" {
			ok = false
		}
	}
	writeJSON(w, 200, map[string]any{"checks": cs, "all_pass": ok, "ran_utc": time.Now().UTC().Format(time.RFC3339)})
}

func (s *Server) handleValidate(w http.ResponseWriter, r *http.Request) {
	var req RunRequest
	if err := json.NewDecoder(io.LimitReader(r.Body, 1<<16)).Decode(&req); err != nil {
		writeJSON(w, 400, map[string]any{"valid": false, "errors": []string{"malformed JSON: " + err.Error()}})
		return
	}
	errs := req.Validate(s.Results)
	resp := map[string]any{"valid": len(errs) == 0, "errors": errs}
	if len(errs) == 0 {
		resp["resolved_command"] = append([]string{"scripts/run_experiment.sh"}, req.Args()...)
	}
	writeJSON(w, 200, resp)
}

func (s *Server) handleStart(w http.ResponseWriter, r *http.Request) {
	var req RunRequest
	if err := json.NewDecoder(io.LimitReader(r.Body, 1<<16)).Decode(&req); err != nil {
		writeJSON(w, 400, map[string]any{"started": false, "errors": []string{"malformed JSON"}})
		return
	}
	if errs := req.Validate(s.Results); len(errs) > 0 {
		writeJSON(w, 422, map[string]any{"started": false, "errors": errs})
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active != nil && !s.active.Done {
		writeJSON(w, 409, map[string]any{"started": false, "errors": []string{"another experiment is running: " + s.active.Mode + "/" + s.active.RunID}})
		return
	}
	for i := 0; i < 7; i++ {
		var st map[string]any
		if s.rpc(26657+i, "/status", &st) == nil {
			writeJSON(w, 409, map[string]any{"started": false, "errors": []string{"validators are already running on the testbed ports; refusing to start (stop them or use a clean environment)"}})
			return
		}
	}
	args := req.Args()
	for i, a := range args {
		if a == "RESULTS" {
			args[i] = s.Results
		}
	}
	var cmd *exec.Cmd

	if s.Runner == "native" {
		if !nativeRunnerSupported() {
			writeJSON(w, 501, map[string]any{
				"started": false,
				"errors": []string{
					"native runner requires Linux or WSL2; run the experiment from that environment",
				},
			})
			return
		}

		cmd = exec.Command(
			"bash",
			append([]string{
				filepath.Join(s.Repo, "scripts", "run_experiment.sh"),
			}, args...)...,
		)
	} else {
		writeJSON(w, 501, map[string]any{
			"started": false,
			"errors": []string{
				"runner '" + s.Runner + "' is not implemented in this server build; use scripts/run_docker_experiment.ps1 directly",
			},
		})
		return
	}

	cmd.Dir = s.Repo
	configureProcess(cmd)
	logDir := filepath.Join(s.Results, "_server_logs")
	_ = os.MkdirAll(logDir, 0o755)
	lf, _ := os.Create(filepath.Join(logDir, req.Mode+"_"+req.RunID+".log"))
	cmd.Stdout, cmd.Stderr = lf, lf
	if err := cmd.Start(); err != nil {
		writeJSON(w, 500, map[string]any{"started": false, "errors": []string{err.Error()}})
		return
	}
	ar := &activeRun{Mode: req.Mode, RunID: req.RunID, Root: s.Results, Cmd: cmd, Started: time.Now()}
	s.active = ar
	go func() {
		err := cmd.Wait()
		s.mu.Lock()
		ar.Done = true
		if err != nil {
			ar.ExitErr = err.Error()
		}
		s.mu.Unlock()
		lf.Close()
	}()
	writeJSON(w, 202, map[string]any{"started": true, "mode": req.Mode, "run_id": req.RunID})
}

func (s *Server) handleStop(w http.ResponseWriter, _ *http.Request) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.active == nil || s.active.Done {
		writeJSON(w, 409, map[string]any{"stopped": false, "errors": []string{"no active experiment"}})
		return
	}
	// SIGTERM to the runner's process group: its EXIT trap removes faults and stops only this run's validators.
	if err := terminateProcessGroup(s.active.Cmd); err != nil {
		writeJSON(w, 500, map[string]any{
			"stopped": false,
			"errors":  []string{err.Error()},
		})
		return
	}
	writeJSON(w, 202, map[string]any{"stopped": true, "note": "termination requested; the run will be marked failed and cleaned up by the runner"})
}

func (s *Server) runDirs() []map[string]string {
	var out []map[string]string
	roots := []string{s.Results, filepath.Join(s.Results, "validation", "smoke")}
	for _, root := range roots {
		for m := range modes {
			ents, _ := os.ReadDir(filepath.Join(root, m))
			for _, e := range ents {
				if e.IsDir() {
					out = append(out, map[string]string{"mode": m, "run_id": e.Name(), "dir": filepath.Join(root, m, e.Name()), "location": strings.TrimPrefix(root, s.Results)})
				}
			}
		}
	}
	return out
}

func (s *Server) findRun(mode, id string) (string, bool) {
	if !modes[mode] || !runIDRe.MatchString(id) {
		return "", false
	}
	for _, d := range s.runDirs() {
		if d["mode"] == mode && d["run_id"] == id {
			return d["dir"], true
		}
	}
	return "", false
}

func (s *Server) summaryOf(d map[string]string) map[string]any {
	row := map[string]any{"mode": d["mode"], "run_id": d["run_id"], "location": d["location"]}
	if m, err := readJSONFile(filepath.Join(d["dir"], "manifest.json")); err == nil {
		for _, k := range []string{"run_class", "seed", "start_time", "end_time", "config_hash", "source_sha256", "fault_model", "start_height", "end_height", "genesis_hash", "workload_schedule", "max_in_flight", "tx_size_bytes", "testbed"} {
			row[k] = m[k]
		}
	} else {
		row["manifest"] = "MISSING"
	}
	if v, err := readJSONFile(filepath.Join(d["dir"], "validity.json")); err == nil {
		row["valid"], row["invalid_reasons"], row["warnings"] = v["valid"], v["invalid_reasons"], v["warnings"]
	} else {
		row["valid"] = nil
		row["validity"] = "NOT CLASSIFIED"
	}
	if t, err := readJSONFile(filepath.Join(d["dir"], "raw", "traffic_manifest.json")); err == nil {
		row["traffic_stats"] = t["stats"]
	}
	if v, err := readJSONFile(filepath.Join(d["dir"], "verification", "verify_tier1.json")); err == nil {
		row["verification"] = v["result"]
		row["verified_updates"] = v["decisions_passed"]
	} else {
		row["verification"] = "NOT RUN"
	}
	if st, err := readJSONFile(filepath.Join(d["dir"], "status.json")); err == nil {
		row["status"] = st
	}
	if n, err := countCSV(filepath.Join(d["dir"], "analysis", "per_height.csv"), "num_unique_txs"); err == nil {
		row["committed_unique_txs"] = n
	}
	return row
}

func countCSV(p, col string) (int64, error) {
	f, err := os.Open(p)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	r := csv.NewReader(f)
	hdr, err := r.Read()
	if err != nil {
		return 0, err
	}
	idx := -1
	for i, h := range hdr {
		if h == col {
			idx = i
		}
	}
	if idx < 0 {
		return 0, errors.New("column missing (older schema)")
	}
	var sum int64
	for {
		rec, err := r.Read()
		if err != nil {
			break
		}
		n, _ := strconv.ParseInt(rec[idx], 10, 64)
		sum += n
	}
	return sum, nil
}

func (s *Server) handleRuns(w http.ResponseWriter, _ *http.Request) {
	var rows []map[string]any
	for _, d := range s.runDirs() {
		rows = append(rows, s.summaryOf(d))
	}
	sort.Slice(rows, func(i, j int) bool { return fmt.Sprint(rows[i]["run_id"]) < fmt.Sprint(rows[j]["run_id"]) })
	s.mu.Lock()
	var act any
	if s.active != nil {
		act = map[string]any{"mode": s.active.Mode, "run_id": s.active.RunID, "done": s.active.Done, "exit_error": s.active.ExitErr, "started": s.active.Started.UTC().Format(time.RFC3339)}
	}
	s.mu.Unlock()
	writeJSON(w, 200, map[string]any{"runs": rows, "active": act})
}

func (s *Server) handleRunDetail(w http.ResponseWriter, r *http.Request) {
	dir, ok := s.findRun(r.PathValue("mode"), r.PathValue("id"))
	if !ok {
		writeJSON(w, 404, map[string]any{"error": "unknown run"})
		return
	}
	d := map[string]string{"mode": r.PathValue("mode"), "run_id": r.PathValue("id"), "dir": dir}
	out := s.summaryOf(d)
	if v, err := readJSONFile(filepath.Join(dir, "verification", "verify_tier1.json")); err == nil {
		delete(v, "per_height")
		out["verification_report"] = map[string]any{"result": v["result"], "verified_range": v["verified_range"], "updates_seen_total": v["updates_seen_total"], "decisions_checked": v["decisions_checked"], "decisions_passed": v["decisions_passed"], "failures": v["failures"], "anchor": v["anchor"]}
	}
	out["files"] = []string{}
	var files []string
	for n, rel := range downloads {
		if _, err := os.Stat(filepath.Join(dir, rel)); err == nil {
			files = append(files, n)
		}
	}
	sort.Strings(files)
	out["files"] = files
	if b, err := os.ReadFile(filepath.Join(dir, "logs", "chaos_events.log")); err == nil {
		out["fault_events"] = strings.Split(strings.TrimSpace(string(b)), "\n")
	}
	writeJSON(w, 200, out)
}

func (s *Server) handleRunData(w http.ResponseWriter, r *http.Request) {
	dir, ok := s.findRun(r.PathValue("mode"), r.PathValue("id"))
	if !ok {
		writeJSON(w, 404, map[string]any{"error": "unknown run"})
		return
	}
	f, err := os.Open(filepath.Join(dir, "analysis", "per_height.csv"))
	if err != nil {
		writeJSON(w, 404, map[string]any{"error": "per_height.csv not available for this run", "series": nil})
		return
	}
	defer f.Close()
	recs, err := csv.NewReader(f).ReadAll()
	if err != nil || len(recs) < 1 {
		writeJSON(w, 500, map[string]any{"error": "unreadable CSV"})
		return
	}
	hdr := recs[0]
	rows := make([]map[string]string, 0, len(recs)-1)
	for _, rec := range recs[1:] {
		m := map[string]string{}
		for i, h := range hdr {
			if i < len(rec) {
				m[h] = rec[i]
			}
		}
		rows = append(rows, m)
	}
	var fw any
	if mf, err := readJSONFile(filepath.Join(dir, "manifest.json")); err == nil {
		fw = []any{mf["fault_start_s"], mf["fault_end_s"]}
	}
	writeJSON(w, 200, map[string]any{"columns": hdr, "rows": rows, "fault_window_s": fw,
		"source": "analysis/per_height.csv: target/app_bookkeeping columns are APPLICATION telemetry; rpc_verified_* columns are independent CometBFT RPC data"})
}

func (s *Server) handleFile(w http.ResponseWriter, r *http.Request) {
	dir, ok := s.findRun(r.PathValue("mode"), r.PathValue("id"))
	rel, okName := downloads[r.PathValue("name")]
	if !ok || !okName {
		http.NotFound(w, r)
		return
	}
	p := filepath.Join(dir, rel)
	if _, err := os.Stat(p); err != nil {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Disposition", fmt.Sprintf(`attachment; filename="%s_%s_%s"`, r.PathValue("mode"), r.PathValue("id"), r.PathValue("name")))
	http.ServeFile(w, r, p)
}

func (s *Server) handleDiagnostics(w http.ResponseWriter, _ *http.Request) {
	type C struct {
		Name   string `json:"name"`
		Status string `json:"status"`
		Source string `json:"source"`
		When   string `json:"when,omitempty"`
		Detail string `json:"detail,omitempty"`
	}
	var cs []C
	if m, err := readJSONFile(filepath.Join(s.Results, "validation", "checks_latest.json")); err == nil {
		if arr, ok := m["checks"].([]any); ok {
			for _, a := range arr {
				c := a.(map[string]any)
				cs = append(cs, C{fmt.Sprint(c["name"]), fmt.Sprint(c["status"]), "results/validation/checks_latest.json", fmt.Sprint(m["generated_utc"]), fmt.Sprint(c["detail"])})
			}
		}
	}
	if len(cs) == 0 {
		for _, n := range []string{"go vet", "go test", "go build", "go mod verify", "python tests", "consistency", "docker compose config", "docker image build"} {
			cs = append(cs, C{n, "NOT RUN", "run scripts/run_all_checks.sh", "", ""})
		}
	}
	lc := "NOT RUN"
	var lcWhen string
	matches, _ := filepath.Glob(filepath.Join(s.Results, "validation", "lifecycle_*", "lifecycle_report.json"))
	sort.Strings(matches)
	if n := len(matches); n > 0 {
		if m, err := readJSONFile(matches[n-1]); err == nil {
			lc = fmt.Sprint(m["overall"])
			lcWhen = matches[n-1]
		}
	}
	cs = append(cs, C{"Lifecycle: fresh start / restart+catch-up / mismatch rejection / second fresh chain", lc, lcWhen, "", ""})
	writeJSON(w, 200, map[string]any{"checks": cs})
}

func (s *Server) handleAggregate(w http.ResponseWriter, r *http.Request) {
	cls := r.URL.Query().Get("class")
	if !classes[cls] {
		cls = "research"
	}
	m, err := readJSONFile(filepath.Join(s.Results, "analysis", "aggregate_"+cls+".json"))
	if err != nil {
		writeJSON(w, 200, map[string]any{"available": false, "note": "no aggregate analysis has been generated for class '" + cls + "' (POST /api/analysis/run)"})
		return
	}
	m["available"] = true
	writeJSON(w, 200, m)
}

func (s *Server) handleAnalysisRun(w http.ResponseWriter, r *http.Request) {
	cls := r.URL.Query().Get("class")
	if !classes[cls] {
		writeJSON(w, 422, map[string]any{"error": "class must be pilot, smoke or research"})
		return
	}
	cmd := exec.Command("python3", filepath.Join(s.Repo, "scripts", "aggregate_runs.py"), "--results", s.Results, "--class", cls)
	cmd.Dir = s.Repo
	out, err := cmd.CombinedOutput()
	if err != nil {
		writeJSON(w, 500, map[string]any{"ok": false, "output": string(out)})
		return
	}
	writeJSON(w, 200, map[string]any{"ok": true, "output": string(out)})
}

func (s *Server) Routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/config", s.handleConfig)
	mux.HandleFunc("GET /api/testbed", s.handleTestbed)
	mux.HandleFunc("POST /api/preflight", s.handlePreflight)
	mux.HandleFunc("POST /api/validate", s.handleValidate)
	mux.HandleFunc("POST /api/runs", s.handleStart)
	mux.HandleFunc("POST /api/stop", s.handleStop)
	mux.HandleFunc("GET /api/runs", s.handleRuns)
	mux.HandleFunc("GET /api/runs/{mode}/{id}", s.handleRunDetail)
	mux.HandleFunc("GET /api/runs/{mode}/{id}/data", s.handleRunData)
	mux.HandleFunc("GET /api/runs/{mode}/{id}/files/{name}", s.handleFile)
	mux.HandleFunc("GET /api/diagnostics", s.handleDiagnostics)
	mux.HandleFunc("GET /api/aggregate", s.handleAggregate)
	mux.HandleFunc("POST /api/analysis/run", s.handleAnalysisRun)
	sub, _ := fs.Sub(webFS, "web")
	mux.Handle("/", http.FileServer(http.FS(sub)))
	// localhost-only operator tool: reject cross-origin browser writes
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == http.MethodPost {
			if o := r.Header.Get("Origin"); o != "" && !strings.HasPrefix(o, "http://127.0.0.1") && !strings.HasPrefix(o, "http://localhost") {
				http.Error(w, "cross-origin POST rejected", http.StatusForbidden)
				return
			}
		}
		mux.ServeHTTP(w, r)
	})
}
