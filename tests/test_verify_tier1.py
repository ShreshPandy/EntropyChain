"""Regression tests for scripts/verify_tier1.py using mock CometBFT RPC servers.
Run: python3 -m unittest discover -s tests -v
Covers: >25 updates are ALL checked (old max-checks bug), arbitrary start height,
effective-at-H violation, validator disagreement, telemetry/consensus mismatch."""
import json, os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import verify_tier1 as V

S = 10**6


class Chain:
    """decisions: {H: (md_ms, pr_ms)} returned at H, effective at H+1 (unless early/bad)."""
    def __init__(self, top, decisions, init=(1000, 500), early=None, lie_telemetry=None, laggard=None):
        self.top, self.decisions, self.init = top, decisions, init
        self.early, self.lie_telemetry, self.laggard = early or set(), lie_telemetry or set(), laggard or {}

    def params(self, h, node):
        cur = self.init
        for d in sorted(self.decisions):
            eff = d if d in self.early else d + 1
            if h >= eff:
                cur = self.decisions[d]
        if node in self.laggard and h in self.laggard[node]:
            return (cur[0] + 7, cur[1])
        return cur


def serve(chain, node):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            u = urlparse(self.path); q = parse_qs(u.query); h = int(q.get("height", [0])[0] or 0)
            if u.path == "/status":
                res = {"node_info": {"network": "t", "version": "1.0.1"}, "sync_info": {"latest_block_height": str(chain.top), "catching_up": False}}
            elif u.path == "/consensus_params":
                md, pr = chain.params(h, node)
                res = {"consensus_params": {"synchrony": {"message_delay": str(md * S), "precision": str(pr * S)}}}
            elif u.path == "/block_results":
                dec = chain.decisions.get(h)
                tel = (dec is not None) != (h in chain.lie_telemetry)
                res = {"finalize_block_events": [{"type": "entropychain", "attributes": [{"key": "update_decided", "value": "true" if tel else "false"}]}],
                       "consensus_param_updates": {"synchrony": {"message_delay": str(dec[0] * S), "precision": str(dec[1] * S)}} if dec else None}
            else:
                self.send_response(404); self.end_headers(); return
            body = json.dumps({"result": res}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class T(unittest.TestCase):
    def run_verify(self, chain, n=3, **kw):
        srvs = [serve(chain, i) for i in range(n)]
        try:
            hosts = [f"http://127.0.0.1:{s.server_port}" for s in srvs]
            return V.verify(hosts, **kw)
        finally:
            for s in srvs:
                s.shutdown()
            for s in srvs:
                s.server_close()

    def test_pass_and_all_updates_checked_beyond_25(self):
        dec = {h: (1000 + 10 * h, 500 + 5 * h) for h in range(3, 120, 2)}  # 58 updates
        r = self.run_verify(Chain(130, dec), min_decisions=1)
        self.assertEqual(r["result"], "PASS", r["failures"][:2])
        self.assertEqual(r["decisions_checked"], len(dec))
        self.assertEqual(r["updates_seen_total"], len(dec))

    def test_late_failure_is_not_masked(self):
        dec = {h: (1000 + 10 * h, 500 + 5 * h) for h in range(3, 120, 2)}
        r = self.run_verify(Chain(130, dec, laggard={1: {101}}))   # one validator off at one late height
        self.assertEqual(r["result"], "FAIL")

    def test_effective_at_H_is_rejected(self):
        r = self.run_verify(Chain(30, {10: (1500, 700)}, early={10}))
        self.assertEqual(r["result"], "FAIL")

    def test_validator_disagreement_at_H_plus_1(self):
        r = self.run_verify(Chain(30, {10: (1500, 700)}, laggard={2: {11}}))
        self.assertEqual(r["result"], "FAIL")

    def test_telemetry_mismatch(self):
        r = self.run_verify(Chain(30, {10: (1500, 700)}, lie_telemetry={20}))
        self.assertEqual(r["result"], "FAIL")

    def test_arbitrary_start_after_update(self):
        dec = {5: (1200, 600), 100: (1700, 800)}
        for start in (6, 50, 100, 101, 102):
            r = self.run_verify(Chain(140, dec), from_height=start, min_decisions=0)
            self.assertEqual(r["result"], "PASS", (start, r["failures"][:2]))
        r = self.run_verify(Chain(140, dec), from_height=50)   # decision at 100 inside range
        self.assertEqual(r["decisions_checked"], 1)

    def test_baseline_expect_none(self):
        self.assertEqual(self.run_verify(Chain(30, {}), expect_none=True)["result"], "PASS")
        self.assertEqual(self.run_verify(Chain(30, {8: (1100, 500)}), expect_none=True)["result"], "FAIL")

    def test_min_decisions(self):
        self.assertEqual(self.run_verify(Chain(30, {}), min_decisions=1)["result"], "FAIL")


if __name__ == "__main__":
    unittest.main()
