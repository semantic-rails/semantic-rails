-- syn_copied_key: email sends that carry a copied account_id (the campaign's account) beside the sender.
-- Rows from ../../../review4/keystone/proto_v2/attack_cases_v2.py, its setup SQL (attack case A), read by
-- ../../../review4/keystone/proto_v4/attack_cases_v4.py as SETUP_V2. Only the four tables case A reads.
CREATE SCHEMA syn;

CREATE TABLE syn.accounts (account_id INTEGER, plan VARCHAR);
INSERT INTO syn.accounts VALUES (1, 'pro'), (2, 'free'), (3, 'agency');

CREATE TABLE syn.users (user_id INTEGER, account_id INTEGER);
INSERT INTO syn.users VALUES (10, 1), (11, 2), (12, 3);

CREATE TABLE syn.campaigns (campaign_id INTEGER, account_id INTEGER);
INSERT INTO syn.campaigns VALUES (100, 1), (101, 2);

-- account_id is a copy of the campaign's account, not the sender's: send 3 and send 4 differ
CREATE TABLE syn.email_sends (send_id INTEGER, sender_user_id INTEGER, campaign_id INTEGER, account_id INTEGER);
INSERT INTO syn.email_sends VALUES
  (1, 10, 100, 1),
  (2, 10, 101, 2),
  (3, 11, 100, 1),
  (4, 12, 101, 2),
  (5, 12, 101, 2),
  (6, 11, NULL, NULL);
