- **Long metrics files with a loop load in time in step with their length:** 800 metrics whose `for:`
  entries all led into one loop of metrics took nearly four seconds to check, and eight times as
  long at twice the length. They take a few hundredths of a second now, and the findings are the
  same.
