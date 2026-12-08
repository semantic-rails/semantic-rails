-- syn_weekly_snapshot: two balance snapshots of account. bal2: one row at each month end; account 2
-- churned after January (its last row, 900, is on 2026-01-31). bal: a weekly snapshot taken on
-- Mondays, accounts 1 and 2, balance = account_id * 100. Rows from
-- ../../../review4/keystone/attack_v4/synth_v4.py, case A5: the script's range(date '2026-01-05',
-- date '2026-04-01', interval 7 day), written out as literal rows.
CREATE SCHEMA syn;

CREATE TABLE syn.bal2 (account_id INTEGER, balance_date DATE, balance_usd INTEGER);
INSERT INTO syn.bal2 VALUES
  (1, DATE '2026-01-31', 100),
  (1, DATE '2026-02-28', 100),
  (1, DATE '2026-03-31', 100),
  (2, DATE '2026-01-31', 900);

CREATE TABLE syn.bal (account_id INTEGER, balance_date DATE, balance_usd INTEGER);
INSERT INTO syn.bal VALUES
  (1, DATE '2026-01-05', 100),
  (1, DATE '2026-01-12', 100),
  (1, DATE '2026-01-19', 100),
  (1, DATE '2026-01-26', 100),
  (1, DATE '2026-02-02', 100),
  (1, DATE '2026-02-09', 100),
  (1, DATE '2026-02-16', 100),
  (1, DATE '2026-02-23', 100),
  (1, DATE '2026-03-02', 100),
  (1, DATE '2026-03-09', 100),
  (1, DATE '2026-03-16', 100),
  (1, DATE '2026-03-23', 100),
  (1, DATE '2026-03-30', 100),
  (2, DATE '2026-01-05', 200),
  (2, DATE '2026-01-12', 200),
  (2, DATE '2026-01-19', 200),
  (2, DATE '2026-01-26', 200),
  (2, DATE '2026-02-02', 200),
  (2, DATE '2026-02-09', 200),
  (2, DATE '2026-02-16', 200),
  (2, DATE '2026-02-23', 200),
  (2, DATE '2026-03-02', 200),
  (2, DATE '2026-03-09', 200),
  (2, DATE '2026-03-16', 200),
  (2, DATE '2026-03-23', 200),
  (2, DATE '2026-03-30', 200);
