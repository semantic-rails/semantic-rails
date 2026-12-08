-- syn_orders_dated_plan: four orders, and accounts whose plan comes from a dated table.
CREATE SCHEMA syn;

CREATE TABLE syn.accounts (account_id INTEGER, created_at TIMESTAMP);
INSERT INTO syn.accounts VALUES
  (1, TIMESTAMP '2025-06-01 00:00:00'),
  (2, TIMESTAMP '2025-06-01 00:00:00'),
  (3, TIMESTAMP '2026-02-10 00:00:00');

-- account 1 moves free -> pro on 2026-02-15; account 3 moves free -> pro on 2026-03-20
CREATE TABLE syn.account_plans (account_id INTEGER, plan VARCHAR, valid_from TIMESTAMP, valid_to TIMESTAMP);
INSERT INTO syn.account_plans VALUES
  (1, 'free', TIMESTAMP '2025-06-01 00:00:00', TIMESTAMP '2026-02-15 00:00:00'),
  (1, 'pro',  TIMESTAMP '2026-02-15 00:00:00', NULL),
  (2, 'free', TIMESTAMP '2025-06-01 00:00:00', NULL),
  (3, 'free', TIMESTAMP '2026-02-10 00:00:00', TIMESTAMP '2026-03-20 00:00:00'),
  (3, 'pro',  TIMESTAMP '2026-03-20 00:00:00', NULL);

CREATE TABLE syn.orders (account_id INTEGER, ordered_at TIMESTAMP, amount INTEGER);
INSERT INTO syn.orders VALUES
  (1, TIMESTAMP '2026-01-10 00:00:00', 100),
  (1, TIMESTAMP '2026-03-01 00:00:00', 10),
  (3, TIMESTAMP '2026-03-01 00:00:00', 7),
  (2, TIMESTAMP '2026-01-05 00:00:00', 1);
