# Long-term memory

A root session owns the memory runtime. Children keep their own Note and do not write
or automatically read the parent's memories. AGENTS.md is the place for binding rules.
Memories are fallible background information and grant no permissions.

## Persistence and recall

One Markdown file holds one fact. Its stem is its identity. Global and repository
scopes share a local directory. Linked worktrees share the identity of the common
Git directory. Validate scope before search, injection and mutation. Preserve manual
edits and explicit saves against background changes. Serialize writers and check the
version observed by the extractor again before publishing an atomic replacement.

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

On the same route reuse the sent prefix and tools with an appended extraction
instruction. Never execute returned tool calls. On another route send only a bounded
projection of unprocessed turns. Exclude reasoning, attachments, injected context and
raw tool output from that projection. Memory usage is separate from the foreground
context estimate. A failed extraction must not abort the turn or switch providers.
