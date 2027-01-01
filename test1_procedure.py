"""Test 1, stored procedures: the same logic must give the same answer in both databases.

Creates the function customer_total in MySQL and Oracle, then compares it for every customer.
Run it after migrate_merge.py.
"""
import sys

from app import connect

MYSQL_FUNCTION = """CREATE FUNCTION customer_total(p_customer_id INT) RETURNS DECIMAL(10,2)
READS SQL DATA
RETURN (SELECT COALESCE(SUM(total_amount), 0) FROM orders WHERE customer_id = p_customer_id)"""

ORACLE_FUNCTION = """CREATE OR REPLACE FUNCTION customer_total(p_customer_id IN NUMBER) RETURN NUMBER
IS
  v_total NUMBER;
BEGIN
  SELECT NVL(SUM(total_amount), 0) INTO v_total FROM orders WHERE customer_id = p_customer_id;
  RETURN v_total;
END;"""


def main():
    mysql, oracle = connect("MySQL"), connect("Oracle")
    m, o = mysql.cursor(), oracle.cursor()
    failed = 0
    try:
        m.execute("DROP FUNCTION IF EXISTS customer_total")
        m.execute(MYSQL_FUNCTION)
        o.execute(ORACLE_FUNCTION)

        # MySQL ID -> Oracle ID, saved by migrate_merge.py
        o.execute("SELECT old_id, new_id FROM migration_map WHERE table_name = 'customers'")
        new_ids = dict(o.fetchall())
        m.execute("SELECT id, name FROM customers ORDER BY id")
        cases = [(name, id_, new_ids.get(id_)) for id_, name in m.fetchall()]
        cases.append(("ID that does not exist", 999999, 999999))

        print(f"{'MySQL':>10} {'Oracle':>10}  Result  Customer")
        for name, mysql_id, oracle_id in cases:
            if oracle_id is None:
                failed += 1
                print(f"{'':>10} {'':>10}  FAIL    {name}: not migrated, run migrate_merge.py first")
                continue
            m.execute("SELECT customer_total(%s)", (mysql_id,))
            a = round(float(m.fetchone()[0]), 2)
            o.execute("SELECT customer_total(:1) FROM dual", [oracle_id])
            b = round(float(o.fetchone()[0]), 2)
            failed += a != b
            print(f"{a:>10.2f} {b:>10.2f}  {'PASS' if a == b else 'FAIL'}    {name}")
    finally:
        mysql.close()
        oracle.close()
    print(f"\nRESULT: {'FAIL, ' + str(failed) + ' case(s) differ' if failed else 'PASS, all totals match'}")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
