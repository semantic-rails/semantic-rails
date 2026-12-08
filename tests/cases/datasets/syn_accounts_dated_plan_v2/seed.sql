-- syn_accounts_dated_plan_v2: four accounts, each plan from a dated table (the attack-two data).
-- Rows from ../../../review4/keystone/attack_v2/synth_cases.py, case S1 (also SETUP_SYNTH's s_accounts and
-- s_account_plans in ../../../review4/keystone/proto_v4/attack_cases_v4.py).
CREATE SCHEMA syn;

CREATE TABLE syn.accounts (account_id INTEGER, created_at TIMESTAMP);
INSERT INTO syn.accounts VALUES
  (1, TIMESTAMP '2025-06-01 00:00:00'),
  (2, TIMESTAMP '2025-06-01 00:00:00'),
  (3, TIMESTAMP '2026-02-10 00:00:00'),
  (4, TIMESTAMP '2025-01-01 00:00:00');

-- today: 1 pro, 2 free, 3 pro, 4 free. At signup every account was free.
CREATE TABLE syn.account_plans (account_id INTEGER, plan VARCHAR, valid_from TIMESTAMP, valid_to TIMESTAMP);
INSERT INTO syn.account_plans VALUES
  (1, 'free', TIMESTAMP '2025-06-01 00:00:00', TIMESTAMP '2026-02-15 00:00:00'),
  (1, 'pro',  TIMESTAMP '2026-02-15 00:00:00', NULL),
  (2, 'free', TIMESTAMP '2025-06-01 00:00:00', NULL),
  (3, 'free', TIMESTAMP '2026-02-10 00:00:00', TIMESTAMP '2026-03-31 18:00:00'),
  (3, 'pro',  TIMESTAMP '2026-03-31 18:00:00', NULL),
  (4, 'free', TIMESTAMP '2025-01-01 00:00:00', TIMESTAMP '2025-12-01 00:00:00'),
  (4, 'pro',  TIMESTAMP '2025-12-01 00:00:00', TIMESTAMP '2026-01-20 00:00:00'),
  (4, 'free', TIMESTAMP '2026-01-20 00:00:00', NULL);
