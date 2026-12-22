- On BigQuery, `check`, `profile` and the authoring tools read the catalog of the package's dataset.
  They named no dataset, which BigQuery refuses, so no check could run.
- A BigQuery package may name its project, `schema: my-project.my_dataset`. A dash in the project's id
  was written as another character, so every call read a project that does not exist.
