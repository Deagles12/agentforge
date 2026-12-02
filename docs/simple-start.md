# AgentForge: simple start (Windows)

Install Python 3.10+, Git, Codex CLI and OpenCode CLI on each PC. Each person signs
into their own ChatGPT account once using `codex login`. OpenRouter is not a
replacement for Codex authentication. Double-click Start-AgentForge.cmd, save
your own OpenRouter key, enter a Git project directory and task, approve sending
relevant code to OpenRouter, then click Run. No separate Codex chat or global
AgentForge installation is required for this web-run mode: a per-session MCP
configuration is provided to Codex.

OpenRouter workers in web-run mode are limited to models ending in :free.
No claim of savings or successful completion is made without actual results.
The key is verified via OpenRouter's key endpoint and stored in Windows
Credential Manager. OpenCode receives it in its process environment; trusted
worker code may be able to read it. Never use this with untrusted repositories
or tools, and restrict the key's spending limit in OpenRouter. The web server
is loopback-only. Run uses Codex workspace-write sandbox, not unrestricted mode.
A non-Git folder is not supported. Verify on the target Windows installation.
