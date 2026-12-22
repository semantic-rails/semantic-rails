-- The shop's warehouse. Every table starts with src_, so a test can tell the name of a table from a
-- definition's.
CREATE TABLE src_customers (customer_id INTEGER, country VARCHAR, segment VARCHAR);
INSERT INTO src_customers VALUES
  (1, 'France', 'retail'),
  (2, 'France', 'trade'),
  (3, 'Japan', 'retail');

CREATE TABLE src_orders (
  customer_id INTEGER, status VARCHAR, ordered_on DATE, shipped_on DATE,
  amount DECIMAL(10, 2), cost DECIMAL(10, 2), parcel_count INTEGER
);
INSERT INTO src_orders VALUES
  (1, 'paid',     '2026-01-05', '2026-01-07', 100.00, 60.00, 1),
  (1, 'paid',     '2026-01-20', '2026-02-02', 50.00,  20.00, 2),
  (2, 'refunded', '2026-01-25', '2026-01-26', 80.00,  50.00, 1),
  (2, 'paid',     '2026-02-03', '2026-02-05', 200.00, 90.00, 3),
  (3, 'paid',     '2026-02-10', '2026-02-12', 30.00,  10.00, 1),
  -- There is no customer 9, so a question by country can't place this order.
  (9, 'paid',     '2026-02-14', '2026-02-15', 40.00,  25.00, 1);

CREATE TABLE src_stock (product_id INTEGER, counted_on DATE, units INTEGER);
INSERT INTO src_stock VALUES
  (1, '2026-01-31', 10), (2, '2026-01-31', 5),
  (1, '2026-02-28', 7),  (2, '2026-02-28', 9);
