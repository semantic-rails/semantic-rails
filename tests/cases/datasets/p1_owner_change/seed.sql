-- No loaded dataset has snapshot rows whose foreign key to another entity changes. Every value is a
-- literal.
CREATE SCHEMA p1oc;

-- The owners, the member table of owner.
CREATE TABLE p1oc.owners (owner_id INTEGER PRIMARY KEY, region VARCHAR NOT NULL);
INSERT INTO p1oc.owners VALUES
  (1, 'east'),
  (2, 'west');

-- One row per account per day, Monday 2026-09-14 to Sunday 2026-09-20. Account 1 is owned by owner 1 (east)
-- all week, fee 10. Account 2 is owned by owner 1 (east) on 09-14 to 09-16 and by owner 2 (west) from 09-17,
-- fee 20 every day.
CREATE TABLE p1oc.fees (account_id INTEGER NOT NULL, fee_date DATE NOT NULL, owner_id INTEGER NOT NULL, fee INTEGER NOT NULL);
INSERT INTO p1oc.fees VALUES
  (1, DATE '2026-09-14', 1, 10),
  (1, DATE '2026-09-15', 1, 10),
  (1, DATE '2026-09-16', 1, 10),
  (1, DATE '2026-09-17', 1, 10),
  (1, DATE '2026-09-18', 1, 10),
  (1, DATE '2026-09-19', 1, 10),
  (1, DATE '2026-09-20', 1, 10),
  (2, DATE '2026-09-14', 1, 20),
  (2, DATE '2026-09-15', 1, 20),
  (2, DATE '2026-09-16', 1, 20),
  (2, DATE '2026-09-17', 2, 20),
  (2, DATE '2026-09-18', 2, 20),
  (2, DATE '2026-09-19', 2, 20),
  (2, DATE '2026-09-20', 2, 20);
