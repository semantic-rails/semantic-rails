-- Every value is a literal. Run by DuckDB in UTC; plain SQL that PostgreSQL 16 also takes.

CREATE SCHEMA fx;

-- One row per edge a scalar call can meet. label says which. x DOUBLE a float: blank, negative
-- half, positive half, a half at the third place, zero n INTEGER a whole number: blank, negative,
-- zero, small, large amount DECIMAL an exact decimal: halves to round at 0 and at 2 places txt
-- VARCHAR text: blank, empty, spaces at both ends, mixed case num_text VARCHAR text that holds a
-- whole number, for cast(..., 'integer') ts, ts_end TIMESTAMP near midnight, near a month's end,
-- across a year's end, on a Sunday flag BOOLEAN blank on some rows, for an if() whose condition is
-- blank
CREATE TABLE fx.edges (
  edge_id INTEGER PRIMARY KEY,
  label VARCHAR NOT NULL,
  x DOUBLE,
  n INTEGER,
  amount DECIMAL(10,3),
  txt VARCHAR,
  num_text VARCHAR,
  ts TIMESTAMP,
  ts_end TIMESTAMP,
  flag BOOLEAN
);
INSERT INTO fx.edges VALUES
  (1, 'blank', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL),
  (2, 'negative', -2.5, -7, -2.500, 'Minus', '-7', TIMESTAMP '2026-01-15 12:00:00', TIMESTAMP '2026-01-16 12:00:00', false),
  (3, 'half', 2.5, 3, 2.500, 'half', '3', TIMESTAMP '2026-02-10 08:30:00', TIMESTAMP '2026-02-12 08:30:00', true),
  (4, 'half_at_two_places', 0.125, 1, 1.235, 'hundredths', '1', TIMESTAMP '2026-02-11 09:00:00', TIMESTAMP '2026-02-11 21:00:00', true),
  (5, 'zero', 0, 0, 0.000, 'zero', '0', TIMESTAMP '2026-03-01 00:00:00', TIMESTAMP '2026-03-02 00:00:00', false),
  (6, 'empty_string', 1, 1, 1.000, '', '1', TIMESTAMP '2026-01-20 10:00:00', TIMESTAMP '2026-01-21 10:00:00', NULL),
  (7, 'spaces_both_ends', 4, 4, 4.000, '  padded text  ', '4', TIMESTAMP '2026-01-22 10:00:00', TIMESTAMP '2026-01-29 10:00:00', true),
  (8, 'near_midnight', 10, 10, 10.000, 'midnight', '10', TIMESTAMP '2026-01-31 23:59:59', TIMESTAMP '2026-02-01 00:00:01', false),
  (9, 'month_end', 100, 100, 99.995, 'month end', '100', TIMESTAMP '2026-02-28 23:30:00', TIMESTAMP '2026-03-31 23:30:00', true),
  (10, 'year_end', 0.5, 12, 12.345, 'year end', '12', TIMESTAMP '2025-12-31 23:59:59', TIMESTAMP '2026-01-01 00:00:00', NULL),
  (11, 'mixed_case', 3.75, -1, -0.005, 'MiXeD Case', '-1', TIMESTAMP '2026-03-08 10:00:00', TIMESTAMP '2026-03-15 10:00:00', false),
  (12, 'large', 20.5, 2000000000, 12345.678, 'large', '2000000000', TIMESTAMP '2026-03-31 00:00:00', TIMESTAMP '2027-03-31 00:00:00', true);

-- Text for the text words of a condition. Text 1 holds %, _ is in texts 1 and 6, and text 3 holds a
-- backslash. Texts 4 and 5 differ only in letter case. Text 8 is blank (untested by a filter).
CREATE TABLE fx.texts (
  text_id INTEGER PRIMARY KEY,
  body VARCHAR
);
INSERT INTO fx.texts VALUES
  (1, '50%_off'),
  (2, '50 off'),
  (3, 'a\b'),
  (4, 'Free Shipping'),
  (5, 'FREE SHIPPING'),
  (6, 'snake_case'),
  (7, 'ab'),
  (8, NULL);

-- Warehouse column names an author does not choose: RegionCode and CAID in capital letters, and
-- "month", a word of the grammar, as a DATE column.
CREATE TABLE fx.region_orders (
  order_id INTEGER PRIMARY KEY,
  "RegionCode" VARCHAR NOT NULL,
  "CAID" VARCHAR NOT NULL,
  "month" DATE NOT NULL,
  amount DECIMAL(10,2) NOT NULL
);
INSERT INTO fx.region_orders VALUES
  (1, 'NW', 'CA-001', DATE '2026-01-01', 40.00),
  (2, 'NW', 'CA-002', DATE '2026-01-01', 15.50),
  (3, 'SE', 'CA-001', DATE '2026-01-01', 22.25),
  (4, 'SE', 'CA-003', DATE '2026-02-01', 60.00),
  (5, 'NW', 'CA-002', DATE '2026-02-01', 12.00),
  (6, 'SW', 'CA-003', DATE '2026-03-01', 33.30),
  (7, 'SE', 'CA-001', DATE '2026-03-01', 8.75),
  (8, 'NW', 'CA-004', DATE '2026-03-01', 19.99);
