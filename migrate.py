"""Migrate the demo data: read every row from MySQL and write it to Oracle.

python migrate.py           copy the data (Oracle tables must be empty)
python migrate.py --clear   empty the two Oracle demo tables first, then copy
"""
import sys

import oracledb

from app import connect

# Parent table first, so orders can find their customers
TABLES = {
    "customers": ("id", "name", "phone"),
    "orders": ("id", "customer_id", "total_amount", "order_date"),
}


def main():
    source, target = connect("MySQL"), connect("Oracle")
    read, write = source.cursor(), target.cursor()
    try:
        if "--clear" in sys.argv[1:]:
            for table in reversed(TABLES):
                write.execute(f"DELETE FROM {table}")
        for table in TABLES:
            write.execute(f"SELECT COUNT(*) FROM {table}")
            if write.fetchone()[0]:
                target.rollback()
                sys.exit(f"Oracle table '{table}' already has rows. Run again with --clear to replace them.")

        rejected_total = 0
        for table, columns in TABLES.items():
            # 1. Extract from MySQL
            read.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY id")
            rows = read.fetchall()
            # 2. Load into Oracle, one row at a time so that each rejection is reported
            binds = ", ".join(f":{n}" for n in range(1, len(columns) + 1))
            insert = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({binds})"
            print(f"\n{table}: {len(rows)} rows read from MySQL")
            loaded = 0
            for row in rows:
                if table == "orders":
                    # Without this, the driver drops fractions of a second
                    write.setinputsizes(None, None, None, oracledb.DB_TYPE_TIMESTAMP)
                try:
                    write.execute(insert, row)
                    loaded += 1
                except Exception as exc:
                    print(f"  REJECTED id {row[0]}: {str(exc).splitlines()[0]}")
            rejected_total += len(rows) - loaded
            print(f"  {loaded} loaded into Oracle, {len(rows) - loaded} rejected")
        target.commit()
        print(f"\nFinished. Rejected rows: {rejected_total}")
    finally:
        source.close()
        target.close()


if __name__ == "__main__":
    main()
