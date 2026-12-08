-- fx_governed: the fixture tables. A point measure (requests.latency_ms), two dated events per
-- visitor for conversion(...) (signups, purchases), and one stored, already aggregated number in
-- three tables with the same rows (stored_pages, stored_weekly, stored_loose). Every value is a
-- literal. Run by DuckDB in UTC; plain SQL that PostgreSQL 16 also takes.

CREATE SCHEMA fx;

-- The member table of account, so a case can group by account.plan.
CREATE TABLE fx.accounts (
  account_id INTEGER PRIMARY KEY,
  account_name VARCHAR NOT NULL,
  plan VARCHAR NOT NULL
);
INSERT INTO fx.accounts VALUES
  (1, 'Alder', 'pro'),
  (2, 'Beech', 'free'),
  (3, 'Cedar', 'pro'),
  (4, 'Dogwood', 'starter');

-- One row per request. January to March 2026. Most days have none.
-- Request 24 has a blank latency; request 25 is a slow outlier, so max and median differ from avg.
CREATE TABLE fx.requests (
  request_id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL,
  endpoint VARCHAR NOT NULL,
  requested_at TIMESTAMP NOT NULL,
  latency_ms INTEGER
);
INSERT INTO fx.requests VALUES
  (1, 4, '/checkout', TIMESTAMP '2026-01-02 05:07:00', 77),
  (2, 3, '/search', TIMESTAMP '2026-01-02 10:14:00', 114),
  (3, 2, '/home', TIMESTAMP '2026-01-05 15:21:00', 151),
  (4, 1, '/checkout', TIMESTAMP '2026-01-07 20:28:00', 188),
  (5, 4, '/search', TIMESTAMP '2026-01-07 01:35:00', 225),
  (6, 3, '/home', TIMESTAMP '2026-01-07 06:42:00', 262),
  (7, 2, '/checkout', TIMESTAMP '2026-01-12 11:49:00', 299),
  (8, 1, '/search', TIMESTAMP '2026-01-20 16:56:00', 76),
  (9, 4, '/home', TIMESTAMP '2026-01-31 21:03:00', 113),
  (10, 3, '/checkout', TIMESTAMP '2026-02-03 02:10:00', 150),
  (11, 2, '/search', TIMESTAMP '2026-02-03 07:17:00', 187),
  (12, 1, '/home', TIMESTAMP '2026-02-10 12:24:00', 224),
  (13, 4, '/checkout', TIMESTAMP '2026-02-11 17:31:00', 261),
  (14, 3, '/search', TIMESTAMP '2026-02-18 22:38:00', 298),
  (15, 2, '/home', TIMESTAMP '2026-02-28 03:45:00', 75),
  (16, 1, '/checkout', TIMESTAMP '2026-03-02 08:52:00', 112),
  (17, 4, '/search', TIMESTAMP '2026-03-02 13:59:00', 149),
  (18, 3, '/home', TIMESTAMP '2026-03-09 18:06:00', 186),
  (19, 2, '/checkout', TIMESTAMP '2026-03-15 23:13:00', 223),
  (20, 1, '/search', TIMESTAMP '2026-03-16 04:20:00', 260),
  (21, 4, '/home', TIMESTAMP '2026-03-23 09:27:00', 297),
  (22, 3, '/checkout', TIMESTAMP '2026-03-31 14:34:00', 74),
  (23, 2, '/search', TIMESTAMP '2026-03-31 19:41:00', 111),
  (24, 1, '/home', TIMESTAMP '2026-02-20 09:00:00', NULL),
  (25, 3, '/checkout', TIMESTAMP '2026-02-20 09:30:00', 1500);

-- Conversion: signups (base) and purchases (converted) per visitor, within 7 days.
-- v01 converts inside the window; v02 buys after the window; v03 never buys;
-- v04 buys before signing up, and not after; v05 buys twice inside the window;
-- v06 signs up twice and one purchase is inside both windows;
-- v07 signs up twice and the purchase is inside the second window only;
-- v08 buys exactly 7 days after signing up (the window's end is not included);
-- v09 buys at the same instant as signing up (at or after: included);
-- v10 signs up in January and buys in February (grouped by the signup's month).
CREATE TABLE fx.signups (
  signup_id INTEGER PRIMARY KEY,
  visitor_id VARCHAR NOT NULL,
  signed_up_at TIMESTAMP NOT NULL
);
INSERT INTO fx.signups VALUES
  (1, 'v01', TIMESTAMP '2026-01-05 10:00:00'),
  (2, 'v02', TIMESTAMP '2026-01-06 11:00:00'),
  (3, 'v03', TIMESTAMP '2026-01-07 12:00:00'),
  (4, 'v04', TIMESTAMP '2026-01-10 09:00:00'),
  (5, 'v05', TIMESTAMP '2026-01-12 15:00:00'),
  (6, 'v06', TIMESTAMP '2026-02-01 08:00:00'),
  (7, 'v06', TIMESTAMP '2026-02-03 08:00:00'),
  (8, 'v07', TIMESTAMP '2026-01-14 10:00:00'),
  (9, 'v07', TIMESTAMP '2026-01-25 10:00:00'),
  (10, 'v08', TIMESTAMP '2026-02-10 09:00:00'),
  (11, 'v09', TIMESTAMP '2026-02-12 12:00:00'),
  (12, 'v10', TIMESTAMP '2026-01-30 18:00:00');

CREATE TABLE fx.purchases (
  purchase_id INTEGER PRIMARY KEY,
  visitor_id VARCHAR NOT NULL,
  purchased_at TIMESTAMP NOT NULL
);
INSERT INTO fx.purchases VALUES
  (1, 'v01', TIMESTAMP '2026-01-08 16:00:00'),
  (2, 'v02', TIMESTAMP '2026-01-20 11:00:00'),
  (3, 'v04', TIMESTAMP '2026-01-03 09:00:00'),
  (4, 'v05', TIMESTAMP '2026-01-13 09:00:00'),
  (5, 'v05', TIMESTAMP '2026-01-15 09:00:00'),
  (6, 'v06', TIMESTAMP '2026-02-05 08:00:00'),
  (7, 'v07', TIMESTAMP '2026-01-27 10:00:00'),
  (8, 'v08', TIMESTAMP '2026-02-17 09:00:00'),
  (9, 'v09', TIMESTAMP '2026-02-12 12:00:00'),
  (10, 'v10', TIMESTAMP '2026-02-02 18:00:00');

-- One stored, already aggregated number (visitors), in three tables with the same rows and columns.
-- Each row is one page, and also one account in one week: page_id is unique, and so is
-- (account_id, week_start). measured_on is the Sunday that ends week_start's week.
CREATE TABLE fx.stored_pages (
  page_id INTEGER NOT NULL,
  account_id INTEGER NOT NULL,
  week_start DATE NOT NULL,
  measured_on DATE NOT NULL,
  section VARCHAR NOT NULL,
  visitors INTEGER NOT NULL
);
INSERT INTO fx.stored_pages VALUES
  (101, 1, DATE '2026-01-05', DATE '2026-01-11', 'docs', 120),
  (102, 2, DATE '2026-01-05', DATE '2026-01-11', 'blog', 45),
  (103, 3, DATE '2026-01-05', DATE '2026-01-11', 'pricing', 300),
  (104, 1, DATE '2026-01-12', DATE '2026-01-18', 'blog', 80),
  (105, 2, DATE '2026-01-12', DATE '2026-01-18', 'pricing', 15),
  (106, 3, DATE '2026-01-12', DATE '2026-01-18', 'docs', 210),
  (107, 1, DATE '2026-01-19', DATE '2026-01-25', 'pricing', 95),
  (108, 2, DATE '2026-01-19', DATE '2026-01-25', 'docs', 60),
  (109, 3, DATE '2026-01-19', DATE '2026-01-25', 'blog', 175),
  (110, 1, DATE '2026-01-26', DATE '2026-02-01', 'docs', 130),
  (111, 2, DATE '2026-01-26', DATE '2026-02-01', 'blog', 30),
  (112, 3, DATE '2026-01-26', DATE '2026-02-01', 'pricing', 260);

CREATE TABLE fx.stored_weekly AS SELECT * FROM fx.stored_pages;
CREATE TABLE fx.stored_loose AS SELECT * FROM fx.stored_pages;
