-- Run on MySQL
CREATE FUNCTION customer_total(p_customer_id INT) RETURNS DECIMAL(10,2)
READS SQL DATA
RETURN (SELECT COALESCE(SUM(total_amount), 0) FROM orders WHERE customer_id = p_customer_id);
