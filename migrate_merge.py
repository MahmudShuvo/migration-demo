"""Merge the MySQL data into an Oracle database that already has customers.

Rules:
  1. Customers already in Oracle stay exactly as they are.
  2. Same phone number in both: treat as the same person and keep the Oracle record.
  3. Every other MySQL customer is added with a NEW Oracle ID, so IDs never clash.
  4. Orders follow their customer to the new ID.
The table migration_map remembers old ID -> new ID, so a second run adds no duplicates.
Nothing is saved unless every check passes.
"""
import oracledb

from app import connect


def rows(cur, sql, params=()):
    cur.execute(sql, params) if params else cur.execute(sql)
    return cur.fetchall()


def insert(cur, sql, values):
    """Insert one row and return the ID that Oracle gave it."""
    new_id = cur.var(int)
    cur.execute(f"{sql} RETURNING id INTO :{len(values) + 1}", [*values, new_id])
    return int(new_id.getvalue()[0])


def remember(cur, table, old_id, new_id):
    cur.execute("INSERT INTO migration_map (table_name, old_id, new_id) VALUES (:1, :2, :3)",
                [table, old_id, new_id])


def main():
    source, target = connect("MySQL"), connect("Oracle")
    read, write = source.cursor(), target.cursor()
    rejected, problems = 0, []
    try:
        write.execute("CREATE TABLE IF NOT EXISTS migration_map (table_name VARCHAR(30), "
                      "old_id INT, new_id INT, PRIMARY KEY (table_name, old_id))")
        done = {"customers": {}, "orders": {}}
        for table, old_id, new_id in rows(write, "SELECT table_name, old_id, new_id FROM migration_map"):
            done[table][old_id] = new_id

        customers_before = rows(write, "SELECT id, name, phone FROM customers ORDER BY id")
        orders_before = rows(write, "SELECT id, customer_id, total_amount, order_date FROM orders ORDER BY id")
        print(f"Oracle before: {len(customers_before)} customers, {len(orders_before)} orders")

        # Oracle customers that a MySQL customer may turn out to be, by phone
        migrated = set(done["customers"].values())
        by_phone = {phone: (id_, name) for id_, name, phone in reversed(customers_before)
                    if phone and id_ not in migrated}

        print("\nCustomers")
        new_customers, new_orders = {}, {}
        for old_id, name, phone in rows(read, "SELECT id, name, phone FROM customers ORDER BY id"):
            if old_id in done["customers"]:
                print(f"  {name}: already migrated, skipped")
                continue
            try:
                if phone in by_phone:
                    new_id, oracle_name = by_phone.pop(phone)
                    print(f"  {name}: already in Oracle as '{oracle_name}' (ID {new_id}), Oracle record kept")
                else:
                    new_id = insert(write, "INSERT INTO customers (name, phone) VALUES (:1, :2)", [name, phone])
                    new_customers[new_id] = (name, phone or None)
                    print(f"  {name}: added, MySQL ID {old_id} -> Oracle ID {new_id}")
                remember(write, "customers", old_id, new_id)
                done["customers"][old_id] = new_id
            except Exception as exc:
                rejected += 1
                print(f"  {name}: REJECTED {str(exc).splitlines()[0]}")

        print("\nOrders")
        for old_id, old_customer, amount, date in rows(
                read, "SELECT id, customer_id, total_amount, order_date FROM orders ORDER BY id"):
            if old_id in done["orders"]:
                print(f"  Order {old_id}: already migrated, skipped")
                continue
            try:
                if old_customer not in done["customers"]:
                    raise ValueError(f"its customer {old_customer} was not migrated")
                customer = done["customers"][old_customer]
                exact = write.var(oracledb.DB_TYPE_TIMESTAMP)  # keeps fractions of a second
                exact.setvalue(0, date)
                new_id = insert(write, "INSERT INTO orders (customer_id, total_amount, order_date) "
                                       "VALUES (:1, :2, :3)", [customer, amount, exact])
                new_orders[new_id] = (customer, float(amount), date)
                remember(write, "orders", old_id, new_id)
                print(f"  Order {old_id}: added as order {new_id} for customer {customer}")
            except Exception as exc:
                rejected += 1
                print(f"  Order {old_id}: REJECTED {str(exc).splitlines()[0]}")

        # Checks: read everything back from Oracle and compare value by value
        customers = {r[0]: tuple(r[1:]) for r in rows(write, "SELECT id, name, phone FROM customers")}
        orders = {r[0]: tuple(r[1:]) for r in rows(write, "SELECT id, customer_id, total_amount, order_date FROM orders")}
        if any(customers.get(r[0]) != tuple(r[1:]) for r in customers_before) or \
                any(orders.get(r[0]) != tuple(r[1:]) for r in orders_before):
            problems.append("a record that was already in Oracle changed")
        for id_, expected in new_customers.items():
            actual = (customers[id_][0], customers[id_][1] or None)
            if actual != expected:
                problems.append(f"customer {id_}: expected {expected}, found {actual}")
        for id_, expected in new_orders.items():
            actual = (orders[id_][0], float(orders[id_][1]), orders[id_][2])
            if actual != expected:
                problems.append(f"order {id_}: expected {expected}, found {actual}")
        if len(customers) != len(customers_before) + len(new_customers):
            problems.append("unexpected number of customers")
        if rejected:
            problems.append(f"{rejected} rejected row(s)")

        print(f"\nOracle after: {len(customers)} customers, {len(orders)} orders, "
              f"total {sum(float(o[1]) for o in orders.values()):.2f}")
        if problems:
            target.rollback()
            print("FAIL, nothing was saved:")
            for problem in problems:
                print(f"  - {problem}")
        else:
            target.commit()
            print("PASS: existing Oracle records are unchanged and every new value matches MySQL")
    finally:
        source.close()
        target.close()


if __name__ == "__main__":
    main()
