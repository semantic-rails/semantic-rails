- Each statement the engine sends on a connection it opens now ends with a comment that says what
  it is for, such as `/* semantic-rails: unmatched */`, so a warehouse's query history shows what
  the checks beside an answer cost. The comment is constant, `sql` and `sql_also` hold the text
  without it, and an executor is sent the text without it. `query_tag` works as before.
- `render_text(result, include=["sql"])`, the Query server's `include: ["sql"]` and
  `query --sql` also print the statements in `sql_also`, each headed by its purpose.
- `docs/QUERY_CALL.md` lists the statements a call can run, and when each is skipped.
