"""Test 2, security: a read-only user must be able to read customers and do nothing else.

Creates the Oracle user report_user, then tries allowed and forbidden actions as that user.
"""
import sys

import oracledb

from app import ORACLE

ADMIN = {**ORACLE, "user": "system"}
REPORT = {**ORACLE, "user": "report_user"}
# No privilege, missing privilege (newer versions), or the table is hidden from this user
REFUSED = ("ORA-01031", "ORA-41900", "ORA-00942")

# Even if a forbidden statement ran by mistake, it would match no rows or be rolled back
CASES = [
    ("Read customers", "SELECT COUNT(*) FROM shop.customers", True),
    ("Add a customer", "INSERT INTO shop.customers (name, phone) VALUES ('Hacker', '000')", False),
    ("Change a customer", "UPDATE shop.customers SET name = 'Hacker' WHERE id = -1", False),
    ("Delete a customer", "DELETE FROM shop.customers WHERE id = -1", False),
    ("Read orders", "SELECT COUNT(*) FROM shop.orders", False),
]


def main():
    with oracledb.connect(**ADMIN) as admin:
        cur = admin.cursor()
        cur.execute("DROP USER IF EXISTS report_user")
        cur.execute(f"CREATE USER report_user IDENTIFIED BY {REPORT['password']}")
        cur.execute("GRANT CREATE SESSION TO report_user")
        cur.execute("GRANT READ ON shop.customers TO report_user")

    failed = 0
    print(f"{'Action':<22} {'Expected':<9} {'Actual':<9} Result")

    def report(action, allowed, error):
        nonlocal failed
        code = error.split(":")[0]
        actual = "allowed" if not error else "refused" if code in (*REFUSED, "ORA-01017") else "error"
        expected = "allowed" if allowed else "refused"
        failed += actual != expected
        print(f"{action:<22} {expected:<9} {actual:<9} {'PASS' if actual == expected else 'FAIL'}  {code}")

    conn = oracledb.connect(**REPORT)
    try:
        for action, sql, allowed in CASES:
            error = ""
            try:
                conn.cursor().execute(sql)
            except oracledb.Error as exc:
                error = str(exc)
            finally:
                conn.rollback()
            report(action, allowed, error)
    finally:
        conn.close()

    error = ""
    try:
        oracledb.connect(**{**REPORT, "password": "wrong_password"}).close()
    except oracledb.Error as exc:
        error = str(exc)
    report("Use a wrong password", False, error)

    print(f"\nRESULT: {'FAIL, ' + str(failed) + ' case(s)' if failed else 'PASS, only the allowed action worked'}")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
