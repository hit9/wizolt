# Maintainer notes

These documents describe implementation decisions and invariants. User documentation lives in
[`docs/`](../docs/); the repository's agent entry point is [`AGENTS.md`](../AGENTS.md).

- [Design](DESIGN.md): orientation, module boundaries and durable decisions.
- [State ownership](STATE_OWNERSHIP.md): main/subagent isolation, shared services and data lifetimes.
- [Known issues](KNOWN_ISSUES.md): accepted costs and unresolved terminal behavior.
- [Plugin issues](PLUGIN_ISSUES.md): approval, read-only metadata and worker-cost options for the
  plugin contract.
- [Dependency review](DEPENDENCY_REVIEW.md): production dependency costs and alternatives.
- [Security audit](SECURITY_AUDIT.md): the 2026-12-02 dependency and source security review;
  findings, verification evidence and fix options (in Chinese).
- [Tools and prompts](TOOLS_AND_PROMPTS.md): the plugin abilities to choose a turn's tools and
  substitute a user-written prompt, and the two bundled plugins built on them.
- [Transcript appearance](TRANSCRIPT_APPEARANCE.md): transcript rows as format strings over a
  host-owned block structure, in a `/theme` Transcript tab; density levels become presets,
  per-tool overrides stay sparse; presenters unchanged above.
