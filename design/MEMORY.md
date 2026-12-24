# Long-term memory

Memory is opt-in. A root session owns the memory runtime. Children keep their own Note and do not write
or automatically read the parent's memories. AGENTS.md is the place for binding rules.
Memories are fallible background information and grant no permissions.

## Persistence and recall

One Markdown file holds one fact. Its stem is its identity. Global and repository
scopes share a local directory. Linked worktrees share the identity of the common
Git directory. Validate scope before search, injection and mutation. Preserve manual
edits and explicit saves against background changes. Check every observed version under one exclusive lock before publishing a batch.
Stage replacements and keep the originals until all writes succeed. Roll back
filesystem errors while the lock is held. Readers take a shared lock. Lock
contention fails promptly so a pending batch can be retried.

Rebuild a transient SQLite FTS5 index off the event loop. Tokenize CJK pairs and
identifier components. Pinned facts have a separate bounded budget. For each admitted
user input, rank candidates locally and optionally ask a configured System One
endpoint for relevance. Startup never waits for the index. An immediate prompt allows up to 25 ms for readiness. Freeze recalled text before
the corresponding input as an internal session event. A retry uses that same text.
Append subsequent recalls to history and exclude them from the visible transcript.
Do not replace a sent block when a file changes. Compaction can retire old recalls.

## Extraction

Explicit saves use the Memory tool. Automatic learning uses the transcript as the
buffer. A pending entry references only accepted transcript positions from a completed turn. One task at a time per root. Turn count, idle time,
compaction and bounded shutdown share a flush path. Advance only through the frozen
batch on success, including a valid empty result. No periodic job outside the session.

The final model route decides what can be sent, including after interception.
On the same route with only local tools, reuse the sent prefix, schemas and tool
choice with an appended extraction instruction. Reject returned calls without
execution and retain the pending batch. Active provider-side tools can run before
the reply arrives, so use a bounded projection of unprocessed turns without tools
for those requests and whenever the route changes. Keep whole turns where possible,
shortening the first oversized turn before JSON encoding. Advance only through the
turns sent, including if cancellation races a successful write. Exclude reasoning, attachments, injected context and
raw tool output from that projection. Memory usage is separate from the foreground
context estimate. A failed extraction must not abort the turn or switch providers.
