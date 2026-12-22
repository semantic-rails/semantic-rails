- On Athena the checks of a call share 20 seconds, not 10. Athena takes a second or two to start
  each statement, so a call with several checks could go without its column summaries.
