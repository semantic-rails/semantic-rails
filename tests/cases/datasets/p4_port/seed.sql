-- Every value is a literal. Run by DuckDB in UTC; plain SQL PostgreSQL 16 takes.

CREATE SCHEMA p4;

-- Entry 56: two tables each named like the alias the engine gives the other's model (a table's
-- alias is its model's name and a number, <model>_<n>). The orders are kept in a table named
-- stores_1, the stores in a table named orders_1.
CREATE TABLE p4.stores_1 (
  order_id INTEGER PRIMARY KEY,
  store_id INTEGER,
  amount DECIMAL(10,2) NOT NULL,
  ordered_at TIMESTAMP NOT NULL
);
INSERT INTO p4.stores_1 VALUES
  (1, 1, 10.00, TIMESTAMP '2026-01-05 10:00:00'),
  (2, 1, 15.00, TIMESTAMP '2026-01-20 12:00:00'),
  (3, 2, 7.00, TIMESTAMP '2026-02-03 09:00:00'),
  (4, 3, 20.00, TIMESTAMP '2026-02-14 18:00:00'),
  (5, 3, 4.50, TIMESTAMP '2026-03-01 08:00:00'),
  (6, NULL, 3.00, TIMESTAMP '2026-03-09 11:00:00');

CREATE TABLE p4.orders_1 (
  store_id INTEGER PRIMARY KEY,
  region VARCHAR NOT NULL
);
INSERT INTO p4.orders_1 VALUES
  (1, 'East'),
  (2, 'West'),
  (3, 'West');

-- Entry 72: names whose first letter is an accented capital, in three letter cases, and one plain E.
CREATE TABLE p4.people (
  person_id INTEGER PRIMARY KEY,
  name VARCHAR
);
INSERT INTO p4.people VALUES
  (1, 'Émile'),
  (2, 'émile'),
  (3, 'ÉMILE'),
  (4, 'Emile'),
  (5, 'Zoé'),
  (6, NULL);

-- Entry 82: two moments before 1970 and after it, for a year count on ClickHouse.
CREATE TABLE p4.spans (
  span_id INTEGER PRIMARY KEY,
  starts_at TIMESTAMP,
  ends_at TIMESTAMP
);
INSERT INTO p4.spans VALUES
  (1, TIMESTAMP '1950-01-01 00:00:00', TIMESTAMP '2024-01-01 00:00:00'),
  (2, TIMESTAMP '2024-01-01 00:00:00', TIMESTAMP '1950-01-01 00:00:00'),
  (3, TIMESTAMP '1969-12-31 23:00:00', TIMESTAMP '1970-01-01 01:00:00');

-- Entry 90: payments keyed by their order alone (no key of their own), order 1 holding two equal
-- payments of 5.00; the items say which orders hold a beverage (order 3 two of them).
CREATE TABLE p4.pay_orders (
  order_id INTEGER PRIMARY KEY
);
INSERT INTO p4.pay_orders VALUES (1), (2), (3);

CREATE TABLE p4.pay_items (
  item_id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL,
  product_type VARCHAR NOT NULL
);
INSERT INTO p4.pay_items VALUES
  (1, 1, 'beverage'),
  (2, 1, 'food'),
  (3, 2, 'food'),
  (4, 3, 'beverage'),
  (5, 3, 'beverage');

CREATE TABLE p4.payments (
  order_id INTEGER NOT NULL,
  amount DECIMAL(10,2) NOT NULL
);
INSERT INTO p4.payments VALUES
  (1, 5.00),
  (1, 5.00),
  (2, 3.00),
  (3, 4.00);
