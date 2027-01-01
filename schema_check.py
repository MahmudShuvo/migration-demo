"""Compares MySQL and Oracle: columns, types, defaults, constraints, indexes, views and triggers."""
import re

# Helper tables made by the demo scripts, not part of the migration
IGNORED = {"migration_map", "golive_marker", "perf_orders", "migration_errors"}
INT_DIGITS = {"tinyint": 3, "smallint": 5, "mediumint": 8, "int": 10, "bigint": 20}
TEXTS = {"tinytext", "text", "mediumtext", "longtext"}
# Views and the example table that they belong to
VIEW_TABLE = {"open_tickets": "tickets"}
RANK = {"match": 0, "accepted": 1, "problem": 2}


def wanted(table):
    return table.lower() not in IGNORED and not table.startswith("BIN$")  # BIN$ = Oracle recycle bin


def fetch(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    return [r for r in cur.fetchall() if wanted(r[0])]


def plain_default(value):
    """Write a default value the same way for both databases."""
    text = str(value).strip() if value is not None else ""
    if re.match(r"(?i)(current_timestamp|now|systimestamp|sysdate|localtimestamp)", text):
        return "current time"
    text = re.sub(r"^'(.*)'$", r"\1", text)
    return None if text == "" or text.upper() == "NULL" else text


# ---------- columns ----------

def mysql_columns(conn):
    sql = """SELECT table_name, column_name, data_type, column_type, character_maximum_length,
                    numeric_precision, numeric_scale, datetime_precision, is_nullable, extra, column_default
             FROM information_schema.columns
             WHERE table_schema = DATABASE() AND table_name NOT IN (
                 SELECT table_name FROM information_schema.views WHERE table_schema = DATABASE())
             ORDER BY table_name, ordinal_position"""
    return {(r[0].lower(), r[1].lower()): dict(
        kind=r[2].lower(), type=r[3], length=r[4], precision=r[5], scale=r[6], fraction=r[7] or 0,
        required=r[8] == "NO", auto="auto_increment" in (r[9] or "").lower(), default=plain_default(r[10])) for r in fetch(conn, sql)}


def oracle_columns(conn):
    sql = """SELECT table_name, column_name, data_type, char_length, char_used,
                    data_precision, data_scale, nullable, identity_column, data_default
             FROM user_tab_columns WHERE table_name NOT IN (SELECT view_name FROM user_views)
             ORDER BY table_name, column_id"""
    columns = {}
    for table, name, kind, length, used, precision, scale, nullable, identity, default in fetch(conn, sql):
        shown = kind
        if "CHAR" in kind:
            shown = f"{kind}({length}{' CHAR' if used == 'C' else ' BYTE' if used == 'B' else ''})"
        elif kind == "NUMBER" and precision is not None:
            shown = f"NUMBER({precision},{scale or 0})"
        columns[table.lower(), name.lower()] = dict(
            kind=kind, type=shown, length=length, used=used, precision=precision, scale=scale,
            required=nullable == "N", auto=identity == "YES",
            default=None if identity == "YES" else plain_default(default))
    return columns


def compare_type(a, b):
    """Can the Oracle column hold everything the MySQL column can hold?"""
    kind, target = a["kind"], b["kind"]
    if kind in INT_DIGITS or kind == "decimal":
        if target != "NUMBER":
            return "accepted", "Check the type by hand"
        whole, scale = (INT_DIGITS[kind], 0) if kind in INT_DIGITS else (a["precision"] - a["scale"], a["scale"])
        if b["precision"] is None:  # no limit, except that scale 0 means whole numbers only
            return ("problem", "Loses decimals") if scale and b["scale"] == 0 else ("match", "")
        if (b["scale"] or 0) < scale:
            return "problem", "Loses decimals"
        return ("match", "") if b["precision"] - (b["scale"] or 0) >= whole else ("problem", "Number is too small")
    if kind in ("varchar", "char"):
        if target in ("CLOB", "NCLOB"):
            return "match", ""
        if "CHAR" not in target:
            return "accepted", "Check the type by hand"
        if b["used"] == "B" and b["length"] < a["length"] * 4:
            return "problem", "Counts bytes, so Bangla may not fit"
        return ("match", "") if b["length"] >= a["length"] else ("problem", "Text is too short")
    if kind in TEXTS:
        return ("match", "") if target in ("CLOB", "NCLOB") else ("problem", "Long text needs CLOB")
    if kind in ("datetime", "timestamp"):
        if target.startswith("TIMESTAMP"):
            return ("match", "") if (b["scale"] or 0) >= a["fraction"] else ("problem", "Drops fractions of a second")
        if target == "DATE":
            return ("problem", "Drops fractions of a second") if a["fraction"] else ("match", "")
    if kind == "date" and target == "DATE":
        return "match", ""
    return "accepted", "Check the type by hand"


def compare_columns(mysql, oracle):
    def side(key, c):
        rule = ", ".join(filter(None, ["required" if c["required"] else "can be empty", "automatic ID" if c["auto"] else "",
                                       f"default {c['default']}" if c["default"] else ""]))
        return {"cells": [".".join(key), c["type"], rule]}

    result = []
    for key, a in mysql.items():
        b = oracle.get(key)
        if b is None:
            result.append({"table": key[0], "status": "problem", "note": "Missing in Oracle", "mysql": side(key, a), "oracle": None})
            continue
        found = [compare_type(a, b)]
        if a["required"] and not b["required"]:
            is_text = a["kind"] in TEXTS | {"varchar", "char"}
            found.append(("accepted", "Can be empty, because '' is NULL") if is_text else ("problem", "No longer required"))
        if b["required"] and not a["required"]:
            found.append(("problem", "Oracle requires a value"))
        if a["auto"] and not b["auto"]:
            found.append(("problem", "No automatic ID"))
        if a["default"] and not b["default"]:
            found.append(("problem", "Default value is missing"))
        elif a["default"] != b["default"]:
            found.append(("problem", "Default value is different"))
        status = max((s for s, _ in found), key=RANK.get)
        note = "; ".join(n for s, n in found if n and s == status) or "Match"
        result.append({"table": key[0], "status": status, "note": note, "mysql": side(key, a), "oracle": side(key, b)})
    result += [{"table": key[0], "status": "extra", "note": "Only in Oracle", "mysql": None, "oracle": side(key, b)}
               for key, b in oracle.items() if key not in mysql]
    return result


# ---------- constraints ----------

def plain(condition):
    return re.sub(r"[`\"()\s]", "", condition or "").lower()


def mysql_constraints(conn):
    found = {}
    sql = """SELECT tc.table_name, tc.constraint_name, tc.constraint_type, k.column_name,
                    k.referenced_table_name, k.referenced_column_name
             FROM information_schema.table_constraints tc
             JOIN information_schema.key_column_usage k
               ON k.table_schema = tc.table_schema AND k.table_name = tc.table_name
              AND k.constraint_name = tc.constraint_name
             WHERE tc.table_schema = DATABASE()
             ORDER BY tc.table_name, tc.constraint_name, k.ordinal_position"""
    for table, name, kind, column, to_table, to_column in fetch(conn, sql):
        rule = found.setdefault((table, name), {"kind": kind.capitalize(), "table": table.lower(), "columns": [], "to": []})
        rule["columns"].append(column.lower())
        if to_table:
            rule["to"].append(f"{to_table.lower()}.{to_column.lower()}")
    sql = """SELECT tc.table_name, tc.constraint_name, c.check_clause
             FROM information_schema.table_constraints tc
             JOIN information_schema.check_constraints c
               ON c.constraint_schema = tc.constraint_schema AND c.constraint_name = tc.constraint_name
             WHERE tc.table_schema = DATABASE() AND tc.constraint_type = 'CHECK'"""
    for table, name, clause in fetch(conn, sql):
        found[table, name] = {"kind": "Check", "table": table.lower(), "columns": [plain(clause)], "to": [],
                              "text": re.sub(r"^\((.*)\)$", r"\1", clause.replace("`", ""))}
    return [{**rule, "state": "On"} for rule in found.values()]


def oracle_constraints(conn):
    columns = {}
    for table, name, column in fetch(conn, "SELECT table_name, constraint_name, column_name FROM user_cons_columns "
                                           "ORDER BY constraint_name, position"):
        columns.setdefault(name, []).append((table.lower(), column.lower()))
    kinds = {"P": "Primary key", "R": "Foreign key", "U": "Unique", "C": "Check"}
    found = []
    for table, name, kind, status, validated, condition, target in fetch(
            conn, "SELECT table_name, constraint_name, constraint_type, status, validated, search_condition_vc, "
                  "r_constraint_name FROM user_constraints ORDER BY table_name, constraint_type"):
        if kind not in kinds or (kind == "C" and plain(condition).endswith("isnotnull")):
            continue  # required columns are compared with the columns
        found.append({
            "kind": kinds[kind], "table": table.lower(),
            "columns": [plain(condition)] if kind == "C" else [c for _, c in columns.get(name, [])],
            "text": condition if kind == "C" else None,
            "to": [f"{t}.{c}" for t, c in columns.get(target, [])] if kind == "R" else [],
            "state": "Off" if status != "ENABLED" else "On" if validated == "VALIDATED" else "On, old rows not checked"})
    return found


def compare_constraints(mysql, oracle):
    def key(rule):
        return rule["kind"], rule["table"], tuple(rule["columns"]), tuple(rule["to"])

    def side(rule):
        where = f"{rule['table']} ({rule.get('text') or ', '.join(rule['columns'])})" + (f" → {', '.join(rule['to'])}" if rule["to"] else "")
        return {"cells": [rule["kind"], where, rule["state"]]}

    left = {key(rule): rule for rule in oracle}
    result = []
    for a in mysql:
        b = left.pop(key(a), None)
        if b is None:
            status, note = "problem", "Missing in Oracle" if a["kind"] != "Check" else "Missing, or worded differently"
        elif b["state"] == "Off":
            status, note = "problem", "Switched off in Oracle"
        elif b["state"] != "On":
            status, note = "problem", "Old rows were not checked"
        else:
            status, note = "match", "Match"
        result.append({"table": a["table"], "status": status, "note": note, "mysql": side(a), "oracle": b and side(b)})
    return result + [{"table": b["table"], "status": "extra", "note": "Only in Oracle", "mysql": None, "oracle": side(b)} for b in left.values()]


# ---------- indexes ----------

def compare_indexes(mysql, oracle):
    """Unique indexes are left out, because the constraints already cover them."""
    left = {}
    for table, name, column in fetch(mysql, """SELECT table_name, index_name, column_name
            FROM information_schema.statistics WHERE table_schema = DATABASE() AND non_unique = 1
            ORDER BY table_name, index_name, seq_in_index"""):
        left.setdefault((table.lower(), name), []).append(column.lower())
    right, normal = {}, set()
    for table, name, column, unique in fetch(oracle, """SELECT c.table_name, c.index_name, c.column_name, i.uniqueness
            FROM user_ind_columns c JOIN user_indexes i ON i.index_name = c.index_name
            ORDER BY c.table_name, c.index_name, c.column_position"""):
        right.setdefault((table.lower(), name), []).append(column.lower())
        if unique == "NONUNIQUE":
            normal.add((table.lower(), name))

    def side(key, columns):
        return {"cells": [f"{key[0]} ({', '.join(columns)})", key[1].lower()]}

    result, used = [], set()
    for key, columns in left.items():
        # An Oracle index also helps if it starts with the same columns
        match = next((k for k, c in right.items() if k[0] == key[0] and c[:len(columns)] == columns), None)
        used.add(match)
        result.append({"table": key[0], "status": "match" if match else "problem",
                       "note": "Match" if match else "Missing in Oracle", "mysql": side(key, columns),
                       "oracle": match and side(match, right[match]),
                       "fix": None if match else f"CREATE INDEX ix_{key[0]}_{'_'.join(columns)} ON {key[0]} ({', '.join(columns)})"})
    return result + [{"table": k[0], "status": "extra", "note": "Only in Oracle", "mysql": None, "oracle": side(k, right[k])}
                     for k in right if k in normal and k not in used]


# ---------- views and triggers ----------

def view_rows(conn, name):
    try:
        return sorted(tuple(str(v) for v in row) for row in fetch_all(conn, f"SELECT * FROM {name}")), None
    except Exception as exc:
        return None, str(exc).splitlines()[0]


def fetch_all(conn, sql):
    cur = conn.cursor()
    cur.execute(sql)
    return cur.fetchall()


def compare_objects(mysql, oracle):
    result = []
    left = [r[0] for r in fetch(mysql, "SELECT table_name FROM information_schema.views WHERE table_schema = DATABASE()")]
    right = {r[0].lower(): r[0] for r in fetch(oracle, "SELECT view_name FROM user_views")}

    def shown(name, rows, error):
        return {"cells": ["View", name.lower(), "can't be read" if error else f"{len(rows)} rows"]}

    for name in left:
        table, a = VIEW_TABLE.get(name.lower(), name.lower()), view_rows(mysql, name)
        other = right.pop(name.lower(), None)
        b = view_rows(oracle, other.lower()) if other else None
        ok = b is not None and b[0] is not None and a[0] == b[0]
        note = ("Match" if ok else "Missing in Oracle" if b is None else "Can't be read in Oracle" if b[1]
                else "The view returns different rows")
        result.append({"table": table, "status": "match" if ok else "problem", "note": note,
                       "mysql": shown(name, *a), "oracle": b and shown(name, *b)})
    for name in right:
        result.append({"table": VIEW_TABLE.get(name, name), "status": "extra", "note": "Only in Oracle", "mysql": None,
                       "oracle": shown(name, *view_rows(oracle, name))})

    left = fetch(mysql, "SELECT event_object_table, trigger_name FROM information_schema.triggers "
                        "WHERE trigger_schema = DATABASE()")
    right = {name.lower(): (table.lower(), status) for table, name, status in
             fetch(oracle, "SELECT table_name, trigger_name, status FROM user_triggers WHERE table_name IS NOT NULL")}

    def trigger(name, table, state):
        return {"cells": ["Trigger", f"{name.lower()} on {table.lower()}", state]}

    for table, name in left:
        b = right.pop(name.lower(), None)
        ok = b is not None and b[1] == "ENABLED"
        result.append({"table": table.lower(), "status": "match" if ok else "problem",
                       "note": "Match" if ok else "Switched off in Oracle" if b else "Missing in Oracle",
                       "mysql": trigger(name, table, "On"),
                       "oracle": b and trigger(name, b[0], "On" if ok else "Off")})
    return result + [{"table": table, "status": "extra", "note": "Only in Oracle", "mysql": None,
                      "oracle": trigger(name, table, "On" if state == "ENABLED" else "Off")}
                     for name, (table, state) in right.items()]


def compare_schema(mysql, oracle):
    return {"indexes": compare_indexes(mysql, oracle), "objects": compare_objects(mysql, oracle),
            "columns": compare_columns(mysql_columns(mysql), oracle_columns(oracle)),
            "constraints": compare_constraints(mysql_constraints(mysql), oracle_constraints(oracle))}
