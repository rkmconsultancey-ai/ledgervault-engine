#!/usr/bin/env python3
import hashlib
import json
import sqlite3
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE = Path(__file__).resolve().parents[1]
DB_PATH = BASE / "data" / "ledgervault.db"
PROJECTS_DIR = Path.home() / "Mjunior" / "Projects"
COA_DB = PROJECTS_DIR / "rkm-chartofaccounts" / "data" / "rkm_coa.db"
MTR_DB = PROJECTS_DIR / "rkm-universal-meter-management" / "data" / "rkm_meters.db"
CHIP_OUT = Path.home() / "fhs_master_root" / "mnt" / "chip_ledgers"
EAT = timezone(timedelta(hours=3))

def compute_hash(index: int, ts: str, event_type: str, reference: str, amount_kshs: float, payload_json: str, prev_hash: str) -> str:
    raw = f"{index}|{ts}|{event_type}|{reference}|{amount_kshs:.2f}|{payload_json}|{prev_hash}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def append_block(event_type: str, reference: str, amount_kshs: float, payload: dict) -> dict:
    payload_str = json.dumps(payload, sort_keys=True)
    ts = datetime.now(EAT).isoformat(timespec="seconds")
    with get_db() as conn:
        last = conn.execute("SELECT block_index, block_hash FROM blocks ORDER BY block_index DESC LIMIT 1").fetchone()
        idx = (last["block_index"] + 1) if last else 0
        prev_hash = last["block_hash"] if last else ("0" * 64)
        b_hash = compute_hash(idx, ts, event_type, reference, amount_kshs, payload_str, prev_hash)
        conn.execute(
            "INSERT INTO blocks (block_index, timestamp_eat, event_type, reference, amount_kshs, payload_json, prev_hash, block_hash) VALUES (?,?,?,?,?,?,?,?)",
            (idx, ts, event_type, reference, round(float(amount_kshs), 2), payload_str, prev_hash, b_hash)
        )
    return {"block_index": idx, "timestamp_eat": ts, "block_hash": b_hash, "prev_hash": prev_hash}

def verify_chain() -> dict:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM blocks ORDER BY block_index ASC").fetchall()
    expected_prev = "0" * 64
    valid = True
    broken_at = None
    blocks = []
    for r in rows:
        recalc = compute_hash(
            r["block_index"], r["timestamp_eat"], r["event_type"],
            r["reference"], float(r["amount_kshs"]), r["payload_json"], r["prev_hash"]
        )
        ok = (r["prev_hash"] == expected_prev) and (r["block_hash"] == recalc)
        if not ok and valid:
            valid = False
            broken_at = r["block_index"]
        expected_prev = r["block_hash"]
        item = dict(r)
        item["verified"] = ok
        blocks.append(item)
    return {
        "chain_valid": valid,
        "broken_at": broken_at,
        "block_count": len(blocks),
        "head_hash": blocks[-1]["block_hash"] if blocks else ("0" * 64),
        "blocks": list(reversed(blocks))
    }

def seal_live_erp_snapshot() -> dict:
    coa_dr = coa_cr = 0.0
    jnl_count = 0
    if COA_DB.exists():
        c = sqlite3.connect(COA_DB)
        jnl_count = c.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
        row = c.execute("SELECT COALESCE(SUM(debit_kshs),0), COALESCE(SUM(credit_kshs),0) FROM journal_lines").fetchone()
        coa_dr, coa_cr = float(row[0]), float(row[1])
        c.close()

    mtr_tot = 0.0
    if MTR_DB.exists():
        c = sqlite3.connect(MTR_DB)
        mtr_tot = float(c.execute("SELECT COALESCE(SUM(total_kshs),0) FROM readings").fetchone()[0])
        c.close()

    snap = {
        "source": "RKM-IFRS-COA-8100 + METERS-8102",
        "coa_journals": jnl_count,
        "coa_debits_kshs": round(coa_dr, 2),
        "coa_credits_kshs": round(coa_cr, 2),
        "meter_billed_kshs": round(mtr_tot, 2),
    }
    ref = f"SEAL-{datetime.now(EAT).strftime('%Y%m%d-%H%M%S')}"
    return append_block("ERP_TRIAL_BALANCE_SEAL", ref, coa_dr, snap)

def init_db():
    with get_db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS blocks (
            block_index INTEGER PRIMARY KEY,
            timestamp_eat TEXT NOT NULL,
            event_type TEXT NOT NULL,
            reference TEXT NOT NULL,
            amount_kshs REAL NOT NULL,
            payload_json TEXT NOT NULL,
            prev_hash TEXT NOT NULL,
            block_hash TEXT NOT NULL
        );
        """)
        cnt = conn.execute("SELECT COUNT(*) FROM blocks").fetchone()[0]
    if cnt == 0:
        append_block("GENESIS_BLOCK", "RKM-VAULT-GENESIS", 0.0, {"entity": "RKM Consultance Ltd", "jurisdiction": "Nairobi, Kenya", "hash": "SHA-256"})
        seal_live_erp_snapshot()

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LedgerVault Engine // SHA-256 Cryptographic Audit Vault (Port 8104)</title>
<style>
  :root {
    --bg: #0f1419; --panel: #161d26; --border: #263241;
    --text: #e6edf3; --muted: #8b9bb0; --accent: #38bdf8; --ok: #22c55e; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; background: var(--bg); color: var(--text); padding: 20px; }
  header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 18px; }
  h1 { margin: 0; font-size: 1.15rem; color: var(--accent); }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; margin-bottom: 18px; }
  .kpi { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 12px; }
  .kpi .lbl { font-size: 0.7rem; color: var(--muted); text-transform: uppercase; }
  .kpi .val { font-size: 1.1rem; font-weight: bold; color: var(--accent); margin-top: 4px; word-break: break-all; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 18px; }
  @media (max-width: 960px) { .grid { grid-template-columns: 1fr; } }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 14px; margin-bottom: 18px; }
  .card h2 { margin: 0 0 12px 0; font-size: 0.9rem; color: var(--accent); text-transform: uppercase; }
  .form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 8px; }
  input, select, button {
    font-family: inherit; font-size: 0.8rem; padding: 8px 10px; border-radius: 6px;
    border: 1px solid var(--border); background: #0b1015; color: var(--text); width: 100%;
  }
  button { background: var(--accent); color: #081018; border: none; font-weight: bold; cursor: pointer; }
  button.sec { background: #1e293b; color: var(--text); border: 1px solid var(--border); width: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 0.78rem; }
  th, td { text-align: left; padding: 7px 6px; border-bottom: 1px solid var(--border); vertical-align: top; }
  th { color: var(--muted); }
  .num { text-align: right; font-variant-numeric: tabular-nums; }
  .pill { padding: 2px 7px; border-radius: 999px; font-size: 0.7rem; font-weight: bold; }
  .ok { background: rgba(34,197,94,0.15); color: var(--ok); }
  .err { background: rgba(239,68,68,0.15); color: var(--err); }
  .hash { font-size: 0.72rem; color: var(--muted); }
  a { color: var(--accent); text-decoration: none; }
</style>
</head>
<body>
<header>
  <div>
    <h1>LEDGERVAULT ENGINE // SHA-256 IMMUTABLE AUDIT VAULT (PORT 8104)</h1>
    <div style="color:var(--muted);font-size:0.78rem;margin-top:4px;">Cryptographic Hash-Chained Ledger &bull; Tamper-Evident Proof for RKM ERP &amp; Virtual Drive</div>
  </div>
  <div style="display:flex;gap:10px;align-items:center;">
    <span id="msg" style="font-size:0.76rem;color:var(--ok);"></span>
    <button class="sec" onclick="sealSnapshot()">Seal Live ERP Snapshot</button>
    <button class="sec" onclick="exportProof()">Export Audit Proof JSON</button>
    <a href="http://localhost:8103/" target="_blank">Dev Hub (:8103) &nearr;</a>
  </div>
</header>

<div class="kpis" id="kpis"></div>

<div class="card">
  <h2>Append Immutable Cryptographic Audit Block</h2>
  <div class="form-row">
    <select id="bType">
      <option value="KRA_ETIMS_AUDIT">KRA_ETIMS_AUDIT (Tax &amp; Invoice Seal)</option>
      <option value="ODP_MARKED_DOCUMENT">ODP_MARKED_DOCUMENT (Virtual Drive Seal)</option>
      <option value="TREASURY_SETTLEMENT">TREASURY_SETTLEMENT (M-PESA / Bank Proof)</option>
      <option value="GIT_RELEASE_HASH">GIT_RELEASE_HASH (RKM Build Checkpoint)</option>
    </select>
    <input id="bRef" placeholder="Document / Receipt Reference (e.g. DOC-2026-88)">
  </div>
  <div class="form-row">
    <input id="bAmt" type="number" step="0.01" placeholder="Value in Kshs (0 if non-monetary)">
    <input id="bNote" placeholder="Payload Note / SHA-256 Artifact Metadata">
  </div>
  <button onclick="appendEntry()">Sign &amp; Append SHA-256 Block</button>
</div>

<div class="card">
  <h2>Verified Immutable Ledger Chain (Newest First)</h2>
  <table>
    <thead><tr><th>#</th><th>Timestamp (EAT)</th><th>Event Type</th><th>Reference &amp; Payload</th><th class="num">Amount (Kshs)</th><th>SHA-256 Block &amp; Prev Hash</th><th>Audit</th></tr></thead>
    <tbody id="blockRows"></tbody>
  </table>
</div>

<script>
const BOOT_CHAIN = __BOOT_JSON__;

function render(d) {
  document.getElementById('kpis').innerHTML = `
    <div class="kpi"><div class="lbl">Chain Integrity</div><div class="val"><span class="pill ${d.chain_valid ? 'ok' : 'err'}">${d.chain_valid ? 'VERIFIED INTACT' : 'TAMPER DETECTED'}</span></div></div>
    <div class="kpi"><div class="lbl">Sealed Blocks</div><div class="val">${d.block_count}</div></div>
    <div class="kpi"><div class="lbl">Head SHA-256 Digest</div><div class="val" style="font-size:0.78rem;">${d.head_hash.slice(0, 24)}...</div></div>
  `;
  document.getElementById('blockRows').innerHTML = d.blocks.map(b => `
    <tr>
      <td><strong>#${b.block_index}</strong></td>
      <td>${b.timestamp_eat}</td>
      <td><strong>${b.event_type}</strong></td>
      <td><div><strong>${b.reference}</strong></div><div class="hash">${b.payload_json}</div></td>
      <td class="num">${Number(b.amount_kshs).toLocaleString()}</td>
      <td class="hash"><div><strong>H:</strong> ${b.block_hash.slice(0,22)}...</div><div><strong>P:</strong> ${b.prev_hash.slice(0,22)}...</div></td>
      <td><span class="pill ${b.verified ? 'ok' : 'err'}">${b.verified ? 'VALID' : 'BROKEN'}</span></td>
    </tr>`).join('');
}

async function refresh() {
  const res = await fetch('/api/chain');
  if (res.ok) render(await res.json());
}

async function appendEntry() {
  const payload = {
    event_type: document.getElementById('bType').value,
    reference: document.getElementById('bRef').value.trim() || 'AUDIT-MANUAL',
    amount_kshs: parseFloat(document.getElementById('bAmt').value || '0'),
    payload: { note: document.getElementById('bNote').value.trim() || 'Manual cryptographic seal' }
  };
  await fetch('/api/append', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload) });
  document.getElementById('bRef').value = '';
  document.getElementById('bAmt').value = '';
  document.getElementById('bNote').value = '';
  document.getElementById('msg').textContent = 'New SHA-256 block sealed';
  await refresh();
}

async function sealSnapshot() {
  await fetch('/api/seal-erp', { method: 'POST' });
  document.getElementById('msg').textContent = 'Live ERP Trial Balance sealed into chain';
  await refresh();
}

async function exportProof() {
  const res = await fetch('/api/export').then(r => r.json());
  document.getElementById('msg').textContent = 'Proof saved to ' + res.path;
}

render(BOOT_CHAIN);
</script>
</body>
</html>
"""

class VaultHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, code: int, ctype: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        chain = verify_chain()
        if path in ("/", "/index.html"):
            html = HTML_TEMPLATE.replace("__BOOT_JSON__", json.dumps(chain))
            self._send(200, "text/html; charset=utf-8", html.encode("utf-8"))
        elif path == "/api/chain":
            self._send(200, "application/json", json.dumps(chain, indent=2).encode("utf-8"))
        elif path == "/api/export":
            CHIP_OUT.mkdir(parents=True, exist_ok=True)
            out = CHIP_OUT / "RKM_LedgerVault_Audit_Proof.json"
            out.write_text(json.dumps(chain, indent=2), encoding="utf-8")
            self._send(200, "application/json", json.dumps({"status": "EXPORTED", "path": str(out)}).encode("utf-8"))
        else:
            self._send(404, "application/json", b'{"error":"Not found"}')

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/seal-erp":
            blk = seal_live_erp_snapshot()
            self._send(200, "application/json", json.dumps(blk).encode("utf-8"))
        elif path == "/api/append":
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            blk = append_block(
                data.get("event_type", "CUSTOM_SEAL"),
                data.get("reference", "REF-AUTO"),
                float(data.get("amount_kshs", 0)),
                data.get("payload", {})
            )
            self._send(200, "application/json", json.dumps(blk).encode("utf-8"))
        else:
            self._send(404, "application/json", b'{"error":"Not found"}')

if __name__ == "__main__":
    init_db()
    server = ThreadingHTTPServer(("127.0.0.1", 8104), VaultHandler)
    print("LedgerVault SHA-256 Engine active at http://localhost:8104/")
    server.serve_forever()
