"""Two extra tables that show why a migration fails.

python example_failures.py fail     products gets schema mistakes, reviews gets constraint mistakes
python example_failures.py fixed    the same data again, with the mistakes corrected

Only the tables products, reviews and migration_errors are created or replaced.
Customers and orders are never touched.
"""
import sys
from datetime import datetime
from decimal import Decimal

import oracledb

from app import connect

MYSQL_TABLES = [
    """CREATE TABLE products (
         id INT PRIMARY KEY,
         name VARCHAR(50) NOT NULL,
         price DECIMAL(10,2) NOT NULL,
         description VARCHAR(100),
         updated_at DATETIME(6) NOT NULL)""",
    """CREATE TABLE reviews (
         id INT PRIMARY KEY,
         product_id INT NOT NULL,
         reviewer VARCHAR(30) NOT NULL,
         email VARCHAR(50) NOT NULL,
         rating INT NOT NULL,
         CONSTRAINT uq_review_email UNIQUE (email),
         CONSTRAINT ck_review_rating CHECK (rating BETWEEN 1 AND 5),
         CONSTRAINT fk_review_product FOREIGN KEY (product_id) REFERENCES products(id))""",
]

ORACLE_TABLES = {
    "fail": [
        # Schema mistakes: name too short, price without decimals, no description, DATE drops fractions
        """CREATE TABLE products (
             id NUMBER PRIMARY KEY,
             name VARCHAR2(10 CHAR) NOT NULL,
             price NUMBER(10,0) NOT NULL,
             updated_at DATE NOT NULL)""",
        # Constraint mistakes: no unique rule, check too strict, foreign key switched off
        """CREATE TABLE reviews (
             id NUMBER PRIMARY KEY,
             product_id NUMBER NOT NULL,
             reviewer VARCHAR2(30 CHAR) NOT NULL,
             email VARCHAR2(50 CHAR) NOT NULL,
             rating NUMBER NOT NULL,
             CONSTRAINT ck_review_rating CHECK (rating BETWEEN 1 AND 4),
             CONSTRAINT fk_review_product FOREIGN KEY (product_id) REFERENCES products(id) DISABLE)""",
    ],
    "fixed": [
        """CREATE TABLE products (
             id NUMBER PRIMARY KEY,
             name VARCHAR2(50 CHAR) NOT NULL,
             price NUMBER(10,2) NOT NULL,
             description VARCHAR2(100 CHAR),
             updated_at TIMESTAMP(6) NOT NULL)""",
        """CREATE TABLE reviews (
             id NUMBER PRIMARY KEY,
             product_id NUMBER NOT NULL,
             reviewer VARCHAR2(30 CHAR) NOT NULL,
             email VARCHAR2(50 CHAR) NOT NULL,
             rating NUMBER NOT NULL,
             CONSTRAINT uq_review_email UNIQUE (email),
             CONSTRAINT ck_review_rating CHECK (rating BETWEEN 1 AND 5),
             CONSTRAINT fk_review_product FOREIGN KEY (product_id) REFERENCES products(id))""",
    ],
}

DATA = {
    "products": (("id", "name", "price", "description", "updated_at"), [
        (1, "Pen", Decimal("10.00"), None, datetime(2027, 1, 1, 9, 0, 0)),
        (2, "Wireless Mouse", Decimal("1250.00"), "2.4 GHz, black", datetime(2027, 1, 1, 9, 30, 0)),
        (3, "Notebook", Decimal("120.50"), "A5, 200 pages", datetime(2027, 1, 1, 10, 15, 30, 123456)),
    ]),
    "reviews": (("id", "product_id", "reviewer", "email", "rating"), [
        (1, 1, "Rahim", "rahim@example.com", 4),
        (2, 1, "Sadia", "sadia@example.com", 5),
        (3, 2, "Karim", "karim@example.com", 3),
    ]),
}

# Invalid reviews that both databases should refuse
BAD_REVIEWS = [
    ("Repeat an email", (901, 1, "Copy", "rahim@example.com", 4)),
    ("Give a rating of 0", (902, 1, "Test", "zero@example.com", 0)),
    ("Review product 999", (903, 999, "Test", "nobody@example.com", 4)),
]

REASONS = {
    "ORA-12899": "Value is too long for the Oracle column",
    "ORA-02290": "Oracle's check rule refused the value",
    "ORA-02291": "The record it belongs to is missing in Oracle",
    "ORA-01400": "Oracle requires a value",
    "ORA-00001": "The value is already used in Oracle",
}


def insert(cur, db, table, columns, row):
    marks = ", ".join("%s" if db == "MySQL" else f":{i}" for i in range(1, len(columns) + 1))
    values = list(row)
    if db == "Oracle":
        for i, value in enumerate(values):
            if isinstance(value, datetime):  # keep fractions of a second
                values[i] = cur.var(oracledb.DB_TYPE_TIMESTAMP)
                values[i].setvalue(0, value)
    cur.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})", values)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ORACLE_TABLES:
        sys.exit(__doc__)
    mysql, oracle = connect("MySQL"), connect("Oracle")
    m, o = mysql.cursor(), oracle.cursor()
    rejected = accepted = 0
    try:
        for cur, tables in ((m, MYSQL_TABLES), (o, ORACLE_TABLES[mode])):
            for name in ("reviews", "products"):  # child first
                cur.execute(f"DROP TABLE IF EXISTS {name}")
            for sql in tables:
                cur.execute(sql)
        # MySQL creates this index by itself for a foreign key, Oracle doesn't
        o.execute("CREATE INDEX ix_reviews_product_id ON reviews (product_id)")
        o.execute("DROP TABLE IF EXISTS migration_errors")
        o.execute("CREATE TABLE migration_errors (table_name VARCHAR(30), row_id INT, "
                  "reason VARCHAR(200), detail VARCHAR(500))")

        for table, (columns, data) in DATA.items():
            for row in data:
                insert(m, "MySQL", table, columns, row)
            mysql.commit()
            m.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY id")
            rows = m.fetchall()
            o.execute(f"SELECT * FROM {table} WHERE 1 = 0")
            existing = {d[0].lower() for d in o.description}
            keep = [i for i, c in enumerate(columns) if c in existing]
            print(f"{table}: {len(rows)} rows read from MySQL")
            for column in columns:
                if column not in existing:
                    print(f"  LOST column {column}: it does not exist in Oracle")
            loaded = 0
            for row in rows:
                try:
                    insert(o, "Oracle", table, [columns[i] for i in keep], [row[i] for i in keep])
                    loaded += 1
                except Exception as exc:
                    rejected += 1
                    detail = str(exc).splitlines()[0][:400]
                    reason = next((text for code, text in REASONS.items() if code in detail), "Oracle refused the row")
                    o.execute("INSERT INTO migration_errors (table_name, row_id, reason, detail) "
                              "VALUES (:1, :2, :3, :4)", [table, row[0], reason, detail])
                    print(f"  REJECTED id {row[0]}: {reason}\n    {detail}")
            print(f"  {loaded} loaded, {len(rows) - loaded} rejected\n")
            oracle.commit()

        print("Trying to add invalid reviews (nothing is saved)")
        columns = DATA["reviews"][0]
        for what, row in BAD_REVIEWS:
            answers = []
            for db, conn in (("MySQL", mysql), ("Oracle", oracle)):
                try:
                    insert(conn.cursor(), db, "reviews", columns, row)
                    answers.append("ACCEPTED")
                    accepted += 1
                except Exception:
                    answers.append("refused")
                finally:
                    conn.rollback()
            print(f"  {what:<20} MySQL: {answers[0]:<9} Oracle: {answers[1]}")
    finally:
        mysql.close()
        oracle.close()
    if rejected or accepted:
        print(f"\nRESULT: FAIL, {rejected} row(s) rejected and {accepted} invalid row(s) accepted")
        if mode == "fail":
            print("This is the planned failure. Use 'Fix and migrate again' to correct the tables.")
    else:
        print("\nRESULT: PASS, every row loaded and both databases refused the invalid reviews")
    sys.exit(bool(rejected or accepted))


if __name__ == "__main__":
    main()
