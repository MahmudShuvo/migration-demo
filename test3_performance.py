"""Test 3, performance: run the same queries on 100,000 identical rows in both databases.

Uses its own table, perf_orders, so the migrated data is not touched.
Times from one laptop show the method only. They do not predict real server speed.
"""
import random
import re
import sys
import time
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from app import connect

ROWS, RUNS, LIMIT = 100_000, 5, 1.20  # LIMIT 1.20 = Oracle may be up to 20% slower
DATE_TYPE = {"MySQL": "DATETIME(6)", "Oracle": "TIMESTAMP(6)"}
QUERIES = [
    ("Find one order", "SELECT id, customer_id, total_amount FROM perf_orders WHERE id = ?", (54321,)),
    ("Total per customer", "SELECT customer_id, COUNT(*), SUM(total_amount) FROM perf_orders "
                           "GROUP BY customer_id ORDER BY customer_id", ()),
    ("Orders in one month", "SELECT COUNT(*), SUM(total_amount) FROM perf_orders "
                            "WHERE order_date >= ? AND order_date < ?",
     (datetime(2026, 6, 1), datetime(2026, 7, 1))),
]


def binds(db, sql):
    number = iter(range(1, 100))
    return re.sub(r"\?", lambda _: "%s" if db == "MySQL" else f":{next(number)}", sql)


def make_rows():
    rng = random.Random(42)  # the same "random" rows every time
    start = datetime(2026, 1, 1)
    return [(i, rng.randint(1, 1000), Decimal(rng.randint(100, 500000)) / 100,
             start + timedelta(seconds=rng.randrange(365 * 86400))) for i in range(1, ROWS + 1)]


def prepare(db, conn, data):
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS perf_orders")
    cur.execute(f"CREATE TABLE perf_orders (id INT PRIMARY KEY, customer_id INT NOT NULL, "
                f"total_amount DECIMAL(10,2) NOT NULL, order_date {DATE_TYPE[db]} NOT NULL)")
    begin = time.perf_counter()
    sql = binds(db, "INSERT INTO perf_orders (id, customer_id, total_amount, order_date) VALUES (?, ?, ?, ?)")
    for i in range(0, len(data), 5000):
        cur.executemany(sql, data[i:i + 5000])
    conn.commit()
    print(f"{db}: {len(data):,} rows loaded in {time.perf_counter() - begin:.1f} s")
    cur.execute("CREATE INDEX ix_perf_customer ON perf_orders (customer_id)")
    cur.execute("CREATE INDEX ix_perf_date ON perf_orders (order_date)")
    # Fresh statistics, so that both databases can choose a good plan
    if db == "MySQL":
        cur.execute("ANALYZE TABLE perf_orders")
        cur.fetchall()
    else:
        cur.execute("BEGIN DBMS_STATS.GATHER_TABLE_STATS(USER, 'PERF_ORDERS'); END;")


def measure(db, conn, sql, params):
    cur, times, result = conn.cursor(), [], None
    sql = binds(db, sql)
    for _ in range(RUNS + 1):  # the first run only warms up and is not counted
        begin = time.perf_counter()
        cur.execute(sql, params) if params else cur.execute(sql)
        result = cur.fetchall()
        times.append((time.perf_counter() - begin) * 1000)
    return median(times[1:]), [tuple(round(float(v), 2) for v in row) for row in result]


def main():
    conns = {db: connect(db) for db in ("MySQL", "Oracle")}
    wrong = slow = 0
    try:
        data = make_rows()
        for db, conn in conns.items():
            prepare(db, conn, data)
        print(f"\n{'Query':<22} {'MySQL ms':>9} {'Oracle ms':>10}  {'Same data':<10} Speed")
        for name, sql, params in QUERIES:
            (a, rows_a), (b, rows_b) = (measure(db, conns[db], sql, params) for db in ("MySQL", "Oracle"))
            same, fast = rows_a == rows_b, b <= a * LIMIT
            wrong += not same
            slow += not fast
            print(f"{name:<22} {a:>9.2f} {b:>10.2f}  {'yes' if same else 'NO':<10} "
                  f"{'within limit' if fast else 'over limit'}")
    finally:
        for conn in conns.values():
            conn.close()
    print(f"\nRESULT, correct data: {'FAIL' if wrong else 'PASS'}")
    print(f"RESULT, speed (up to {LIMIT - 1:.0%} slower allowed): "
          f"{str(slow) + ' of ' + str(len(QUERIES)) + ' queries over the limit' if slow else 'PASS'}")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
