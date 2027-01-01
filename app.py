"""Migration demo page: compares MySQL and Oracle record by record.

Install:  pip install flask pymysql cryptography oracledb
Run:      python app.py
Open:     http://127.0.0.1:5000
"""
import os
import subprocess
import sys
import threading
from pathlib import Path

import oracledb
import pymysql
from flask import Flask, Response, abort, jsonify, request

from schema_check import compare_schema

app = Flask(__name__)
FOLDER = Path(__file__).resolve().parent

MYSQL = dict(host="127.0.0.1", port=3307, user="root", password="demo123",
             database="shop_db", charset="utf8mb4", connect_timeout=5)
ORACLE = dict(user="shop", password="demo123", dsn="127.0.0.1:1521/FREEPDB1")

# The only commands the page may run
SCRIPTS = {
    "merge": ["migrate_merge.py"],
    "procedure": ["test1_procedure.py"],
    "security": ["test2_security.py"],
    "performance": ["test3_performance.py"],
    "constraints": ["test5_constraints.py"],
    "fail": ["example_failures.py", "fail"],
    "fixed": ["example_failures.py", "fixed"],
    **{mode: ["example_advanced.py", mode] for mode in ("objects-fail", "objects-fixed", "live-fail", "live-fixed")},
    "golive": ["test4_rollback.py", "golive"],
    "rollback": ["test4_rollback.py", "rollback"],
}
running = threading.Lock()


def connect(db):
    return pymysql.connect(**MYSQL) if db == "MySQL" else oracledb.connect(**ORACLE)


def first_line(exc):
    return str(exc).splitlines()[0] if str(exc) else type(exc).__name__


# ---------- reading and comparing ----------

def read_side(db):
    side = {"error": None, "customers": {}, "orders": {}, "map": {"customers": {}, "orders": {}}}
    try:
        conn = connect(db)
    except Exception as exc:
        side["error"] = first_line(exc)
        return side
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, name, phone FROM customers ORDER BY id")
        side["customers"] = {r[0]: {"id": r[0], "name": r[1], "phone": r[2]} for r in cur.fetchall()}
        cur.execute("SELECT id, customer_id, total_amount, order_date FROM orders ORDER BY id")
        side["orders"] = {r[0]: {"id": r[0], "customer": r[1], "amount": f"{r[2]:.2f}", "date": str(r[3])}
                          for r in cur.fetchall()}
        if db == "Oracle":
            try:
                cur.execute("SELECT table_name, old_id, new_id FROM migration_map")
                for table, old_id, new_id in cur.fetchall():
                    side["map"][table][old_id] = new_id
            except Exception:
                pass  # the table exists only after migrate_merge.py has run
    except Exception as exc:
        side["error"] = first_line(exc)
    finally:
        conn.close()
    return side


def pair(mysql_rows, oracle_rows, id_map):
    """Match records through migration_map, or by the same ID when there was no merge."""
    links = {old: new for old, new in id_map.items() if old in mysql_rows and new in oracle_rows}
    if not links:
        links = {id_: id_ for id_ in mysql_rows if id_ in oracle_rows}
    pairs = [(row, oracle_rows.get(links.get(id_))) for id_, row in mysql_rows.items()]
    used = set(links.values())
    pairs += [(None, row) for id_, row in oracle_rows.items() if id_ not in used]
    return pairs, links


def compare_customer(a, b, merged):
    if b is None:
        return "problem", "Missing in Oracle"
    if a is None:
        return "extra", "Only in Oracle"
    if (a["phone"] or None) != (b["phone"] or None):
        return "problem", "Phone is different"
    if a["name"] != b["name"]:
        if merged and a["phone"]:
            return "accepted", "Same phone, Oracle name kept"
        return "problem", "Name is different"
    if a["phone"] != b["phone"]:
        return "accepted", "Empty in MySQL, NULL in Oracle"
    return "match", "Match"


def compare_order(a, b, customer_links):
    if b is None:
        return "problem", "Missing in Oracle"
    if a is None:
        return "extra", "Only in Oracle"
    if a["amount"] != b["amount"]:
        return "problem", "Amount is different"
    if a["date"] != b["date"]:
        return "problem", "Time is different"
    if customer_links.get(a["customer"]) != b["customer"]:
        return "problem", "Linked to another customer"
    return "match", "Match"


@app.get("/api/data")
def data():
    mysql, oracle = read_side("MySQL"), read_side("Oracle")
    result = {"errors": {"MySQL": mysql["error"], "Oracle": oracle["error"]}, "customers": [], "orders": []}
    if mysql["error"] or oracle["error"]:
        return jsonify(result)
    customers, links = pair(mysql["customers"], oracle["customers"], oracle["map"]["customers"])
    orders, _ = pair(mysql["orders"], oracle["orders"], oracle["map"]["orders"])
    merged = bool(oracle["map"]["customers"])
    for a, b in customers:
        status, note = compare_customer(a, b, merged)
        result["customers"].append({"status": status, "note": note, "mysql": a, "oracle": b})
    for a, b in orders:
        status, note = compare_order(a, b, links)
        names = [side["customers"].get(row["customer"], {}).get("name") if row else None
                 for side, row in ((mysql, a), (oracle, b))]
        result["orders"].append({"status": status, "note": note, "mysql": a and {**a, "name": names[0]},
                                 "oracle": b and {**b, "name": names[1]}})
    return jsonify(result)


@app.get("/api/schema")
def schema():
    conns = []
    try:
        for db in ("MySQL", "Oracle"):
            conns.append(connect(db))
        return jsonify({"error": None, **compare_schema(*conns)})
    except Exception as exc:
        return jsonify({"error": first_line(exc), "columns": [], "constraints": [], "indexes": [], "objects": []})
    finally:
        for conn in conns:
            conn.close()


EXAMPLES = {"products": ("id", "name", "price", "description", "updated_at"),
            "reviews": ("id", "product_id", "reviewer", "email", "rating"),
            "tickets": ("id", "title", "status", "priority", "changes"),
            "live_orders": ("id", "customer", "amount", "updated_at")}
LABELS = {"updated_at": "update time"}
# Clearer reasons for the examples that test defaults and triggers
NOTES = {("tickets", "status"): "no default in Oracle, so the status is empty",
         ("tickets", "changes"): "the trigger did not run, so the change was not counted"}


def read_table(conn, table):
    cur = conn.cursor()
    cur.execute(f"SELECT * FROM {table} ORDER BY id")
    names = [d[0].lower() for d in cur.description]
    return names, {row[0]: dict(zip(names, row)) for row in cur.fetchall()}


def show(column, value):
    if value is None:
        return "NULL"
    return f"{value:.2f}" if column in ("price", "amount") else str(value)


def compare_example(mysql_conn, oracle_conn, table, columns, errors):
    _, left = read_table(mysql_conn, table)
    existing, right = read_table(oracle_conn, table)
    products = read_table(oracle_conn, "products")[1] if table == "reviews" else None
    live, rows = table == "live_orders", []

    def add(note, a, b, detail=""):
        cells = [x and {"cells": [show(c, x[c]) if c in x else "no column" for c in columns]} for x in (a, b)]
        rows.append({"table": table, "status": "problem" if note else "match", "detail": detail,
                     "note": note[0].upper() + note[1:] if note else "Match", "mysql": cells[0], "oracle": cells[1]})

    for id_, a in left.items():
        b = right.get(id_)
        if b is None:
            missing = "added during the copy, so it was missed" if live else "missing in Oracle"
            reason, detail = errors.get((table, id_), (missing, ""))
            add(reason, a, None, detail)
            continue
        changed = []
        for column in columns:
            old, new = show(column, a[column]), show(column, b[column]) if column in existing else None
            if new is None:
                if old != "NULL":
                    changed.append(f"{column} was lost")
            elif old != new and not (live and column == "updated_at"):
                changed.append(NOTES.get((table, column)) or (
                    f"changed after it was copied: {column} should be {old}, not {new}" if live else
                    f"{LABELS.get(column, column)} changed from {old} to {new}"))
        if products is not None and b["product_id"] not in products:
            changed.append("its product is not in Oracle")
        add(", ".join(changed), a, b)
    for id_, b in right.items():
        if id_ not in left:
            add("deleted in MySQL, but still in Oracle" if live else "not in MySQL", None, b)
    return rows


@app.get("/api/examples")
def examples():
    """Compare the example tables made by example_failures.py and example_advanced.py."""
    result = {"created": {}, **{table: [] for table in EXAMPLES}}
    conns = []
    try:
        for db in ("MySQL", "Oracle"):
            conns.append(connect(db))
        errors = {}
        try:
            cur = conns[1].cursor()
            cur.execute("SELECT table_name, row_id, reason, detail FROM migration_errors")
            errors = {(r[0], r[1]): (r[2], r[3]) for r in cur.fetchall()}
        except Exception:
            pass
        for table, columns in EXAMPLES.items():
            try:
                result[table] = compare_example(*conns, table, columns, errors)
                result["created"][table] = True
            except Exception:
                pass  # this example has not been created yet
    except Exception:
        pass  # the connection error is already shown by /api/data
    finally:
        for conn in conns:
            conn.close()
    return jsonify(result)


@app.get("/api/search")
def search():
    """Search inside each database, because they treat upper and lower case differently."""
    name, fix = request.args.get("name", "").strip(), request.args.get("fix") == "1"
    found = {}
    for db in ("MySQL", "Oracle"):
        mark = "%s" if db == "MySQL" else ":1"
        where = f"UPPER(name) = UPPER({mark})" if fix and db == "Oracle" else f"name = {mark}"
        try:
            conn = connect(db)
            try:
                cur = conn.cursor()
                cur.execute(f"SELECT id, name FROM customers WHERE {where} ORDER BY id", [name])
                found[db] = {"rows": [{"id": r[0], "name": r[1]} for r in cur.fetchall()]}
            finally:
                conn.close()
        except Exception as exc:
            found[db] = {"error": first_line(exc)}
    return jsonify(found)


# ---------- changing data and running scripts ----------

@app.before_request
def only_from_this_page():
    # Other websites cannot send this header to your PC, so they cannot use these actions
    if request.method == "POST" and request.headers.get("X-Demo") != "1":
        abort(403)


@app.post("/api/add")
def add():
    body = request.get_json()
    name, phone = body["name"].strip(), body["phone"].strip()
    targets = ("MySQL", "Oracle") if body["target"] == "both" else (body["target"],)
    if not name or not set(targets) <= {"MySQL", "Oracle"}:
        abort(400)
    result, ids = {}, {}
    for db in targets:
        try:
            conn = connect(db)
            try:
                cur = conn.cursor()
                if db == "MySQL":
                    cur.execute("INSERT INTO customers (name, phone) VALUES (%s, %s)", (name, phone))
                    ids[db] = cur.lastrowid
                else:
                    new_id = cur.var(int)
                    cur.execute("INSERT INTO customers (name, phone) VALUES (:1, :2) RETURNING id INTO :3",
                                [name, phone, new_id])
                    ids[db] = int(new_id.getvalue()[0])
                    if "MySQL" in ids:
                        try:  # remember that both records are the same customer
                            cur.execute("INSERT INTO migration_map (table_name, old_id, new_id) "
                                        "VALUES (:1, :2, :3)", ["customers", ids["MySQL"], ids[db]])
                        except Exception:
                            pass  # no merge yet, so records are matched by ID
                conn.commit()
                result[db] = {"ok": True, "text": f"Saved with ID {ids[db]}"}
            finally:
                conn.close()
        except Exception as exc:
            result[db] = {"ok": False, "text": first_line(exc)}
    return jsonify(result)


@app.post("/api/delete")
def delete():
    body = request.get_json()
    db, id_ = body["db"], int(body["id"])
    if db not in ("MySQL", "Oracle"):
        abort(400)
    try:
        conn = connect(db)
        try:
            conn.cursor().execute(f"DELETE FROM customers WHERE id = {'%s' if db == 'MySQL' else ':1'}", [id_])
            conn.commit()
        finally:
            conn.close()
        try:  # forget the link, so that a later merge treats the customer as new
            conn = connect("Oracle")
            try:
                column = "old_id" if db == "MySQL" else "new_id"
                conn.cursor().execute(
                    f"DELETE FROM migration_map WHERE table_name = 'customers' AND {column} = :1", [id_])
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass
        return jsonify({"ok": True, "text": f"Customer {id_} deleted from {db}"})
    except Exception as exc:
        text = first_line(exc)
        if "ORA-02292" in text or "1451" in text:
            text = "This customer has orders, so the database refused to delete them"
        return jsonify({"ok": False, "text": text})


@app.post("/api/run/<key>")
def run_script(key):
    if key not in SCRIPTS:
        abort(404)
    script, *arguments = SCRIPTS[key]
    if not (FOLDER / script).exists():
        return jsonify({"ok": False, "output": f"{script} is not in the same folder as app.py"})
    if not running.acquire(blocking=False):
        return jsonify({"ok": False, "output": "Another script is still running. Try again when it finishes."})
    try:
        done = subprocess.run([sys.executable, script, *arguments], cwd=FOLDER, capture_output=True, text=True,
                              encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=300)
        output = (done.stdout + done.stderr).strip("\n")
        return jsonify({"ok": done.returncode == 0 and "FAIL" not in output, "output": output})
    except subprocess.TimeoutExpired:
        return jsonify({"ok": False, "output": "Stopped after 5 minutes."})
    finally:
        running.release()


@app.get("/")
def home():
    return Response(PAGE, mimetype="text/html")


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Migration check: MySQL to Oracle</title>
<style>
:root { color-scheme: light dark;
  --page:#f3f5f4; --card:#fff; --ink:#17211d; --soft:#56645e; --line:#d9e0dc; --hover:#f0f4f2; --accent:#0b5d4b; --on:#fff;
  --match:#17693a; --match-bg:#e2f3e8; --accepted:#7a5200; --accepted-bg:#fbefd3; --extra:#1f4f8f; --extra-bg:#e3edfa; --problem:#a3241c; --problem-bg:#fbe5e3; }
@media (prefers-color-scheme: dark) { :root {
  --page:#121715; --card:#1b2220; --ink:#e8eeeb; --soft:#a3b1ab; --line:#313b37; --hover:#232c29; --accent:#5cc9ab; --on:#0c1512;
  --match:#7ed6a0; --match-bg:#17362a; --accepted:#f0c46a; --accepted-bg:#3a2f14; --extra:#96bff5; --extra-bg:#1b2d45; --problem:#ff9d94; --problem-bg:#44201d; } }
* { box-sizing:border-box; } body { margin:0; background:var(--page); color:var(--ink); font:16px/1.5 "Segoe UI",system-ui,sans-serif; }
main { max-width:1240px; margin:0 auto; padding:24px; display:grid; gap:16px; grid-template-columns:minmax(0,1fr) 320px; }
header { grid-column:1/-1; display:flex; flex-wrap:wrap; gap:8px 16px; align-items:center; }
h1 { font-size:26px; line-height:1.2; margin:0; flex:1 1 320px; text-wrap:balance; } h2 { font-size:18px; margin:0 0 8px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; min-width:0; }
.wide { grid-column:1/-1; } .side { display:grid; gap:16px; align-content:start; } .soft { color:var(--soft); font-size:14px; } p { margin:0 0 8px; }
button,input,select { font:inherit; color:inherit; border:1px solid var(--line); border-radius:7px; background:var(--card); padding:7px 12px; min-height:38px; }
button { cursor:pointer; } button:hover { background:var(--hover); } button:disabled { opacity:.55; cursor:default; }
button.main { background:var(--accent); color:var(--on); border-color:var(--accent); font-weight:600; } button.main:hover { filter:brightness(1.1); }
:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
label { display:block; font-size:14px; margin-bottom:10px; } label input:not([type=checkbox]),label select { display:block; width:100%; margin-top:3px; }
.check { display:flex; gap:8px; align-items:center; } .check input { min-height:0; }
.db { font-size:14px; display:inline-flex; align-items:center; gap:6px; } .db::before { content:""; width:9px; height:9px; border-radius:50%; background:var(--soft); }
.db.on::before { background:var(--match); } .db.off::before { background:var(--problem); }
#verdict { font-size:20px; font-weight:600; } #verdict.match { color:var(--match); } #verdict.problem { color:var(--problem); }
.numbers { display:flex; flex-wrap:wrap; gap:12px 40px; margin-top:12px; } .numbers b { display:block; font-size:22px; font-variant-numeric:tabular-nums; }
.bar { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; align-items:center; }
.bar button[aria-pressed=true] { background:var(--ink); color:var(--card); border-color:var(--ink); } .gap { flex:1; }
.scroll { overflow-x:auto; } table { border-collapse:collapse; width:100%; } th { font-size:13px; color:var(--soft); font-weight:600; }
th,td { text-align:left; padding:9px 10px; border-bottom:1px solid var(--line); vertical-align:top; } .first { border-left:1px solid var(--line); }
tbody tr.row:hover { background:var(--hover); } tr.row.click { cursor:pointer; } .num { font-variant-numeric:tabular-nums; white-space:nowrap; }
.tag { display:inline-block; border-radius:5px; padding:1px 8px; font-size:13px; font-weight:600; }
.match.tag { color:var(--match); background:var(--match-bg); } .accepted.tag { color:var(--accepted); background:var(--accepted-bg); }
.extra.tag { color:var(--extra); background:var(--extra-bg); } .problem.tag { color:var(--problem); background:var(--problem-bg); }
.nil { color:var(--soft); font-style:italic; } .open { border:0; background:none; padding:0; min-height:0; text-align:left; text-decoration:underline dotted; text-underline-offset:3px; }
.open:hover { background:none; } .detail td { background:var(--hover); } .detail ul { margin:4px 0 10px; padding-left:20px; } .cols { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
#scenarios { display:grid; grid-template-columns:repeat(auto-fit,minmax(215px,1fr)); gap:12px; }
#scenarios button { text-align:left; border-radius:10px; padding:14px 16px; display:grid; gap:4px; justify-items:start; align-items:start; align-content:start; } #scenarios b { font-size:17px; }
#scenarios button[aria-pressed=true] { border-color:var(--accent); box-shadow:inset 0 0 0 1px var(--accent); }
#reasons { margin:12px 0 0; padding-left:22px; } #reasons:empty { display:none; } #reasons li { margin-bottom:8px; overflow-wrap:anywhere; }
#example { display:flex; flex-wrap:wrap; gap:8px; margin-top:14px; } [hidden] { display:none !important; } main.full #records { grid-column:1/-1; }
.results p { margin:6px 0; overflow-wrap:anywhere; font-size:14px; }
.tests { display:grid; grid-template-columns:repeat(auto-fit,minmax(250px,1fr)); gap:8px 24px; } .test { display:flex; gap:12px; align-items:center; justify-content:space-between; padding:8px 0; border-top:1px solid var(--line); }
.test b { display:block; } .test span { font-size:13px; color:var(--soft); } .test .tag { font-size:13px; }
pre { background:#101614; color:#dfe9e4; border-radius:8px; padding:14px; overflow:auto; max-height:380px; font:14px/1.5 Consolas,monospace; margin:12px 0 0; }
@media (max-width:900px) { main { grid-template-columns:minmax(0,1fr); padding:16px; } }
</style></head><body><main>
<header><h1>Migration check: MySQL to Oracle</h1><span class="db" id="db-MySQL">MySQL</span><span class="db" id="db-Oracle">Oracle</span><button id="refresh">Refresh</button></header>

<section class="wide" id="scenarios" aria-label="Choose what to check"></section>

<section class="card wide" aria-live="polite"><div id="verdict">Loading…</div><div class="soft" id="reason"></div><div class="numbers" id="numbers"></div><ol id="reasons"></ol><div id="example"></div></section>

<section class="card" id="records">
  <div class="bar" id="tabs"></div>
  <div class="bar" id="filters" aria-label="Filter by result"></div>
  <div class="scroll"><table><thead id="head"></thead><tbody id="body"></tbody></table></div>
</section>

<div class="side" id="forms">
  <form class="card" id="add"><h2>Add a customer</h2>
    <label>Name <input name="name" maxlength="40" required></label>
    <label>Phone <input name="phone" maxlength="20" placeholder="Leave empty to test NULL"></label>
    <label>Add to <select name="target"><option value="both">Both databases</option><option value="MySQL">MySQL only</option><option value="Oracle">Oracle only</option></select></label>
    <button class="main">Add customer</button><div class="results" id="add-result" role="status"></div></form>
  <form class="card" id="search"><h2>Search test</h2>
    <label>Exact name <input name="name" placeholder="rahim" required></label>
    <label class="check"><input type="checkbox" name="fix"> Use the Oracle search fix</label>
    <button>Search both</button><div class="results" id="search-result" role="status"></div></form>
</div>

<section class="card wide"><h2>Run a migration or test</h2><div class="tests" id="tests"></div><div id="output" role="status"></div></section>
</main>
<script>
const $ = id => document.getElementById(id);
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter(c => c !== null && c !== undefined));
  return node;
}
async function api(path, body) {
  const options = body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Demo': '1'}, body: JSON.stringify(body)};
  const reply = await fetch(path, options);
  if (!reply.ok) throw new Error('The page got error ' + reply.status);
  return reply.json();
}
const LABELS = {all: 'All', match: 'Match', accepted: 'Accepted difference', extra: 'Only in Oracle', problem: 'Problem'};
let data = {customers: [], orders: [], columns: [], constraints: [], errors: {}, schemaError: null, products: [], reviews: [], tickets: [], live_orders: [], indexes: [], objects: [], created: {}}, scene = 'main', view = 'customers', filter = 'all', opened = null;

async function load() {
  $('refresh').disabled = true;
  try {
    const [records, schema, examples] = await Promise.all([api('/api/data'), api('/api/schema'), api('/api/examples')]);
    data = {...records, ...examples, columns: schema.columns, constraints: schema.constraints, indexes: schema.indexes, objects: schema.objects, schemaError: schema.error}; draw();
  }
  catch (e) { $('verdict').className = 'problem'; $('verdict').textContent = 'Can\'t reach app.py'; $('reason').textContent = 'Check that it is still running in PowerShell, then refresh.'; }
  $('refresh').disabled = false;
}
const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
function draw() {
  const broken = Object.entries(data.errors).filter(([, e]) => e);
  for (const db of ['MySQL', 'Oracle']) $('db-' + db).className = 'db ' + (data.errors[db] ? 'off' : 'on');
  drawScenes();
  const S = SCENES[scene], main = scene === 'main', all = S.views.flatMap(v => data[v]), bad = rows => rows.filter(r => r.status === 'problem');
  const inSchema = bad(SCHEMA_VIEWS.flatMap(v => rowsOf(scene, v))).length + (main && data.schemaError ? 1 : 0), problems = problemsOf(scene).length + (main && data.schemaError ? 1 : 0);
  $('forms').hidden = !main; document.querySelector('main').className = main ? '' : 'full';
  drawReasons(broken.length > 0);
  if (!main && !broken.length) {
    $('verdict').className = !data.created[scene] ? '' : problems ? 'problem' : 'match';
    $('verdict').textContent = !data.created[scene] ? 'These example tables are not created yet' : problems ? S.name + ' failed: ' + plural(problems, 'problem') : S.name + ' passed: everything is correct';
    $('reason').textContent = data.created[scene] && !problems ? 'The mistakes are corrected, and the same checks now pass' : S.about; $('numbers').replaceChildren(); drawTable(); return;
  }
  const count = (key, side) => data[key].filter(r => r[side]).length;
  const sum = side => data.orders.reduce((t, r) => t + (r[side] ? Math.round(r[side].amount * 100) : 0), 0) / 100;
  const ok = !broken.length && !problems && count('customers', 'mysql') > 0;
  $('verdict').className = ok ? 'match' : broken.length || problems ? 'problem' : '';
  $('verdict').textContent = broken.length ? broken.map(([db]) => db).join(' and ') + ' can\'t be read' : problems ? plural(problems, 'problem') + ' found' : ok ? 'Data and schema are correct in Oracle' : 'MySQL has no customers yet';
  const extra = all.filter(r => r.status === 'extra').length, accepted = all.filter(r => r.status === 'accepted').length;
  $('reason').textContent = broken.length ? broken.map(([db, e]) => db + ': ' + e).join('  |  ') : [data.schemaError ? 'Schema can\'t be read: ' + data.schemaError : inSchema && plural(inSchema, 'problem') + ' in the schema', accepted && plural(accepted, 'accepted difference'), extra && plural(extra, 'record') + ' only in Oracle'].filter(Boolean).join(', ');
  $('numbers').replaceChildren(...(broken.length ? [] : [['Customers', count('customers', 'mysql'), count('customers', 'oracle')], ['Orders', count('orders', 'mysql'), count('orders', 'oracle')], ['Order total', sum('mysql').toFixed(2), sum('oracle').toFixed(2)]])
    .map(([name, a, b]) => el('div', {}, el('span', {className: 'soft', textContent: name + ', MySQL → Oracle'}), el('b', {textContent: a + ' → ' + b}))));
  drawTable();
}
const SCHEMA_VIEWS = ['columns', 'constraints', 'indexes', 'objects'];
const SCENES = {
  main: {name: 'Customers and orders', kind: 'The main migration', views: ['customers', 'orders']},
  products: {name: 'Products', kind: 'Schema failure example', run: ['fail', 'fixed'], about: 'Example of schema failures: the Oracle columns don\'t fit the data', views: ['products']},
  reviews: {name: 'Reviews', kind: 'Constraint failure example', run: ['fail', 'fixed'], about: 'Example of constraint failures: the Oracle rules are missing, off or wrong', views: ['reviews']},
  tickets: {name: 'Tickets', kind: 'Index, default, view and trigger example', run: ['objects-fail', 'objects-fixed'], about: 'All rows were copied, but Oracle doesn\'t behave like MySQL', views: ['tickets']},
  live_orders: {name: 'Live orders', kind: 'Data that changes during the copy', run: ['live-fail', 'live-fixed'], about: 'Users kept working in MySQL while the data was being copied', views: ['live_orders']}};
const rowsOf = (s, v) => SCHEMA_VIEWS.includes(v) ? data[v].filter(r => s === 'main' ? !(r.table in SCENES) : r.table === s) : data[v];
const problemsOf = s => [...SCENES[s].views, ...SCHEMA_VIEWS].flatMap(v => rowsOf(s, v).filter(r => r.status === 'problem').map(r => ({...r, view: v})));
function choose(key) { scene = key; view = SCENES[key].views[0]; filter = 'all'; opened = null; draw(); document.querySelector('#scenarios [aria-pressed=true]')?.focus(); }
function drawScenes() {
  const broken = Object.values(data.errors).some(Boolean);
  $('scenarios').replaceChildren(...Object.entries(SCENES).map(([key, s]) => {
    const n = problemsOf(key).length + (key === 'main' && data.schemaError ? 1 : 0), ready = !broken && (key === 'main' || data.created[key]);
    const b = el('button', {onclick: () => choose(key)}, el('b', {textContent: s.name}), el('span', {className: 'tag ' + (!ready ? 'extra' : n ? 'problem' : 'match'), textContent: broken ? 'Not connected' : !ready ? 'Not created yet' : n ? 'Failed: ' + plural(n, 'problem') : 'Passed'}), el('span', {className: 'soft', textContent: s.kind}));
    b.setAttribute('aria-pressed', key === scene); return b;
  }));
}
const FIXES = {'Default value is missing': 'Add the same DEFAULT to the Oracle column', 'Default value is different': 'Use the same DEFAULT as MySQL', 'The view returns different rows': 'Use the same condition as the MySQL view', 'Text is too short': 'Make the Oracle column as long as the MySQL one', 'Loses decimals': 'Use NUMBER(10,2), the same as DECIMAL(10,2)', 'Drops fractions of a second': 'Use TIMESTAMP(6), not DATE', 'Counts bytes, so Bangla may not fit': 'Write CHAR after the length, as in VARCHAR2(20 CHAR)', 'Switched off in Oracle': 'Switch it on with ENABLE, after correcting the old rows', 'Missing, or worded differently': 'Use the same condition as MySQL'};
function drawReasons(broken) {
  const main = scene === 'main';
  $('reasons').replaceChildren(...(broken ? [] : problemsOf(scene)).map(r => {
    const x = r.mysql || r.oracle, schema = SCHEMA_VIEWS.includes(r.view);
    const where = r.view === 'columns' ? 'Column ' + x.cells[0] : r.view === 'constraints' ? x.cells[0] + ' on ' + x.cells[1] : r.view === 'indexes' ? 'Index on ' + x.cells[0] : r.view === 'objects' ? x.cells[0] + ' ' + x.cells[1] : r.view.slice(0, -1).replace('_', ' ').replace(/^./, c => c.toUpperCase()) + ' ' + (x.cells ? x.cells[0] : x.id);
    const fix = r.fix || (schema ? FIXES[r.note] || (r.note === 'Missing in Oracle' ? r.view === 'objects' ? 'Create it in Oracle' : 'Add it to the Oracle table' : '') : '');
    return el('li', {}, el('b', {textContent: where + ': '}), r.note, fix && el('div', {className: 'soft', textContent: 'Fix: ' + fix}), r.detail && el('div', {className: 'soft', textContent: r.detail}));
  }));
  const button = (text, key, strong) => el('button', {textContent: text, className: strong ? 'main' : '', onclick: e => runExample(key, e.target)});
  $('example').replaceChildren(...(main || broken ? [] : !data.created[scene] ? [button('Create this example', SCENES[scene].run[0], true)] : [button(scene === 'live_orders' ? 'Copy again with a catch-up' : 'Fix and migrate again', SCENES[scene].run[1], true), button('Show the failures again', SCENES[scene].run[0])]));
}
async function runExample(key, button) {
  button.parentNode.querySelectorAll('button').forEach(b => b.disabled = true); button.textContent = 'Running…';
  const reply = await api('/api/run/' + key, {}).catch(e => ({output: e.message}));
  $('output').replaceChildren(el('pre', {textContent: reply.output, tabIndex: 0})); load();
}
function drawTable() {
  $('tabs').replaceChildren(...[...SCENES[scene].views, ...SCHEMA_VIEWS.filter((v, i) => i < 2 || rowsOf(scene, v).length)].map(v => { const b = el('button'); b.dataset.view = v; return b; }));
  for (const b of $('tabs').children) b.setAttribute('aria-pressed', b.dataset.view === view);
  const rows = rowsOf(scene, view);
  for (const b of $('tabs').children) { const n = rowsOf(scene, b.dataset.view).filter(r => r.status === 'problem').length; b.textContent = (b.dataset.view === 'objects' ? 'Views and triggers' : (b.dataset.view[0].toUpperCase() + b.dataset.view.slice(1)).replace('_', ' ')) + (n ? ' (' + plural(n, 'problem') + ')' : ''); }
  if (filter !== 'all' && !rows.some(r => r.status === filter)) filter = 'all';
  $('filters').replaceChildren(...Object.entries(LABELS).map(([key, label]) => {
    const n = key === 'all' ? rows.length : rows.filter(r => r.status === key).length;
    const b = el('button', {textContent: label + ' (' + n + ')', disabled: !n, onclick: () => { filter = key; drawTable(); }});
    b.setAttribute('aria-pressed', filter === key); return b;
  }));
  const fields = FIELDS[view];
  $('head').replaceChildren(
    el('tr', {}, el('th', {textContent: 'Result', rowSpan: 2}), el('th', {textContent: 'MySQL', colSpan: fields.length, className: 'first'}), el('th', {textContent: 'Oracle', colSpan: fields.length, className: 'first'})),
    el('tr', {}, ...[0, 1].flatMap(() => fields.map((f, i) => el('th', {textContent: f, className: i ? '' : 'first'})))));
  const shown = rows.filter(r => filter === 'all' || r.status === filter);
  $('body').replaceChildren(...shown.flatMap(r => {
    const key = view + (r.mysql ? 'm' + r.mysql.id : 'o' + r.oracle?.id), canOpen = view === 'customers';
    const toggle = () => { opened = opened === key ? null : key; drawTable(); document.querySelector('[data-key="' + key + '"]')?.focus(); };
    const note = canOpen ? el('button', {className: 'open', title: 'Show orders', onclick: e => { e.stopPropagation(); toggle(); }}, tag(r)) : tag(r);
    if (canOpen) { note.dataset.key = key; note.setAttribute('aria-expanded', opened === key); }
    const line = el('tr', {className: 'row' + (canOpen ? ' click' : ''), onclick: canOpen ? toggle : null}, el('td', {}, note), ...cells(r.mysql), ...cells(r.oracle));
    return opened === key ? [line, detail(r)] : [line];
  }));
  if (!shown.length) $('body').append(el('tr', {}, el('td', {colSpan: 11, className: 'soft', textContent: 'No records to show'})));
}
const FIELDS = {customers: ['ID', 'Name', 'Phone'], orders: ['ID', 'Customer', 'Amount', 'Time'], columns: ['Column', 'Type', 'Rule'], constraints: ['Constraint', 'Where', 'State'], products: ['ID', 'Name', 'Price', 'Description', 'Updated'], reviews: ['ID', 'Product', 'Reviewer', 'Email', 'Rating'], tickets: ['ID', 'Title', 'Status', 'Priority', 'Changes'], live_orders: ['ID', 'Customer', 'Amount', 'Updated'], indexes: ['Index on', 'Name'], objects: ['Kind', 'Name', 'State']};
const tag = r => el('span', {className: 'tag ' + r.status, textContent: r.note});
function cells(x) {
  if (!x) return [el('td', {className: 'first nil', colSpan: FIELDS[view].length, textContent: 'Not here'})];
  if (x.cells) return x.cells.map((text, i) => el('td', {className: (i ? '' : 'first') + (text === 'NULL' || text === 'no column' ? ' nil' : ''), textContent: text}));
  const id = el('td', {className: 'first num', textContent: x.id});
  if (view === 'orders') return [id, el('td', {textContent: x.name}), el('td', {className: 'num', textContent: x.amount}), el('td', {className: 'num', textContent: x.date})];
  const phone = x.phone === null ? el('td', {className: 'nil', textContent: 'NULL'}) : x.phone === '' ? el('td', {className: 'nil', textContent: 'empty'}) : el('td', {className: 'num', textContent: x.phone});
  return [id, el('td', {textContent: x.name}), phone];
}
function detail(r) {
  const part = (db, x) => {
    if (!x) return el('div', {}, el('b', {textContent: db}), el('p', {className: 'soft', textContent: 'This customer is not in ' + db + '.'}));
    const orders = data.orders.map(o => o[db.toLowerCase()]).filter(o => o && o.customer === x.id);
    const say = el('p', {className: 'soft'});
    let sure = false;
    const remove = el('button', {textContent: 'Delete from ' + db, onclick: async () => {
      if (!sure) { sure = true; remove.textContent = 'Click again to delete ' + x.name; return; }
      remove.disabled = true;
      const reply = await api('/api/delete', {db, id: x.id}).catch(e => ({ok: false, text: e.message}));
      if (reply.ok) { opened = null; load(); } else { say.textContent = reply.text; sure = false; remove.disabled = false; remove.textContent = 'Delete from ' + db; }
    }});
    return el('div', {}, el('b', {textContent: db + ', ' + plural(orders.length, 'order')}), orders.length ? el('ul', {}, ...orders.map(o => el('li', {className: 'num', textContent: o.amount + ' at ' + o.date}))) : el('p', {}), remove, say);
  };
  return el('tr', {className: 'detail'}, el('td', {colSpan: 7}, el('div', {className: 'cols'}, part('MySQL', r.mysql), part('Oracle', r.oracle))));
}
const line = (db, status, text) => el('p', {}, el('span', {className: 'tag ' + status, textContent: db}), ' ' + text);
$('tabs').onclick = e => { if (e.target.dataset.view) { view = e.target.dataset.view; filter = 'all'; opened = null; drawTable(); } };
$('refresh').onclick = load;
$('add').onsubmit = async e => {
  e.preventDefault(); const f = e.target, button = f.querySelector('button'); button.disabled = true;
  try {
    const reply = await api('/api/add', {name: f.name.value, phone: f.phone.value, target: f.target.value});
    $('add-result').replaceChildren(...Object.entries(reply).map(([db, r]) => line(db, r.ok ? 'match' : 'problem', r.text)));
    if (Object.values(reply).every(r => r.ok)) { f.name.value = f.phone.value = ''; }
    await load();
  } catch (err) { $('add-result').textContent = err.message; }
  button.disabled = false;
};
$('search').onsubmit = async e => {
  e.preventDefault(); const f = e.target;
  try {
    const reply = await api('/api/search?' + new URLSearchParams({name: f.name.value, fix: f.fix.checked ? '1' : '0'}));
    $('search-result').replaceChildren(...Object.entries(reply).map(([db, r]) => r.error ? line(db, 'problem', r.error) : r.rows.length ? line(db, 'match', 'Found ' + r.rows.map(x => x.name + ' (ID ' + x.id + ')').join(', ')) : line(db, 'problem', 'Not found')));
  } catch (err) { $('search-result').textContent = err.message; }
};
const TESTS = [['merge', 'Merge migration', 'Copies new MySQL records to Oracle'], ['procedure', 'Stored procedure', 'Compares every customer total'], ['security', 'Security', 'Tries actions a read-only user must not do'], ['performance', 'Performance', 'Times 3 queries on 100,000 rows'], ['constraints', 'Constraints', 'Tries to break 6 rules, saves nothing'], ['golive', 'Rollback, step 1', 'Marks the moment Oracle goes live'], ['rollback', 'Rollback, step 2', 'Copies newer Oracle records to MySQL']];
for (const [key, name, about] of TESTS) {
  const result = el('span'), button = el('button', {textContent: 'Run'});
  button.setAttribute('aria-label', 'Run ' + name);
  button.onclick = async () => {
    const buttons = document.querySelectorAll('#tests button'); buttons.forEach(b => b.disabled = true);
    button.textContent = 'Running…'; result.className = ''; result.textContent = '';
    const reply = await api('/api/run/' + key, {}).catch(e => ({ok: false, output: e.message}));
    result.className = 'tag ' + (reply.ok ? 'match' : 'problem'); result.textContent = reply.ok ? (key === 'golive' ? 'Done' : 'Pass') : 'Check output';
    $('output').replaceChildren(el('pre', {textContent: name + '\n\n' + reply.output, tabIndex: 0}));
    $('output').firstChild.scrollTop = 1e6;
    button.textContent = 'Run again'; buttons.forEach(b => b.disabled = false); load();
  };
  $('tests').append(el('div', {className: 'test'}, el('div', {}, el('b', {textContent: name}), el('span', {textContent: about})), el('div', {}, result, ' ', button)));
}
load();
</script></body></html>"""

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
