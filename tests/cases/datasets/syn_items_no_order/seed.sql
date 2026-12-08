-- syn_items_no_order: order items that borrow their order's clock; the order of one item is not loaded.
-- Rows from ../../../review4/keystone/attack_v4/synth_v4.py, case A7.
CREATE SCHEMA syn;

CREATE TABLE syn.ord7 (order_id INTEGER, ordered_at TIMESTAMP);
INSERT INTO syn.ord7 VALUES
  (1, TIMESTAMP '2026-01-10 00:00:00'),
  (2, TIMESTAMP '2026-02-10 00:00:00');

-- order 3 has no row in ord7: its item has no clock
CREATE TABLE syn.items7 (order_id INTEGER, amount INTEGER);
INSERT INTO syn.items7 VALUES
  (1, 10),
  (2, 20),
  (3, 40);
