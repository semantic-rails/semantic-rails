- **Breaking:** The command line has six commands: `query`, `catalog`, `values` (in place of
  `valid-values`), `check`, `export-contract` and `mcp stdio`, plus `--version`. Each takes the
  package folder with `--path`, or runs in it. Removed: `init`, `setup`, `debug`, `doctor`, the
  `profile` and `project` commands, `packages`, `ls`, `discover`, `inspect`, `compile`,
  `validate`, `validate-config`, `parse-config`, `build-package`, `test-package`,
  `diff-package`, `impact-report`, `promote-package`, `build-options`, `run-examples`,
  `segment-validate`, `segment-explain`, `segment-preview`, and `mcp setup`, `mcp doctor` and
  `mcp client-config`. Removed options: choosing a package by name, the environment and audience
  options, `catalog`'s tag filter, and `check`'s package tests, comparison with a base revision
  and artifact output.
- The bundled `jaffle_shop` and `tpch_sf1_showcase` sample packages and the two example package
  files that came with them are removed; [`examples/pigeon`](examples/pigeon) is the example
  package.
