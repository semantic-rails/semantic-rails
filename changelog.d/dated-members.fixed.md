- A call by `any()`, such as `account.any(user).country`, counts a row once in each group also when
  the table that says who is a member is dated (`valid:`). Two members of one country whose versions
  began on different days put the row in the group twice. The versions that hold now are read, and
  the calls of this kind that were refused with "reads no dated table" now answer.
- A `where` on an attribute of a dated table keeps a row once beside `any()` too, also when two
  versions of the attribute hold at once.
