-- syn_dated_link: a dated link user -> account with an open end, an open start, two overlapping
-- versions and a version naming an account that has no row; emails sent by users, one before any
-- version.
CREATE SCHEMA syn;

CREATE TABLE syn.accounts (account_id INTEGER, plan VARCHAR);
INSERT INTO syn.accounts VALUES (1, 'pro'), (2, 'free'), (3, 'agency');

CREATE TABLE syn.users (user_id INTEGER);
INSERT INTO syn.users VALUES (10), (11), (12), (13), (14);

CREATE TABLE syn.user_account_history (user_id INTEGER, account_id INTEGER, valid_from TIMESTAMP, valid_to TIMESTAMP);
INSERT INTO syn.user_account_history VALUES
  (10, 1,  TIMESTAMP '2026-01-01 00:00:00', TIMESTAMP '2026-02-01 00:00:00'),
  (10, 2,  TIMESTAMP '2026-02-01 00:00:00', NULL),                              -- open end
  (11, 3,  NULL,                            TIMESTAMP '2026-03-01 00:00:00'),   -- open start
  (11, 1,  TIMESTAMP '2026-03-01 00:00:00', NULL),
  (12, 2,  TIMESTAMP '2026-01-15 00:00:00', TIMESTAMP '2026-04-01 00:00:00'),
  (12, 3,  TIMESTAMP '2026-03-01 00:00:00', NULL),                              -- overlaps the row above in March
  (13, 99, TIMESTAMP '2026-01-01 00:00:00', NULL);                              -- account 99 has no accounts row
-- user 14 has no history row at all

CREATE TABLE syn.emails (send_id INTEGER, sender_user_id INTEGER, sent_at TIMESTAMP);
INSERT INTO syn.emails VALUES
  (1,  10, TIMESTAMP '2025-12-15 09:00:00'),   -- before any version of user 10
  (2,  10, TIMESTAMP '2026-01-10 09:00:00'),
  (3,  10, TIMESTAMP '2026-02-01 00:00:00'),   -- on the boundary: the new version
  (4,  10, TIMESTAMP '2026-05-01 09:00:00'),
  (5,  11, TIMESTAMP '2025-06-01 09:00:00'),   -- covered only by the open start
  (6,  11, TIMESTAMP '2026-02-15 09:00:00'),   -- covered only by the open start
  (7,  11, TIMESTAMP '2026-03-15 09:00:00'),
  (8,  12, TIMESTAMP '2026-02-01 09:00:00'),
  (9,  12, TIMESTAMP '2026-03-15 09:00:00'),   -- two versions cover it
  (10, 12, TIMESTAMP '2026-05-01 09:00:00'),
  (11, 13, TIMESTAMP '2026-02-01 09:00:00'),   -- its version names account 99
  (12, 14, TIMESTAMP '2026-02-01 09:00:00'),   -- user 14 has no history row
  (13, 10, TIMESTAMP '2026-01-31 23:59:59');
