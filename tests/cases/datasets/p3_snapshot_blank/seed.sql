-- p3_snapshot_blank: a month-end snapshot of account whose closing-day rows can hold a blank
-- balance. Every account has a row on each month's closing day (January 31, February 28, March 31),
-- so no account is missing on any closing day. account 1 (segment customer): a known balance on
-- every row. account 2 (segment customer): known in mid-January, blank on January 31, known on
-- February 28, blank on March 31. A last-known-value reading gives 50 and 60 there. account 3
-- (segment internal): blank on every row.
CREATE SCHEMA p3sb;

CREATE TABLE p3sb.accounts (account_id INTEGER, segment VARCHAR);
INSERT INTO p3sb.accounts VALUES
  (1, 'customer'),
  (2, 'customer'),
  (3, 'internal');

CREATE TABLE p3sb.balances (account_id INTEGER, balance_date DATE, balance DECIMAL(10,2));
INSERT INTO p3sb.balances VALUES
  (1, DATE '2026-01-15', 90.00),
  (1, DATE '2026-01-31', 100.00),
  (1, DATE '2026-02-28', 110.00),
  (1, DATE '2026-03-31', 120.00),
  (2, DATE '2026-01-15', 50.00),
  (2, DATE '2026-01-31', NULL),
  (2, DATE '2026-02-28', 60.00),
  (2, DATE '2026-03-31', NULL),
  (3, DATE '2026-01-15', NULL),
  (3, DATE '2026-01-31', NULL),
  (3, DATE '2026-02-28', NULL),
  (3, DATE '2026-03-31', NULL);
