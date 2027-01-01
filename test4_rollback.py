"""Test 4, rollback: return to MySQL without losing records created after go-live.

python test4_rollback.py golive     mark the moment Oracle goes live
   (now add customers or orders in Oracle only)
python test4_rollback.py rollback   copy those new records back to MySQL and check them

Covers records ADDED in Oracle after go-live, not ones changed or deleted there.
Run it after migrate_merge.py.
"""
import sys
import time

from app import connect


def rows(cur, sql, params=()):
    cur.execute(sql, params) if params else cur.execute(sql)
    return cur.fetchall()


def golive(oracle, force):
    cur = oracle.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS golive_marker (customer_id INT, order_id INT)")
    if rows(cur, "SELECT customer_id FROM golive_marker") and not force:
        sys.exit("Go-live is already marked. Marking it again would hide records added since then.\n"
                 "To start the test over, run: test4_rollback.py golive --force")
    cur.execute("DELETE FROM golive_marker")
    cur.execute("INSERT INTO golive_marker (customer_id, order_id) "
                "SELECT (SELECT COALESCE(MAX(id), 0) FROM customers), (SELECT COALESCE(MAX(id), 0) FROM orders) FROM dual")
    oracle.commit()
    customer, order = rows(cur, "SELECT customer_id, order_id FROM golive_marker")[0]
    print(f"Go-live marked. Last customer ID {customer}, last order ID {order}.")
    print("Now add a customer or an order in Oracle only, then run: test4_rollback.py rollback")


def rollback(mysql, oracle):
    begin = time.perf_counter()
    m, o = mysql.cursor(), oracle.cursor()
    marker = rows(o, "SELECT customer_id, order_id FROM golive_marker")
    if not marker:
        sys.exit("Go-live is not marked yet. Run: test4_rollback.py golive")
    last_customer, last_order = marker[0]

    back = {"customers": {}, "orders": {}}  # Oracle ID -> MySQL ID
    for table, old_id, new_id in rows(o, "SELECT table_name, old_id, new_id FROM migration_map"):
        back[table][new_id] = old_id

    customers_sql = "SELECT id, name, phone FROM customers ORDER BY id"
    orders_sql = "SELECT id, customer_id, total_amount, order_date FROM orders ORDER BY id"
    customers_before, orders_before = rows(m, customers_sql), rows(m, orders_sql)
    print(f"MySQL before: {len(customers_before)} customers, {len(orders_before)} orders")

    all_orders = [r for r in rows(o, orders_sql) if r[0] not in back["orders"]]
    # New customers, plus any older Oracle-only customer that a new order needs.
    # Such a customer is copied with their full order history, so that totals still match.
    needed = {r[1] for r in all_orders if r[0] > last_order and r[1] not in back["customers"]}
    new_orders = [r for r in all_orders if r[0] > last_order or r[1] in needed]
    new_customers = [r for r in rows(o, customers_sql)
                     if (r[0] > last_customer or r[0] in needed) and r[0] not in back["customers"]]

    expected_customers, expected_orders = {}, {}
    for oracle_id, name, phone in new_customers:
        m.execute("INSERT INTO customers (name, phone) VALUES (%s, %s)", (name, phone or ""))
        mysql_id = back["customers"][oracle_id] = m.lastrowid
        expected_customers[mysql_id] = (name, phone or "")
        o.execute("INSERT INTO migration_map (table_name, old_id, new_id) VALUES (:1, :2, :3)",
                  ["customers", mysql_id, oracle_id])
        print(f"  Customer {name}: Oracle ID {oracle_id} -> MySQL ID {mysql_id}")
    for oracle_id, customer, amount, date in new_orders:
        amount = round(float(amount), 2)
        m.execute("INSERT INTO orders (customer_id, total_amount, order_date) VALUES (%s, %s, %s)",
                  (back["customers"][customer], amount, date))
        mysql_id = m.lastrowid
        expected_orders[mysql_id] = (back["customers"][customer], amount, date)
        o.execute("INSERT INTO migration_map (table_name, old_id, new_id) VALUES (:1, :2, :3)",
                  ["orders", mysql_id, oracle_id])
        print(f"  Order {amount:.2f}: Oracle ID {oracle_id} -> MySQL ID {mysql_id}")
    if not new_customers and not new_orders:
        print("  Nothing new to copy back")

    # Checks: read MySQL again and compare value by value
    customers = {r[0]: tuple(r[1:]) for r in rows(m, customers_sql)}
    orders = {r[0]: (r[1], round(float(r[2]), 2), r[3]) for r in rows(m, orders_sql)}
    checks = [
        ("Old MySQL records are unchanged",
         all(customers.get(r[0]) == tuple(r[1:]) for r in customers_before)
         and all(orders.get(r[0]) == (r[1], round(float(r[2]), 2), r[3]) for r in orders_before)),
        ("New records have the same values", all(customers.get(k) == v for k, v in expected_customers.items())
         and all(orders.get(k) == v for k, v in expected_orders.items())),
        ("No records are lost or duplicated", len(customers) == len(customers_before) + len(new_customers)
         and len(orders) == len(orders_before) + len(new_orders)),
    ]
    print(f"MySQL after:  {len(customers)} customers, {len(orders)} orders\n")
    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    passed = all(ok for _, ok in checks)
    if passed:
        mysql.commit()
        oracle.commit()
    else:
        mysql.rollback()
        oracle.rollback()
    print(f"\nRESULT: {'PASS' if passed else 'FAIL, nothing was saved'} "
          f"(took {time.perf_counter() - begin:.2f} s)")
    sys.exit(not passed)


def main():
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in ("golive", "rollback"):
        sys.exit(__doc__)
    mysql, oracle = connect("MySQL"), connect("Oracle")
    try:
        golive(oracle, "--force" in sys.argv) if command == "golive" else rollback(mysql, oracle)
    finally:
        mysql.close()
        oracle.close()


if __name__ == "__main__":
    main()
