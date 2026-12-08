-- syn_bridge: a bridge with a repeated row and two tags of one group on one account.
CREATE SCHEMA syn;

CREATE TABLE syn.acc (account_id INTEGER);
INSERT INTO syn.acc VALUES (1), (2);

-- the bridge: account 1 holds tag 7 twice (the repeated row) and tag 8; tags 7 and 8 are both in group G1
CREATE TABLE syn.account_tags (account_id INTEGER, tag_id INTEGER);
INSERT INTO syn.account_tags VALUES (1, 7), (1, 7), (1, 8), (2, 9);

CREATE TABLE syn.tags (tag_id INTEGER, name VARCHAR, grp VARCHAR);
INSERT INTO syn.tags VALUES (7, 'a', 'G1'), (8, 'b', 'G1'), (9, 'c', 'G2');
