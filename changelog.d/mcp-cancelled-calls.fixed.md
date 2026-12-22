- Cancelling a tool call no longer stops either MCP server, at whatever moment the cancellation
  arrives. A call cancelled while it waits for its turn is never run, and one cancelled while it
  runs is answered as cancelled. One that the server has not begun, or that already has its reply,
  is answered as usual, also when the client has not read the reply yet. The other calls keep their
  replies.
