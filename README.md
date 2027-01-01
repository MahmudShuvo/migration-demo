# MySQL to Oracle migration demo

This demo copies a small shop database from MySQL to Oracle and checks that nothing was lost or changed. A local web page compares both databases and gives the reason for every problem.

It is for learning and testing only. Do not use it on a real database.

## How it works

```
Browser  <->  app.py  <->  MySQL and Oracle (in Docker)
```

1. MySQL holds the original data and is treated as the correct answer.
2. A script reads the data from MySQL and writes it to Oracle.
3. The web page compares every record, column and rule, and shows what is different.

## Start it

You need Docker, Python 3 and the two database containers, `mysql-demo` and `oracle-demo`.

1. Start the databases in Ubuntu (WSL), and keep that window open:

   ```bash
   sudo service docker start
   sudo docker start mysql-demo oracle-demo
   ```

2. Start the web page in PowerShell:

   ```powershell
   cd $HOME\migration-demo
   .\.venv\Scripts\python.exe app.py
   ```

3. Open http://127.0.0.1:5000

To stop the page, press Ctrl+C in PowerShell.

## Set it up from the beginning

Do this only once, on a new computer.

1. Create the databases in Ubuntu. Run one command at a time:

   ```bash
   sudo docker run -d --name mysql-demo -p 3307:3306 -e MYSQL_ROOT_PASSWORD=demo123 -e MYSQL_DATABASE=shop_db mysql:8
   sudo docker run -d --name oracle-demo -p 1521:1521 -e ORACLE_PASSWORD=demo123 -e APP_USER=shop -e APP_USER_PASSWORD=demo123 gvenzl/oracle-free:slim
   ```

2. Install the Python packages in PowerShell, from this folder:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --index-url https://pypi.org/simple flask pymysql cryptography oracledb
   ```

3. In DBeaver, run `1_mysql_tables.sql` and then `2_data_both.sql` on MySQL.
4. In DBeaver, run `6_oracle_existing_customers.sql` on Oracle.
5. Start the web page and click **Run** next to **Merge migration**.

The page will then show two real problems in the main tables. Correct them on Oracle:

```sql
ALTER TABLE customers MODIFY phone VARCHAR2(20 CHAR);
CREATE INDEX ix_orders_customer_id ON orders (customer_id);
```

## The five cards

| Card | What it shows |
| --- | --- |
| Customers and orders | The main migration, into an Oracle database that already had customers |
| Products | Schema mistakes: the Oracle columns do not fit the data |
| Reviews | Constraint mistakes: the rules are missing, switched off or too strict |
| Tickets | A missing default, trigger and index, and a wrong view |
| Live orders | Data that changes in MySQL while it is being copied |

The last four fail on purpose. Each one has a button that corrects the problem and runs the migration again.

## What the labels mean

| Label | Meaning |
| --- | --- |
| Match | The same in both databases |
| Accepted difference | Different, but expected |
| Only in Oracle | Not in MySQL, so confirm that it should be there |
| Problem | Missing, changed or wrong |

## Files

| File | What it does |
| --- | --- |
| `app.py` | The web page and the connection settings |
| `schema_check.py` | Compares columns, constraints, indexes, views and triggers |
| `migrate_merge.py` | Adds MySQL customers and orders to Oracle, and keeps what Oracle already has |
| `migrate.py` | The first, simpler migration, into empty Oracle tables |
| `example_failures.py` | Creates and corrects Products and Reviews |
| `example_advanced.py` | Creates and corrects Tickets and Live orders |
| `test1_procedure.py` | Compares a stored function in both databases |
| `test2_security.py` | Checks that a read-only user cannot change data |
| `test3_performance.py` | Times three queries on 100,000 rows |
| `test4_rollback.py` | Copies new Oracle records back to MySQL |
| `test5_constraints.py` | Tries to save invalid data in both databases |
| `1_` to `8_` `.sql` | Scripts that create the tables, data and functions by hand |

## Be careful

- `4_oracle_round2_tables.sql` and `6_oracle_existing_customers.sql` **delete** the Oracle tables `customers` and `orders` before creating them again.
- `migrate.py --clear` **deletes** all rows in those two Oracle tables.
- Check the connection name in DBeaver before you run any SQL. Never run these scripts on a work database.
- The files contain test passwords, and the page has no login. Do not put it on a shared server, and never use real passwords here.

## If something goes wrong

| Problem | What to do |
| --- | --- |
| The page does not open | Start `app.py` again |
| MySQL or Oracle has a red dot | Start the databases in Ubuntu, wait a minute and refresh |
| Oracle refuses the connection just after starting | Wait until `sudo docker logs oracle-demo` shows `DATABASE IS READY TO USE!` |
| "Go-live is already marked" | Continue with Rollback, step 2 |
| Tickets says SHOP may not create views or triggers | Run the `GRANT` command that the page shows |

## What it does not cover

- Production-size data and real server speed
- A real application connected to Oracle
- Rollback of records that were changed or deleted after go-live
- Every view, trigger and stored procedure of a real database
