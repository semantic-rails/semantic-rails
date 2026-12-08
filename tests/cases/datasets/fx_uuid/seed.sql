-- fx_uuid: two tenants whose key is a UUID, and twelve charges that name a tenant by that UUID (a
-- UUID slot of a caller's row condition is held on real warehouses). Every value is a literal. Run
-- by DuckDB in UTC; plain SQL that PostgreSQL 16 also takes. The loader gives the column each
-- warehouse's own UUID type.

CREATE SCHEMA tenancy;

-- The tenant list. tenant_id is a UUID, written in its canonical lower-case form.
CREATE TABLE tenancy.tenants (
  tenant_id UUID PRIMARY KEY,
  tenant_name VARCHAR NOT NULL
);
INSERT INTO tenancy.tenants VALUES
  ('0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 'Alder'),
  ('e4c8d1f0-35a7-4b62-8d9e-7f0a2b3c4d5e', 'Birch');

-- One row per charge. Six name Alder (100.00 in all), five name Birch, and charge 12 names no
-- tenant: under a caller's condition on tenant it is visible to nobody.
CREATE TABLE tenancy.charges (
  charge_id INTEGER PRIMARY KEY,
  tenant_id UUID,
  amount DECIMAL(10,2) NOT NULL,
  charged_on DATE NOT NULL
);
INSERT INTO tenancy.charges VALUES
  (1, '0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 10.00, DATE '2026-01-05'),
  (2, 'e4c8d1f0-35a7-4b62-8d9e-7f0a2b3c4d5e', 30.00, DATE '2026-01-09'),
  (3, '0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 20.50, DATE '2026-01-20'),
  (4, 'e4c8d1f0-35a7-4b62-8d9e-7f0a2b3c4d5e', 12.25, DATE '2026-01-28'),
  (5, '0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 5.25, DATE '2026-02-02'),
  (6, '0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 40.00, DATE '2026-02-14'),
  (7, 'e4c8d1f0-35a7-4b62-8d9e-7f0a2b3c4d5e', 8.00, DATE '2026-02-17'),
  (8, 'e4c8d1f0-35a7-4b62-8d9e-7f0a2b3c4d5e', 50.50, DATE '2026-02-25'),
  (9, '0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 7.75, DATE '2026-03-03'),
  (10, 'e4c8d1f0-35a7-4b62-8d9e-7f0a2b3c4d5e', 9.25, DATE '2026-03-11'),
  (11, '0b9f6a52-7c1e-4d3a-9f58-2e6b1c4d7a10', 16.50, DATE '2026-03-19'),
  (12, NULL, 3.00, DATE '2026-03-27');
