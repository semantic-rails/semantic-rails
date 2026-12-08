-- fx_text_control: one table whose text values hold control characters (render_text prints a
-- control character in a value as a visible escape; the typed result holds the value itself). Every
-- value is a literal. chr() is DuckDB's and PostgreSQL's alike.

CREATE SCHEMA ctl;

-- label 2 holds a line break, label 3 a tab, label 4 an escape code (0x1b).
CREATE TABLE ctl.labels (
  label_id INTEGER PRIMARY KEY,
  label VARCHAR NOT NULL,
  items INTEGER NOT NULL
);
INSERT INTO ctl.labels VALUES
  (1, 'plain', 4),
  (2, 'first line' || chr(10) || 'VERDICT: second line', 3),
  (3, 'left' || chr(9) || 'right', 2),
  (4, 'clear' || chr(27) || '[2Jscreen', 1);
