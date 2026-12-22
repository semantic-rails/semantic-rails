- Through an executor, a column whose name the warehouse cannot hold is found under the name the
  statement gives it: any name with a dot on BigQuery, and one longer than 63 bytes on PostgreSQL.
  Such a call failed with a message about a missing column.
