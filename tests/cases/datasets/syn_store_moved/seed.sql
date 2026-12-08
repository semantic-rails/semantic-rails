-- syn_store_moved: customers, their orders, and the region of each order's store from a dated
-- table; store 10 moved east -> north -> south. One column is added: orders5.order_id. The script's
-- orders5 had no row id. No other value changes.
CREATE SCHEMA syn;

CREATE TABLE syn.customers (customer_id INTEGER, created_at TIMESTAMP);
INSERT INTO syn.customers VALUES
  (1, TIMESTAMP '2024-06-01 00:00:00'),
  (2, TIMESTAMP '2024-06-01 00:00:00');

CREATE TABLE syn.orders5 (order_id INTEGER, customer_id INTEGER, store_id INTEGER, ordered_at TIMESTAMP);
INSERT INTO syn.orders5 VALUES
  (1, 1, 10, TIMESTAMP '2025-03-01 00:00:00'),
  (2, 2, 20, TIMESTAMP '2025-03-01 00:00:00');

CREATE TABLE syn.store_regions (store_id INTEGER, region VARCHAR, valid_from TIMESTAMP, valid_to TIMESTAMP);
INSERT INTO syn.store_regions VALUES
  (10, 'east',  TIMESTAMP '2024-01-01 00:00:00', TIMESTAMP '2025-01-01 00:00:00'),
  (10, 'north', TIMESTAMP '2025-01-01 00:00:00', TIMESTAMP '2025-06-01 00:00:00'),
  (10, 'south', TIMESTAMP '2025-06-01 00:00:00', NULL),
  (20, 'north', TIMESTAMP '2024-01-01 00:00:00', NULL);
