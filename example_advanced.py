"""Two more examples: database objects, and data that changes during the copy.

python example_advanced.py objects-fail     tickets: Oracle lacks a default, an index and a trigger, and a view is wrong
python example_advanced.py objects-fixed    the same table with everything in place
python example_advanced.py live-fail        live_orders: MySQL changes halfway through the copy
python example_advanced.py live-fixed       the same, followed by a catch-up pass

Only tickets, its view and trigger, and live_orders are created or replaced.
"""
import sys
from datetime import datetime
from decimal import Decimal

import oracledb

from app import connect


def fetch(cur, sql, params=()):
    cur.execute(sql, params) if params else cur.execute(sql)
    return cur.fetchall()


# ---------- tickets: default value, index, view and trigger ----------

TICKETS = [(1, "Login error", "new", 1), (2, "Slow page", "waiting", 2), (3, "Old bug", "closed", 3)]


def objects(mysql, oracle, fixed):
    m, o = mysql.cursor(), oracle.cursor()
    for cur in (m, o):
        cur.execute("DROP VIEW IF EXISTS open_tickets")
        cur.execute("DROP TABLE IF EXISTS tickets")  # its index and trigger go with it

    m.execute("""CREATE TABLE tickets (
                   id INT PRIMARY KEY,
                   title VARCHAR(50) NOT NULL,
                   status VARCHAR(20) DEFAULT 'new',
                   priority INT NOT NULL,
                   changes INT DEFAULT 0 NOT NULL)""")
    m.execute("CREATE INDEX ix_tickets_status ON tickets (status)")
    m.execute("CREATE VIEW open_tickets AS SELECT id, title FROM tickets WHERE status <> 'closed'")

    default = "DEFAULT 'new'" if fixed else ""
    o.execute(f"""CREATE TABLE tickets (
                   id NUMBER PRIMARY KEY,
                   title VARCHAR2(50 CHAR) NOT NULL,
                   status VARCHAR2(20 CHAR) {default},
                   priority NUMBER NOT NULL,
                   changes NUMBER DEFAULT 0 NOT NULL)""")
    if fixed:
        o.execute("CREATE INDEX ix_tickets_status ON tickets (status)")
    # The wrong view shows only new tickets and forgets the waiting ones
    o.execute("CREATE VIEW open_tickets AS SELECT id, title FROM tickets WHERE status "
              + ("<> 'closed'" if fixed else "= 'new'"))

    for row in TICKETS:
        m.execute("INSERT INTO tickets (id, title, status, priority) VALUES (%s, %s, %s, %s)", row)
    mysql.commit()
    rows = fetch(m, "SELECT id, title, status, priority, changes FROM tickets ORDER BY id")
    for row in rows:
        o.execute("INSERT INTO tickets (id, title, status, priority, changes) VALUES (:1, :2, :3, :4, :5)", list(row))
    oracle.commit()
    print(f"tickets: {len(rows)} rows copied, none rejected")

    # Triggers come after the copy, so that they can't change the data being copied
    m.execute("CREATE TRIGGER tr_tickets_update BEFORE UPDATE ON tickets FOR EACH ROW "
              "SET NEW.changes = OLD.changes + 1")
    if fixed:
        o.execute("BEGIN EXECUTE IMMEDIATE 'CREATE OR REPLACE TRIGGER tr_tickets_update BEFORE UPDATE ON tickets "
                  "FOR EACH ROW BEGIN :NEW.changes := :OLD.changes + 1; END;'; END;")

    print("\nNow use both databases in the same way:")
    for conn, cur in ((mysql, m), (oracle, o)):
        cur.execute("INSERT INTO tickets (id, title, priority) VALUES (4, 'Printer jam', 2)")
        cur.execute("UPDATE tickets SET priority = 2 WHERE id = 1")
        conn.commit()

    checks = []
    for name, sql in (("Default: status of a new ticket", "SELECT status FROM tickets WHERE id = 4"),
                      ("Trigger: changes counted on ticket 1", "SELECT changes FROM tickets WHERE id = 1"),
                      ("View: IDs in open_tickets", "SELECT id FROM open_tickets ORDER BY id")):
        a, b = ([r[0] for r in fetch(cur, sql)] for cur in (m, o))
        checks.append((name, a, b))
    failed = 0
    for name, a, b in checks:
        failed += a != b
        left, right = (", ".join("empty" if v is None else str(v) for v in x) or "none" for x in (a, b))
        print(f"  {'PASS' if a == b else 'FAIL'}  {name}: MySQL {left} | Oracle {right}")
    if not fixed:
        failed += 1
        print("  FAIL  Index: ix_tickets_status is missing in Oracle. Results are right, but searches get slower")
    return failed


# ---------- live_orders: data that changes during the copy ----------

START = datetime(2027, 1, 1, 10, 0, 0)   # the copy begins
DURING = datetime(2027, 1, 1, 10, 5, 0)  # users are still working
LIVE = [(i, name, Decimal(amount), datetime(2027, 1, 1, 9, i)) for i, (name, amount) in enumerate(
    [("Rahim", 100), ("Karim", 200), ("Sadia", 300), ("Nadia", 400), ("Enosis", 500), ("Fatima", 600)], 1)]
COLUMNS = "id, customer, amount, updated_at"


def copy_rows(o, rows):
    for id_, customer, amount, date in rows:
        exact = o.var(oracledb.DB_TYPE_TIMESTAMP)
        exact.setvalue(0, date)
        o.execute(f"INSERT INTO live_orders ({COLUMNS}) VALUES (:1, :2, :3, :4)", [id_, customer, amount, exact])


def live(mysql, oracle, fixed):
    m, o = mysql.cursor(), oracle.cursor()
    for cur, text, amount, date in ((m, "VARCHAR(30)", "DECIMAL(10,2)", "DATETIME(6)"),
                                    (o, "VARCHAR2(30 CHAR)", "NUMBER(10,2)", "TIMESTAMP(6)")):
        cur.execute("DROP TABLE IF EXISTS live_orders")
        number = "INT" if cur is m else "NUMBER"
        cur.execute(f"""CREATE TABLE live_orders (
                      id {number} PRIMARY KEY,
                      customer {text} NOT NULL,
                      amount {amount} NOT NULL,
                      updated_at {date} NOT NULL)""")
    for row in LIVE:
        m.execute(f"INSERT INTO live_orders ({COLUMNS}) VALUES (%s, %s, %s, %s)", row)
    mysql.commit()

    print("10:00  The copy starts. MySQL has orders 1 to 6")
    copy_rows(o, fetch(m, f"SELECT {COLUMNS} FROM live_orders WHERE id <= 3 ORDER BY id"))
    print("       Orders 1 to 3 are copied")

    print("10:05  Users are still working in MySQL:")
    m.execute("INSERT INTO live_orders (id, customer, amount, updated_at) VALUES (7, 'Nila', 700, %s)", (DURING,))
    m.execute("UPDATE live_orders SET amount = 250, updated_at = %s WHERE id = 2", (DURING,))
    m.execute("DELETE FROM live_orders WHERE id = 3")
    mysql.commit()
    print("       order 7 is added, order 2 changes from 200 to 250, order 3 is deleted")

    copy_rows(o, fetch(m, f"SELECT {COLUMNS} FROM live_orders WHERE id > 3 AND id <= 6 ORDER BY id"))
    oracle.commit()
    print("10:10  Orders 4 to 6 are copied. The copy ends with no errors")

    if fixed:
        print("\n10:15  Writes to MySQL are stopped, and the catch-up pass starts")
        changed = fetch(m, f"SELECT {COLUMNS} FROM live_orders WHERE updated_at >= %s ORDER BY id", (START,))
        for row in changed:
            o.execute("DELETE FROM live_orders WHERE id = :1", [row[0]])
        copy_rows(o, changed)
        # A deleted row has no updated_at, so deletions are found by comparing the IDs
        ids = {r[0] for r in fetch(m, "SELECT id FROM live_orders")}
        gone = [r[0] for r in fetch(o, "SELECT id FROM live_orders ORDER BY id") if r[0] not in ids]
        for id_ in gone:
            o.execute("DELETE FROM live_orders WHERE id = :1", [id_])
        oracle.commit()
        print(f"       Copied again: orders {', '.join(str(r[0]) for r in changed)}")
        print(f"       Deleted in Oracle: order {', '.join(map(str, gone))}")

    left, right = ({r[0]: (r[1], round(float(r[2]), 2)) for r in fetch(c, f"SELECT {COLUMNS} FROM live_orders")}
                   for c in (m, o))
    print("\nCompare:")
    failed = 0
    for id_ in sorted(left.keys() | right.keys()):
        if left.get(id_) != right.get(id_):
            failed += 1
            problem = ("missed, because it was added during the copy" if id_ not in right else
                       "still in Oracle, but deleted in MySQL" if id_ not in left else
                       f"old amount {right[id_][1]:.2f}, should be {left[id_][1]:.2f}")
            print(f"  FAIL  Order {id_}: {problem}")
    if not failed:
        print("  Every order is the same on both sides")
    return failed


def main():
    modes = {"objects-fail": (objects, False), "objects-fixed": (objects, True),
             "live-fail": (live, False), "live-fixed": (live, True)}
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in modes:
        sys.exit(__doc__)
    example, fixed = modes[mode]
    mysql, oracle = connect("MySQL"), connect("Oracle")
    try:
        failed = example(mysql, oracle, fixed)
    except oracledb.Error as exc:
        if "ORA-01031" in str(exc):
            sys.exit("RESULT: FAIL, the user SHOP may not create views or triggers. As the system user, run:\n"
                     "GRANT CREATE VIEW, CREATE TRIGGER TO shop;")
        raise
    finally:
        mysql.close()
        oracle.close()
    print(f"\nRESULT: {'FAIL, ' + str(failed) + ' problem(s). This is the planned failure' if failed else 'PASS, both databases behave the same way'}")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
