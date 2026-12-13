"""Generate docs/diagrams/dfd.svg: data-flow diagram with trust boundaries.

Usage: python docs/diagrams/dfd.py docs/diagrams/dfd.svg
"""

# SVG markup and diagram labels are kept on one line each so they read as drawn.
# ruff: noqa: E501

import math
import sys

out = sys.argv[1]
W, H = 1980, 1060
parts: list[str] = []
add = parts.append


def rect_edge(r, tx, ty):
    x, y, w, h = r
    cx, cy = x + w / 2, y + h / 2
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    sx = (w / 2) / abs(dx) if dx else 1e9
    sy = (h / 2) / abs(dy) if dy else 1e9
    s = min(sx, sy)
    return cx + dx * s, cy + dy * s


def circ_edge(c, tx, ty):
    cx, cy, r = c
    dx, dy = tx - cx, ty - cy
    d = math.hypot(dx, dy)
    return cx + dx / d * r, cy + dy / d * r


shapes: dict[str, tuple[str, tuple[float, ...]]] = {}


def center(name):
    k, g = shapes[name]
    if k == "c":
        return g[0], g[1]
    x, y, w, h = g
    return x + w / 2, y + h / 2


def edge(name, tx, ty):
    k, g = shapes[name]
    return circ_edge(g, tx, ty) if k == "c" else rect_edge(g, tx, ty)


def text(x, y, s, size=13, weight="normal", fill="#111", anchor="start"):
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    add(
        f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{s}</text>'
    )


def entity(name, x, y, w, h, title, lines):
    shapes[name] = ("r", (x, y, w, h))
    add(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#fff6e5" stroke="#9a6a00" stroke-width="2.2"/>'
    )
    text(x + 10, y + 21, title, 14, "bold")
    for i, line_text in enumerate(lines):
        text(x + 10, y + 39 + i * 16, line_text, 12, fill="#333")


def process(name, cx, cy, r, ident, title, lines):
    shapes[name] = ("c", (cx, cy, r))
    add(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="#eef4ff" stroke="#3b6fd8" stroke-width="2"/>')
    n = len(lines)
    top = cy - (n * 15 + 34) / 2 + 12
    text(cx, top, ident, 12, "bold", "#1a56c4", "middle")
    text(cx, top + 18, title, 14, "bold", anchor="middle")
    for i, line_text in enumerate(lines):
        text(cx, top + 35 + i * 15, line_text, 11.5, fill="#333", anchor="middle")


def store(name, x, y, w, h, ident, title, lines):
    shapes[name] = ("r", (x, y, w, h))
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#eaf7ea" stroke="none"/>')
    add(
        f'<path d="M{x + w},{y} H{x} V{y + h} H{x + w}" fill="none" stroke="#2e8b3a" stroke-width="2"/>'
    )
    add(
        f'<line x1="{x + 44}" y1="{y}" x2="{x + 44}" y2="{y + h}" stroke="#2e8b3a" stroke-width="1.5"/>'
    )
    text(x + 22, y + h / 2 + 5, ident, 13, "bold", "#2e8b3a", "middle")
    text(x + 54, y + 20, title, 14, "bold")
    for i, line_text in enumerate(lines):
        text(x + 54, y + 37 + i * 15, line_text, 11.5, fill="#333")


def boundary(x, y, w, h, label, lx=None, ly=None):
    add(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="none" stroke="#d0342c" stroke-width="2" stroke-dasharray="10,6"/>'
    )
    text(
        lx if lx is not None else x + 10,
        ly if ly is not None else y + 18,
        label,
        13,
        "bold",
        "#d0342c",
    )


flows: list[tuple[str, str, bool]] = []


def flow(fid, a, b, both=False, red=False, via=None, lab=None, desc=""):
    flows.append((fid, desc, red))
    col = "#d0342c" if red else "#333"
    pts = [center(a)] + (via or []) + [center(b)]
    p0 = edge(a, *pts[1])
    p1 = edge(b, *pts[-2])
    path = [p0] + (via or []) + [p1]
    d = "M" + " L".join(f"{px:.0f},{py:.0f}" for px, py in path)
    ms = f' marker-start="url(#{"ar" if red else "a"})"' if both else ""
    add(
        f'<path d="{d}" fill="none" stroke="{col}" stroke-width="1.8" marker-end="url(#{"ar" if red else "a"})"{ms}/>'
    )
    if lab is None:
        i = len(path) // 2
        (x1, y1), (x2, y2) = path[i - 1], path[i]
        lab = ((x1 + x2) / 2, (y1 + y2) / 2)
    lx, ly = lab
    tw = 9 + 8 * len(fid)
    add(
        f'<rect x="{lx - tw / 2:.0f}" y="{ly - 10:.0f}" width="{tw}" height="18" rx="4" fill="#fff" stroke="{col}"/>'
    )
    text(round(lx), round(ly + 4), fid, 12, "bold", col, "middle")


# ---------- header ----------
add(f'<rect width="{W}" height="{H}" fill="#fff"/>')
text(
    20,
    32,
    "AI Compliance Monitor: data-flow diagram with trust boundaries (release f3301e0, deployed test environment)",
    22,
    "bold",
)
text(
    20,
    54,
    "DeMarco notation: rectangles = external entities, circles = processes, open boxes = data stores, red dashed = trust boundaries. Flows F1–F20 are listed on the right.",
    13,
    fill="#333",
)

# ---------- boundaries (drawn first) ----------
boundary(
    290,
    80,
    1060,
    960,
    "TB1  Internet ↔ VM: only Caddy on TCP 80/443 is reachable (GCP firewall); TLS ends here",
    300,
    100,
)
boundary(
    500,
    120,
    830,
    610,
    "TB2  Docker Compose network: plain HTTP and SQL between containers (no TLS); PostgreSQL needs its password",
    510,
    140,
)
boundary(860, 395, 340, 110, "TB3  anchor volume (not reachable through SQL)", 868, 413)
boundary(310, 750, 1020, 270, "TB4  VM host: root, SSH via gcloud IAM, cron, secrets", 320, 770)

# ---------- external entities ----------
entity("E1", 20, 110, 230, 60, "E1 Monitored AI system", ["system key, own system_id only"])
entity("E2", 20, 190, 230, 60, "E2 Reviewer", ["reviewer key"])
entity("E3", 20, 270, 230, 60, "E3 Viewer / auditor", ["viewer key"])
entity("E4", 20, 350, 230, 60, "E4 Admin", ["admin key"])
entity(
    "E5",
    20,
    430,
    230,
    76,
    "E5 Grader / other pod",
    ["tester routes and /test/*:", "no key required"],
)
entity("E6", 20, 530, 230, 60, "E6 Let's Encrypt", ["ACME certificate authority"])
entity("E9", 20, 880, 230, 76, "E9 Operator", ["Google account with", "project access"])
entity(
    "E7",
    1390,
    320,
    230,
    76,
    "E7 Webhook receiver",
    ["reviewer-registered HTTPS URL", "(verifies HMAC)"],
)
entity("E8", 1390, 500, 230, 60, "E8 Other pod's service", ["Team 8 /v1 API"])
store(
    "D5",
    1370,
    880,
    255,
    66,
    "D5",
    "Cloud Storage bucket",
    ["optional (BACKUP_BUCKET),", "GCP IAM protected"],
)

# ---------- processes ----------
process("P1", 400, 330, 72, "P1", "Caddy", ["TLS, 1 MB limit,", "routing"])
process(
    "P2",
    650,
    300,
    92,
    "P2",
    "API (FastAPI)",
    ["key → role → scope,", "validation, unit of work,", "ledger append, sealing"],
)
process(
    "P3",
    650,
    590,
    82,
    "P3",
    "Worker",
    ["gaps, reminders, erasure,", "ledger check, dispatch", "(SSRF guard, HMAC)"],
)
process("P4", 1060, 615, 72, "P4", "Tester", ["contract suite,", "receiver :8099"])
process("P5", 470, 900, 62, "P5", "Backup job", ["cron, backup.sh"])

# ---------- data stores ----------
store(
    "D1",
    880,
    190,
    300,
    112,
    "D1",
    "PostgreSQL 16",
    [
        "metrics, events, dispositions, reports,",
        "ledger chain + checks, outbox,",
        "API key SHA-256 hashes, webhook secrets,",
        "personal text sealed (AES-256-GCM)",
        "+ per-event keys",
    ],
)
store("D2", 880, 430, 300, 56, "D2", "Ledger anchor file", ["last verified head (seq, hash), D-32"])
store(
    "D3",
    700,
    800,
    300,
    66,
    "D3",
    "deploy/gcp/.env (chmod 600)",
    ["DB password, RECORD_KEY_MASTER_KEY,", "tester's keys for other pods"],
)
store(
    "D4",
    700,
    920,
    300,
    66,
    "D4",
    "/var/backups/compliance",
    ["daily pg_dump + anchor copy,", "kept 7 days, same disk"],
)

# ---------- flows ----------
flow("F1", "E1", "P1", desc="Metric samples (POST /v1/metrics) with system key")
flow(
    "F2",
    "E2",
    "P1",
    both=True,
    desc="Harm fields, dispositions, reports, submission (reviewer key)",
)
flow(
    "F3",
    "E3",
    "P1",
    both=True,
    desc="Event reads, audit trail, ledger export / verify (viewer key)",
)
flow("F4", "E4", "P1", desc="Webhook registration, /v1/test/reset, clock (admin key)")
flow(
    "F5",
    "E5",
    "P1",
    red=True,
    desc="/tester/*, POST /test/setup (resets DB), GET /test/report: NO KEY",
)
flow("F6", "E6", "P1", both=True, desc="ACME challenge and certificate (HTTP 80 / TLS-ALPN)")
flow("F7", "P1", "P2", both=True, desc="Proxied HTTP request / response, api:8000 (plain HTTP)")
flow(
    "F8",
    "P1",
    "P4",
    via=[(400, 712), (1060, 712)],
    lab=(760, 712),
    desc="/tester/* proxied to tester:8100 (prefix stripped)",
)
flow(
    "F9",
    "P2",
    "D1",
    both=True,
    desc="SQL: state change + ledger entry in one transaction; VIEW/REFUSED entries",
)
flow(
    "F10",
    "P3",
    "D1",
    both=True,
    via=[(820, 560), (840, 340)],
    lab=(820, 470),
    desc="SQL: sweeps, outbox, erasure (key delete), ledger_check rows",
)
flow(
    "F11",
    "P2",
    "D2",
    both=True,
    via=[(760, 410)],
    lab=(785, 425),
    desc="Anchor read/compare and atomic write (manual verification run)",
)
flow("F12", "P3", "D2", both=True, desc="Anchor compare and write (scheduled daily check)")
flow(
    "F13",
    "P3",
    "E7",
    red=False,
    via=[(720, 700), (1300, 700), (1300, 358)],
    lab=(1300, 450),
    desc="Signed webhook POST (X-Signature-SHA256), 5 s timeout, private IPs refused",
)
flow("F14", "P4", "E8", desc="Contract tests over HTTPS with the other pod's keys (from D3)")
flow(
    "F15",
    "P4",
    "P2",
    both=True,
    via=[(1210, 560), (1210, 160), (720, 160)],
    lab=(1000, 160),
    desc="Self-test calls http://api:8000; our webhooks to tester:8099",
)
flow(
    "F16",
    "D3",
    "P2",
    via=[(560, 780), (560, 380)],
    lab=(545, 560),
    desc="Secrets read as environment variables at container start",
)
flow(
    "F17",
    "D1",
    "P5",
    via=[(1240, 250), (1240, 740), (520, 740)],
    lab=(1240, 650),
    desc="pg_dump through docker exec (whole database, sealed data stays sealed)",
)
flow("F18", "P5", "D4", desc="Dump and anchor copy written to local disk")
flow(
    "F19",
    "P5",
    "D5",
    red=False,
    via=[(470, 1010), (1300, 1010)],
    lab=(1000, 1010),
    desc="Optional off-VM copy: gcloud storage cp",
)
flow(
    "F20",
    "E9",
    "P5",
    red=True,
    via=[(320, 918)],
    lab=(300, 918),
    desc="SSH: deploy.sh, edit .env, issue-keys.sh, docker exec (root on the VM)",
)

# ---------- flow table ----------
tx, ty = 1660, 110
table_at = len(parts)
add("")
text(tx, ty - 4, "Data flows", 16, "bold")
y = ty + 20
for fid, desc, red in flows:
    text(tx, y, fid, 12.5, "bold", "#d0342c" if red else "#111")
    words, line, lines = desc.split(), "", []
    for w_ in words:
        if len(line) + len(w_) + 1 > 36:
            lines.append(line)
            line = w_
        else:
            line = (line + " " + w_).strip()
    lines.append(line)
    for i, line_text in enumerate(lines):
        text(tx + 38, y + i * 15, line_text, 12, fill="#d0342c" if red else "#333")
    y += 15 * len(lines) + 6
text(tx, y + 8, "Red: flows across a trust boundary", 12, "bold", "#d0342c")
text(tx, y + 23, "with weak or no authentication", 12, "bold", "#d0342c")
text(tx, y + 38, "(threats in Q9.1).", 12, "bold", "#d0342c")
parts[table_at] = (
    f'<rect x="{tx - 10}" y="{ty - 24}" width="{W - tx}" height="{y + 50 - ty + 24}" fill="#fafafa" stroke="#ccc"/>'
)

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="Helvetica, Arial, sans-serif">
<defs>
<marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#333"/></marker>
<marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#d0342c"/></marker>
</defs>
{chr(10).join(parts)}
</svg>
'''
open(out, "w").write(svg)
