-- Every value is a literal. Run by DuckDB in UTC; plain SQL that PostgreSQL 16 also takes.
-- Timestamps are UTC instants stored without a zone.

CREATE SCHEMA fx;

-- The member table of account. Its plan lives in the dated table account_plans.
CREATE TABLE fx.accounts (
  account_id INTEGER PRIMARY KEY,
  account_name VARCHAR NOT NULL,
  created_at TIMESTAMP NOT NULL
);
INSERT INTO fx.accounts VALUES
  (1, 'Acme', TIMESTAMP '2025-06-01 09:00:00'),
  (2, 'Birch', TIMESTAMP '2025-09-01 09:00:00'),
  (3, 'Cedar', TIMESTAMP '2025-11-01 09:00:00'),
  (4, 'Dune', TIMESTAMP '2026-01-10 10:00:00');

-- Versions of each account's plan: from included, to not included; a blank valid_to is still valid.
-- Account 2 moves from free to pro on 2026-02-15. Account 4 has no version before 2026-01-10.
CREATE TABLE fx.account_plans (
  version_id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL,
  plan VARCHAR NOT NULL,
  valid_from DATE NOT NULL,
  valid_to DATE
);
INSERT INTO fx.account_plans VALUES
  (1, 1, 'pro', DATE '2025-06-01', NULL),
  (2, 2, 'free', DATE '2025-09-01', DATE '2026-02-15'),
  (3, 2, 'pro', DATE '2026-02-15', NULL),
  (4, 3, 'free', DATE '2025-11-01', NULL),
  (5, 4, 'starter', DATE '2026-01-10', NULL);

-- Orders with three clocks. Some are not shipped (blank shipped_at) or not paid (blank paid_at).
-- updated_at is a time column the model does not list as a clock (for borrowed_clock_not_listed).
CREATE TABLE fx.orders (
  order_id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL,
  status VARCHAR NOT NULL,
  ordered_at TIMESTAMP NOT NULL,
  shipped_at TIMESTAMP,
  paid_at TIMESTAMP,
  updated_at TIMESTAMP NOT NULL,
  amount DECIMAL(10,2) NOT NULL
);
INSERT INTO fx.orders VALUES
  (1, 1, 'shipped', TIMESTAMP '2026-01-05 10:00:00', TIMESTAMP '2026-01-07 09:00:00', TIMESTAMP '2026-01-05 10:05:00', TIMESTAMP '2026-01-07 09:00:00', 120.00),
  (2, 2, 'shipped', TIMESTAMP '2026-01-20 14:00:00', TIMESTAMP '2026-02-02 08:00:00', TIMESTAMP '2026-01-20 14:10:00', TIMESTAMP '2026-02-02 08:00:00', 80.50),
  (3, 2, 'shipped', TIMESTAMP '2026-01-30 22:00:00', TIMESTAMP '2026-02-03 10:00:00', TIMESTAMP '2026-02-01 09:00:00', TIMESTAMP '2026-02-03 10:00:00', 45.25),
  (4, 3, 'cancelled', TIMESTAMP '2026-01-31 23:30:00', NULL, NULL, TIMESTAMP '2026-02-01 08:00:00', 15.00),
  (5, 1, 'shipped', TIMESTAMP '2026-02-10 11:00:00', TIMESTAMP '2026-02-12 12:00:00', TIMESTAMP '2026-03-02 10:00:00', TIMESTAMP '2026-03-02 10:00:00', 200.00),
  (6, 2, 'shipped', TIMESTAMP '2026-02-14 09:00:00', TIMESTAMP '2026-02-20 09:00:00', TIMESTAMP '2026-02-14 09:01:00', TIMESTAMP '2026-02-20 09:00:00', 60.00),
  (7, 2, 'shipped', TIMESTAMP '2026-02-16 09:00:00', TIMESTAMP '2026-03-01 08:00:00', TIMESTAMP '2026-02-16 09:30:00', TIMESTAMP '2026-03-01 08:00:00', 75.00),
  (8, 4, 'shipped', TIMESTAMP '2026-02-27 18:00:00', TIMESTAMP '2026-03-04 10:00:00', NULL, TIMESTAMP '2026-03-04 10:00:00', 33.33),
  (9, 3, 'paid', TIMESTAMP '2026-03-03 07:00:00', NULL, TIMESTAMP '2026-03-03 07:05:00', TIMESTAMP '2026-03-03 07:05:00', 10.10),
  (10, 1, 'shipped', TIMESTAMP '2026-03-15 16:00:00', TIMESTAMP '2026-03-17 10:00:00', TIMESTAMP '2026-04-02 10:00:00', TIMESTAMP '2026-04-02 10:00:00', 99.99),
  (11, 4, 'shipped', TIMESTAMP '2026-03-28 12:00:00', TIMESTAMP '2026-04-01 09:00:00', TIMESTAMP '2026-03-28 12:02:00', TIMESTAMP '2026-04-01 09:00:00', 55.00),
  (12, 3, 'paid', TIMESTAMP '2026-03-30 20:00:00', NULL, TIMESTAMP '2026-03-31 23:59:59', TIMESTAMP '2026-03-31 23:59:59', 5.55),
  (13, 1, 'shipped', TIMESTAMP '2026-01-12 08:00:00', TIMESTAMP '2026-01-14 08:00:00', TIMESTAMP '2026-01-12 08:00:00', TIMESTAMP '2026-01-14 08:00:00', 18.20);

-- Support tickets: one clock, and its last row (2026-03-20) is earlier than the last order.
CREATE TABLE fx.tickets (
  ticket_id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL,
  opened_at TIMESTAMP NOT NULL
);
INSERT INTO fx.tickets VALUES
  (1, 1, TIMESTAMP '2026-01-06 09:00:00'),
  (2, 2, TIMESTAMP '2026-01-21 15:00:00'),
  (3, 2, TIMESTAMP '2026-02-17 11:00:00'),
  (4, 3, TIMESTAMP '2026-02-25 16:00:00'),
  (5, 4, TIMESTAMP '2026-03-05 10:00:00'),
  (6, 1, TIMESTAMP '2026-03-20 10:00:00');

-- Order lines: no time column of their own. Item 16 points at order 99, which has no row.
-- ticket_id: the ticket a line was raised in, used only by the load case borrowed_clock_several_ways.
CREATE TABLE fx.order_items (
  item_id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL,
  ticket_id INTEGER,
  product VARCHAR NOT NULL,
  quantity INTEGER NOT NULL
);
INSERT INTO fx.order_items VALUES
  (1, 1, NULL, 'lamp', 1),
  (2, 1, 1, 'bulb', 4),
  (3, 2, 2, 'chair', 2),
  (4, 3, NULL, 'lamp', 1),
  (5, 4, NULL, 'bulb', 2),
  (6, 5, NULL, 'desk', 1),
  (7, 6, 3, 'chair', 1),
  (8, 7, NULL, 'lamp', 2),
  (9, 8, NULL, 'bulb', 6),
  (10, 9, 5, 'bulb', 1),
  (11, 10, NULL, 'desk', 1),
  (12, 11, NULL, 'chair', 4),
  (13, 12, NULL, 'bulb', 1),
  (14, 13, NULL, 'lamp', 1),
  (15, 13, NULL, 'bulb', 2),
  (16, 99, NULL, 'chair', 1);

-- Returns of order lines: no time column of their own (for borrowed_clock_borrowed).
CREATE TABLE fx.item_returns (
  return_id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL,
  reason VARCHAR NOT NULL
);
INSERT INTO fx.item_returns VALUES
  (1, 2, 'broken'),
  (2, 7, 'wrong colour'),
  (3, 12, 'broken');

-- Two events that fall on one day in America/Denver (2026-02-10, UTC-7) and on two days in UTC.
CREATE TABLE fx.events_tz (
  event_id INTEGER PRIMARY KEY,
  occurred_at TIMESTAMP NOT NULL
);
INSERT INTO fx.events_tz VALUES
  (1, TIMESTAMP '2026-02-10 22:00:00'),
  (2, TIMESTAMP '2026-02-11 03:00:00');

-- Members for a cohort month. Members 2 and 4 are created in the first hours of a month in UTC,
-- which is the evening of the month before in America/Denver.
CREATE TABLE fx.members (
  member_id INTEGER PRIMARY KEY,
  created_at TIMESTAMP NOT NULL
);
INSERT INTO fx.members VALUES
  (1, TIMESTAMP '2026-01-15 12:00:00'),
  (2, TIMESTAMP '2026-02-01 05:30:00'),
  (3, TIMESTAMP '2026-02-14 18:00:00'),
  (4, TIMESTAMP '2026-03-01 03:00:00'),
  (5, TIMESTAMP '2026-03-01 08:00:00'),
  (6, TIMESTAMP '2026-03-20 09:00:00');
