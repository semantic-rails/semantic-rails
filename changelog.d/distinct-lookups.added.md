- Lookup models can use `distinct` to keep each combination of physical columns once.
  Live checks test the projected rows for conflicting keys. A separate model over the
  same table can still count every payment.
