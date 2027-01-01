CREATE OR REPLACE FUNCTION customer_total(p_customer_id IN NUMBER) RETURN NUMBER
IS
  v_total NUMBER;
BEGIN
  SELECT NVL(SUM(total_amount), 0) INTO v_total
  FROM orders WHERE customer_id = p_customer_id;
  RETURN v_total;
END;
