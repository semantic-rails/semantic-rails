-- syn_distinct_dated_plan: emails from accounts whose plan comes from a dated table; account 1 sends once
-- under free (February) and once under pro (March).
-- Rows from ../../../review4/keystone/attack_v4/synth_v4.py: its shared accounts and account_plans, and the
-- emails table of case A2.
CREATE SCHEMA syn;

CREATE TABLE syn.accounts (account_id INTEGER, created_at TIMESTAMP);
INSERT INTO syn.accounts VALUES
  (1, TIMESTAMP '2025-06-01 00:00:00'),
  (2, TIMESTAMP '2025-06-01 00:00:00'),
  (3, TIMESTAMP '2026-02-10 00:00:00');

CREATE TABLE syn.account_plans (account_id INTEGER, plan VARCHAR, valid_from TIMESTAMP, valid_to TIMESTAMP);
INSERT INTO syn.account_plans VALUES
  (1, 'free', TIMESTAMP '2025-06-01 00:00:00', TIMESTAMP '2026-02-15 00:00:00'),
  (1, 'pro',  TIMESTAMP '2026-02-15 00:00:00', NULL),
  (2, 'free', TIMESTAMP '2025-06-01 00:00:00', NULL),
  (3, 'free', TIMESTAMP '2026-02-10 00:00:00', TIMESTAMP '2026-03-20 00:00:00'),
  (3, 'pro',  TIMESTAMP '2026-03-20 00:00:00', NULL);

CREATE TABLE syn.emails (account_id INTEGER, sent_at TIMESTAMP);
INSERT INTO syn.emails VALUES
  (1, TIMESTAMP '2026-02-01 00:00:00'),
  (1, TIMESTAMP '2026-03-01 00:00:00'),
  (2, TIMESTAMP '2026-03-01 00:00:00');
