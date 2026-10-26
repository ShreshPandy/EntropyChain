package main

import (
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func good() RunRequest {
	return RunRequest{Mode: "fixed", RunID: "t1", Class: "pilot", Seed: 1, MaxInFlight: 200, TxSizeBytes: 250, Fault: true, FaultStart: 100, FaultEnd: 150,
		Phases: []Phase{{0, 100, 100}, {100, 150, 500}, {150, 220, 100}}}
}

func TestValidateAcceptsCanonical(t *testing.T) {
	r := good()
	if e := r.Validate(t.TempDir()); len(e) != 0 {
		t.Fatalf("canonical request rejected: %v", e)
	}
}

func TestValidateRejectsInjectionAndBadValues(t *testing.T) {
	bad := map[string]func(*RunRequest){
		"shell injection in run id": func(r *RunRequest) { r.RunID = "x; rm -rf /" },
		"path traversal run id":     func(r *RunRequest) { r.RunID = "../../etc" },
		"unknown mode":              func(r *RunRequest) { r.Mode = "adaptive_v9" },
		"mode injection":            func(r *RunRequest) { r.Mode = "fixed;id" },
		"negative seed":             func(r *RunRequest) { r.Seed = -1 },
		"zero in-flight":            func(r *RunRequest) { r.MaxInFlight = 0 },
		"huge tps":                  func(r *RunRequest) { r.Phases[1].TPS = 999999 },
		"overlapping phases":        func(r *RunRequest) { r.Phases[1].Start = 50 },
		"fault outside duration":    func(r *RunRequest) { r.FaultEnd = 9999 },
		"bad class":                 func(r *RunRequest) { r.Class = "final" },
		"tiny tx":                   func(r *RunRequest) { r.TxSizeBytes = 1 },
		"no phases":                 func(r *RunRequest) { r.Phases = nil },
	}
	for name, mut := range bad {
		r := good()
		mut(&r)
		if e := r.Validate(t.TempDir()); len(e) == 0 {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestExistingRunIsNeverOverwritable(t *testing.T) {
	root := t.TempDir()
	_ = os.MkdirAll(filepath.Join(root, "fixed", "t1"), 0o755)
	r := good()
	if e := r.Validate(root); len(e) == 0 || !strings.Contains(strings.Join(e, " "), "already exists") {
		t.Fatalf("existing run id accepted: %v", e)
	}
}

func TestArgsAreStructuredNotShellStrings(t *testing.T) {
	r := good()
	a := r.Args()
	if a[0] != "fixed" || a[1] != "t1" {
		t.Fatalf("args: %v", a)
	}
	for _, x := range a {
		if strings.ContainsAny(x, ";|&$`\n") {
			t.Fatalf("metacharacter in %q", x)
		}
	}
}

func TestDownloadAllowlistAndTraversal(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, "fixed", "r1")
	_ = os.MkdirAll(filepath.Join(dir, "analysis"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "manifest.json"), []byte(`{"a":1}`), 0o644)
	_ = os.WriteFile(filepath.Join(dir, "secret.txt"), []byte("no"), 0o644)
	s := &Server{Repo: root, Results: root}
	h := s.Routes()
	for path, want := range map[string]int{
		"/api/runs/fixed/r1/files/manifest.json":            200,
		"/api/runs/fixed/r1/files/secret.txt":               404,
		"/api/runs/fixed/r1/files/..%2fsecret.txt":          404,
		"/api/runs/fixed/..%2f..%2fetc/files/manifest.json": 404,
		"/api/runs/evil/r1/files/manifest.json":             404,
	} {
		rr := httptest.NewRecorder()
		h.ServeHTTP(rr, httptest.NewRequest("GET", path, nil))
		if rr.Code != want {
			t.Errorf("%s -> %d want %d", path, rr.Code, want)
		}
	}
}

func TestCrossOriginPostRejected(t *testing.T) {
	s := &Server{Repo: t.TempDir(), Results: t.TempDir()}
	req := httptest.NewRequest("POST", "/api/validate", strings.NewReader("{}"))
	req.Header.Set("Origin", "http://evil.example")
	rr := httptest.NewRecorder()
	s.Routes().ServeHTTP(rr, req)
	if rr.Code != http.StatusForbidden {
		t.Fatalf("cross-origin POST allowed: %d", rr.Code)
	}
}

func TestDiagnosticsReportsNotRunWhenNoEvidence(t *testing.T) {
	s := &Server{Repo: t.TempDir(), Results: t.TempDir()}
	rr := httptest.NewRecorder()
	s.Routes().ServeHTTP(rr, httptest.NewRequest("GET", "/api/diagnostics", nil))
	if !strings.Contains(rr.Body.String(), "NOT RUN") || strings.Contains(rr.Body.String(), `"PASS"`) {
		t.Fatalf("diagnostics must say NOT RUN without evidence: %s", rr.Body.String())
	}
}
