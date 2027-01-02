- **`previous` in a window that starts inside a period** reads the whole of the earlier period. A call
  by month from 17 November read October from the 17th only, unless another column of the call, such
  as a `rolling` or a `ytd`, read further back. Answers change for the first period of such windows.
