- Cancelling a running tool call no longer stops either MCP server. The other calls keep
  their replies, and a call cancelled while it waits for its turn is never run.
