-- Every value is a literal. Run by DuckDB in UTC; plain SQL that PostgreSQL 16 also takes. Every
-- clock is a DATE.

CREATE SCHEMA p3;

-- The store list, the member table of store. Store 3 has no name: a blank in a looked-up column.
CREATE TABLE p3.stores (
  store_id INTEGER PRIMARY KEY,
  store_name VARCHAR
);
INSERT INTO p3.stores VALUES
  (1, 'North Mall'),
  (2, 'South Plaza'),
  (3, NULL),
  (4, 'East Pier');

-- A dated side table of store: its region over time, from included, to not included; an empty
-- start is "since the beginning", an empty end "still valid". Store 1 moved on 2026-03-01. Store 3
-- has no version before 2026-02-01. Store 4 has no row at all. Store 9 has a version and is not in
-- the store list.
CREATE TABLE p3.store_regions (
  store_id INTEGER NOT NULL,
  region VARCHAR NOT NULL,
  valid_from DATE,
  valid_to DATE
);
INSERT INTO p3.store_regions VALUES
  (1, 'north', NULL, DATE '2026-03-01'),
  (1, 'south', DATE '2026-03-01', NULL),
  (2, 'south', NULL, NULL),
  (3, 'east', DATE '2026-02-01', NULL),
  (9, 'west', NULL, NULL);

CREATE TABLE p3.customers (
  customer_id INTEGER PRIMARY KEY,
  customer_name VARCHAR NOT NULL
);
INSERT INTO p3.customers VALUES
  (1, 'Ada'), (2, 'Ben'), (3, 'Cy'), (4, 'Di'), (5, 'Eve');

-- Orders: two clocks of their own, ordered_on and shipped_on. Order 4 is ordered before store 3's
-- first version and shipped after it. Order 6 names store 4 (no version at all), order 7 store 9
-- (not in the store list), order 8 store 8 (in neither table), order 9 no store.
CREATE TABLE p3.orders (
  order_id INTEGER PRIMARY KEY,
  customer_id INTEGER,
  store_id INTEGER,
  ordered_on DATE NOT NULL,
  shipped_on DATE NOT NULL,
  amount DECIMAL(10,2) NOT NULL
);
INSERT INTO p3.orders VALUES
  (1, 1, 1, DATE '2026-01-10', DATE '2026-01-12', 10.00),
  (2, 1, 1, DATE '2026-03-05', DATE '2026-03-09', 20.00),
  (3, 2, 2, DATE '2026-01-20', DATE '2026-01-21', 30.00),
  (4, 2, 3, DATE '2026-01-15', DATE '2026-02-03', 40.00),
  (5, 3, 3, DATE '2026-02-10', DATE '2026-02-12', 50.00),
  (6, 3, 4, DATE '2026-02-14', DATE '2026-02-15', 60.00),
  (7, 4, 9, DATE '2026-02-20', DATE '2026-02-22', 70.00),
  (8, 4, 8, DATE '2026-03-02', DATE '2026-03-03', 80.00),
  (9, 5, NULL, DATE '2026-03-10', DATE '2026-03-11', 90.00),
  (10, 1, 2, DATE '2026-03-01', DATE '2026-03-28', 25.00);

-- The weeks an order may fall in, each named by its first day, a Sunday. Every ordered_on above
-- falls in one of them when a week starts on Sunday, and in none when it starts on Monday.
CREATE TABLE p3.weeks (
  week_start DATE PRIMARY KEY,
  week_label VARCHAR NOT NULL
);
INSERT INTO p3.weeks VALUES
  (DATE '2026-01-04', 'w01'),
  (DATE '2026-01-11', 'w02'),
  (DATE '2026-01-18', 'w03'),
  (DATE '2026-02-08', 'w06'),
  (DATE '2026-02-15', 'w07'),
  (DATE '2026-03-01', 'w09'),
  (DATE '2026-03-08', 'w10');

-- Visits: members of a customer with no clock at all. Customer 5 has none.
CREATE TABLE p3.visits (
  visit_id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL,
  store_id INTEGER NOT NULL
);
INSERT INTO p3.visits VALUES
  (1, 1, 1), (2, 1, 2), (3, 2, 2), (4, 3, 4), (5, 4, 3), (6, 4, 1);

-- Deliveries: the store is named by store_id, or by legacy_store_id when source is 'legacy'.
-- Delivery 1 has no source: "source != 'legacy'" keeps a blank, so its store is store_id 1, never
-- legacy 77. Delivery 4 names store 55, which no table holds. Delivery 5 is a legacy row with no
-- legacy id: a blank key.
CREATE TABLE p3.deliveries (
  delivery_id INTEGER PRIMARY KEY,
  store_id INTEGER,
  legacy_store_id INTEGER,
  source VARCHAR
);
INSERT INTO p3.deliveries VALUES
  (1, 1, 77, NULL),
  (2, 55, 2, 'legacy'),
  (3, 3, NULL, 'web'),
  (4, 55, 1, 'web'),
  (5, 4, NULL, 'legacy');

-- Shelves, keyed by site and aisle, and bins that name their shelf by the same two columns
-- written in the other order. Bin 5 names a shelf that is not there; bin 6 has no aisle.
CREATE TABLE p3.shelves (
  site_id INTEGER NOT NULL,
  aisle_id INTEGER NOT NULL,
  label VARCHAR NOT NULL
);
INSERT INTO p3.shelves VALUES
  (1, 10, 'A'), (1, 20, 'B'), (2, 10, 'C');

CREATE TABLE p3.bins (
  bin_id INTEGER PRIMARY KEY,
  aisle_id INTEGER,
  site_id INTEGER
);
INSERT INTO p3.bins VALUES
  (1, 10, 1), (2, 20, 1), (3, 10, 2), (4, 10, 2), (5, 30, 2), (6, NULL, 1);

-- Picks, each from one bin. Pick 8 names a bin that is not there.
CREATE TABLE p3.picks (
  pick_id INTEGER PRIMARY KEY,
  bin_id INTEGER NOT NULL,
  qty INTEGER NOT NULL
);
INSERT INTO p3.picks VALUES
  (1, 1, 2), (2, 1, 1), (3, 2, 4), (4, 3, 1), (5, 4, 3), (6, 5, 2), (7, 6, 5), (8, 99, 1);

-- A stock snapshot per store whose clock is a whole number (a day counter), not a date. Store 2
-- has no row on day 3.
CREATE TABLE p3.stock_levels (
  store_id INTEGER NOT NULL,
  day_no INTEGER NOT NULL,
  units INTEGER NOT NULL
);
INSERT INTO p3.stock_levels VALUES
  (1, 1, 10), (1, 2, 12), (1, 3, 9), (1, 4, 11),
  (2, 1, 5), (2, 2, 6), (2, 4, 4),
  (3, 1, 20), (3, 2, 20), (3, 3, 18), (3, 4, 17);

-- A month-end balance per customer, with no row at all in February 2026.
CREATE TABLE p3.balances (
  customer_id INTEGER NOT NULL,
  balance_date DATE NOT NULL,
  balance DECIMAL(10,2) NOT NULL
);
INSERT INTO p3.balances VALUES
  (1, DATE '2026-01-31', 100.00), (2, DATE '2026-01-31', 50.00),
  (1, DATE '2026-03-31', 120.00), (2, DATE '2026-03-31', 70.00);

-- Trials and upgrades, each dated by a DATE, for a conversion composed in a call. Trial 3 (January
-- 20) converts on February 10, outside a January window. Trial 4 has an upgrade 40 days later, too
-- late. Trial 5 (February 5) has an upgrade before it only.
CREATE TABLE p3.trials (
  trial_id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL,
  started_on DATE NOT NULL
);
INSERT INTO p3.trials VALUES
  (1, 1, DATE '2026-01-05'),
  (2, 2, DATE '2026-01-10'),
  (3, 3, DATE '2026-01-20'),
  (4, 4, DATE '2026-01-25'),
  (5, 5, DATE '2026-02-05');

CREATE TABLE p3.upgrades (
  upgrade_id INTEGER PRIMARY KEY,
  customer_id INTEGER NOT NULL,
  upgraded_on DATE NOT NULL
);
INSERT INTO p3.upgrades VALUES
  (1, 1, DATE '2026-01-06'),
  (2, 1, DATE '2026-01-08'),
  (3, 3, DATE '2026-02-10'),
  (4, 4, DATE '2026-03-06'),
  (5, 5, DATE '2026-02-01');
