-- syn_accounts_dated_plan_v4: three accounts, each plan from a dated table (the attack-four data).
-- Rows from ../../../review4/keystone/attack_v4/synth_v4.py, its shared accounts and account_plans, case A1.
CREATE SCHEMA syn;

CREATE TABLE syn.accounts (account_id INTEGER, created_at TIMESTAMP);
INSERT INTO syn.accounts VALUES
  (1, TIMESTAMP '2025-06-01 00:00:00'),
  (2, TIMESTAMP '2025-06-01 00:00:00'),
  (3, TIMESTAMP '2026-02-10 00:00:00');

-- today: 1 pro, 2 free, 3 pro. At signup every account was free.
CREATE TABLE syn.account_plans (account_id INTEGER, plan VARCHAR, valid_from TIMESTAMP, valid_to TIMESTAMP);
INSERT INTO syn.account_plans VALUES
  (1, 'free', TIMESTAMP '2025-06-01 00:00:00', TIMESTAMP '2026-02-15 00:00:00'),
  (1, 'pro',  TIMESTAMP '2026-02-15 00:00:00', NULL),
  (2, 'free', TIMESTAMP '2025-06-01 00:00:00', NULL),
  (3, 'free', TIMESTAMP '2026-02-10 00:00:00', TIMESTAMP '2026-03-20 00:00:00'),
  (3, 'pro',  TIMESTAMP '2026-03-20 00:00:00', NULL);
