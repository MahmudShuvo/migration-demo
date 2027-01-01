-- Run on MySQL, then on Oracle in round 1 and again in round 2
INSERT INTO customers (id, name, phone) VALUES (1, 'Rahim', '01711000001');
INSERT INTO customers (id, name, phone) VALUES (2, 'Karim', '');
INSERT INTO customers (id, name, phone) VALUES (3, 'মাহমুদুল', '01711000003');
INSERT INTO customers (id, name, phone) VALUES (4, 'Sadia', '01711000004');
INSERT INTO orders (id, customer_id, total_amount, order_date) VALUES (1, 1, 500.00, TIMESTAMP '2027-01-01 10:15:30.123456');
INSERT INTO orders (id, customer_id, total_amount, order_date) VALUES (2, 2, 750.50, TIMESTAMP '2027-01-01 11:00:00');
INSERT INTO orders (id, customer_id, total_amount, order_date) VALUES (3, 3, 1200.25, TIMESTAMP '2027-01-01 12:00:00');
INSERT INTO orders (id, customer_id, total_amount, order_date) VALUES (4, 4, 99.99, TIMESTAMP '2027-01-01 13:00:00');
