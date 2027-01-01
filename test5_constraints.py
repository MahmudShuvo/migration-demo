"""Test 5, constraints: both databases must refuse invalid data.

Tries to break each rule in MySQL and Oracle. Nothing is ever saved: every attempt is rolled back.
"""
import sys

from app import connect

# Rule, what is tried, MySQL error code, Oracle error code
CASES = [
    ("Primary key", "Repeat an existing customer ID", "1062", "ORA-00001",
     "INSERT INTO customers (id, name, phone) VALUES ({customer}, 'Copy', '017')"),
    ("Not null", "Add a customer with no name", "1048", "ORA-01400",
     "INSERT INTO customers (name, phone) VALUES (NULL, '017')"),
    ("Length", "Add a name with 11 letters", "1406", "ORA-12899",
     "INSERT INTO customers (name, phone) VALUES ('ABCDEFGHIJK', '017')"),
    ("Foreign key", "Add an order for nobody", "1452", "ORA-02291",
     "INSERT INTO orders (customer_id, total_amount, order_date) VALUES (-1, 10, TIMESTAMP '2027-01-01 10:00:00')"),
    ("Foreign key", "Delete a customer with orders", "1451", "ORA-02292",
     "DELETE FROM customers WHERE id = {customer}"),
    ("Not null", "Add an order with no amount", "1048", "ORA-01400",
     "INSERT INTO orders (customer_id, total_amount, order_date) VALUES ({customer}, NULL, TIMESTAMP '2027-01-01 10:00:00')"),
]


def attempt(conn, sql, expected):
    try:
        conn.cursor().execute(sql)
        return False, "ACCEPTED"
    except Exception as exc:
        text = str(exc)
        return expected in text[:20], expected if expected in text[:20] else text.splitlines()[0]
    finally:
        conn.rollback()


def main():
    conns = {db: connect(db) for db in ("MySQL", "Oracle")}
    failed = 0
    try:
        customer = {}
        for db, conn in conns.items():
            cur = conn.cursor()
            cur.execute("SELECT MIN(customer_id) FROM orders")
            customer[db] = cur.fetchone()[0]
            if customer[db] is None:
                sys.exit(f"{db} has no orders yet. Load the data first.")
        print(f"{'Rule':<12} {'Attempt':<32} {'MySQL':<9} {'Oracle':<10} Result")
        for rule, what, mysql_code, oracle_code, sql in CASES:
            ok_a, a = attempt(conns["MySQL"], sql.format(customer=customer["MySQL"]), mysql_code)
            ok_b, b = attempt(conns["Oracle"], sql.format(customer=customer["Oracle"]), oracle_code)
            failed += not (ok_a and ok_b)
            print(f"{rule:<12} {what:<32} {a:<9} {b:<10} {'PASS' if ok_a and ok_b else 'FAIL'}")
    finally:
        for conn in conns.values():
            conn.close()
    print(f"\nRESULT: {'FAIL, ' + str(failed) + ' rule(s) not enforced as expected' if failed else 'PASS, both databases refused all invalid data'}")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
