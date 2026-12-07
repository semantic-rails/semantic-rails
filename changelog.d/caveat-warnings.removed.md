- **Breaking:** Package caveat warnings are removed: replies from `validate`, `compile`, `query`
  and the MCP `execute` tool no longer carry `SEMANTIC_CAVEAT_APPLIED` warnings, and the
  `caveat_applies` package-test kind is gone (a package test of that kind now fails as an unknown
  kind, and the `CAVEAT_APPLIES_MISMATCH` code no longer exists). A package's `caveats.yml` is
  still read and checked when it loads, so packages that ship one keep loading. The bundled
  `jaffle_shop` sample keeps its `caveats.yml` but no longer ships its two caveat tests.
