-- syn_composite_key: a shelf keyed by two columns, and picks whose table holds the same two columns in the
-- other order.
-- Rows from ../../../review4/keystone/attack_v4/synth_v4.py, case A6.
CREATE SCHEMA syn;

CREATE TABLE syn.shelf (store_id INTEGER, aisle_id INTEGER, label VARCHAR);
INSERT INTO syn.shelf VALUES
  (1, 2, 'S1-A2 snacks'),
  (2, 1, 'S2-A1 drinks'),
  (1, 1, 'S1-A1 bread');

-- every swapped pair also exists, so a swapped join finds a row for every pick and only the numbers move
CREATE TABLE syn.picks (aisle_id INTEGER, store_id INTEGER, qty INTEGER);
INSERT INTO syn.picks VALUES
  (2, 1, 5),
  (1, 2, 7),
  (1, 1, 1);
