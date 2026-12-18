# Security Policy

## Supported version

Security fixes are accepted for the current major version.

## Reporting

Do not publish an exploitable path traversal, command execution, or network exposure issue before maintainers have had a reasonable opportunity to respond. Use the repository's private security advisory feature when available.

## Deployment model

MuseScore Scribe MCP is intended for local use:

- MCP over local stdio;
- QML bridge on loopback only;
- local filesystem access restricted by configured roots;
- optional local MuseScore subprocess for export.

Do not bind the QML WebSocket server to a public interface. The bridge's token authentication is meant for local processes, and it has no transport encryption.

The server has no network transport of its own. ChatGPT on the web can reach it only through OpenAI's Secure MCP Tunnel, which the user runs on their own computer (see the guide's *ChatGPT configuration*). While the tunnel runs, the tools are available to that ChatGPT account with the same file access as a local client: keep the allowed folders narrow, keep write approvals on, and stop the tunnel when the work is done.

## File access

Keep `MUSESCORE_MCP_ALLOWED_ROOTS` narrow. The server resolves and normalizes paths before use, but an overly broad allow-list grants the MCP client broad local file output access.

## MCP client approvals

Configure the client to require approval for writes. Review destructive actions such as score closing and canonical document deletion, and save open work before allowing replacement operations.
