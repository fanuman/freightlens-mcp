# FreightLens MCP

[![CI](https://github.com/fanuman/freightlens-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/fanuman/freightlens-mcp/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that lets AI apps such as Claude Desktop read freight documents
and check invoices against quotes in [FreightLens](https://github.com/fanuman/freight-doc-intelligence).

> **Principle: the LLM reads, software decides.** Every number the model sees was computed by FreightLens's code,
> including the formatted amounts (`USD 56.00`). The model only explains results; it never does arithmetic,
> and it cannot approve or reject documents.

**Status:** works over stdio (Claude Desktop) and as a stateless HTTP service in Docker, tested in CI. Over HTTP
every request needs a Keycloak access token made for this server. Next: token exchange, so each caller sees only
their own company's documents; then a public deployment (see [Roadmap](#roadmap)). All data is synthetic, from
FreightLens's own generator.

## What you can ask

With the server connected, a user can ask Claude in plain English:

> "Do any of my FreightLens invoices have overcharges?"

Claude lists the documents, reads each invoice's stored comparison with its quote, and answers from the computed
results. In a test on the synthetic data it found, for example:

| Invoice | Charge | Quoted | Invoiced | Over |
|---|---|---|---|---|
| INV-791511 | Origin Terminal Handling | USD 230.00 | USD 286.00 | USD 56.00 |

## How it fits together

```mermaid
flowchart LR
    U[User] --> H[Claude Desktop<br/>MCP host]
    H -- "MCP over stdio" --> S[freightlens-mcp<br/>this server]
    S -- "HTTPS + login token" --> A[FreightLens API]
    A --> D[(Postgres<br/>row-level security)]
    W[FreightLens web app] --> A
```

The server is **one more client of the FreightLens API**, like the web app. It never touches the database, so
login, tenant isolation and validation all stay in FreightLens.

## What the server offers

| Kind | Name | What it does | Behaviour |
|---|---|---|---|
| Tool | `list_documents` | Newest quotes and invoices with type and status | Read-only |
| Tool | `get_document` | What FreightLens read from one document: route, charges, total, issues, comparison | Read-only |
| Tool | `reconcile_invoice` | Compares an invoice with its quote and lists every discrepancy | Writes; safe to repeat (idempotent) |
| Resource | `freightlens://documents/{id}` | One document as JSON, for a user to attach to a chat | Read-only |
| Prompt | `explain_discrepancies` | "Explain this invoice's differences for the person who pays it" | Picked by the user |

## Design decisions

- **Adapter over the REST API, not a second backend.** The server reuses FreightLens's authentication and
  row-level security instead of holding database credentials.
- **Results shaped for a model** (`views.py`). Only the useful fields are returned; money comes as integer cents
  *and* a `display` string formatted by code; each reconcile outcome comes with a fixed sentence explaining it.
- **Human decisions stay human.** Approving, correcting or rejecting a document under review is not exposed:
  FreightLens requires a person's note to approve over an error, and that should not be a model's choice.
- **Errors the model can act on.** Known failures become MCP tool errors with a next step
  ("Document not found. Call list_documents to see valid ids."). Unexpected failures show the model only a
  generic message; the details go to the server log (stderr), never into the conversation.
- **Input checked twice.** The tool schema limits values (for example `limit` is 1 to 100), and the client accepts
  only UUIDs as document ids, so model input can never change the API path.
- **Tool annotations** mark which tools are read-only and which are idempotent, so a host can decide when to ask
  the user for approval.
- **Tools are plain functions, grouped by topic.** Each receives its dependencies through the SDK's request
  context (`ctx`, hidden from the model), so adding a tool means writing one function and one `register` line,
  and per-caller authentication can later change one module instead of every tool.
- **Stateless over HTTP.** No sessions are kept, so any copy of the server can answer any request: it can run
  behind a load balancer and scale out without sticky sessions.
- **Not public until it has auth.** Today the server logs in to FreightLens with one account from `.env`, so
  anyone who could reach it would act as that account. It listens on `127.0.0.1` by default, DNS rebinding
  protection is always on, and it will not be deployed publicly before OAuth maps each caller to their own
  FreightLens company.

## Quick start

Requirements: Python 3.11+, and FreightLens running locally (see its
[Quick start](https://github.com/fanuman/freight-doc-intelligence#quick-start)) with an account and a few
processed documents.

```bash
git clone https://github.com/fanuman/freightlens-mcp.git
cd freightlens-mcp
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # then fill in FREIGHTLENS_EMAIL and FREIGHTLENS_PASSWORD
```

### Try it in the MCP Inspector

```bash
npx @modelcontextprotocol/inspector "$PWD/venv/bin/freightlens-mcp"
```

### Connect it to Claude Desktop

Settings → Desktop app → Extensions → Local MCP servers → Edit config, then add:

```json
{
  "mcpServers": {
    "freightlens": {
      "command": "/absolute/path/to/freightlens-mcp/venv/bin/freightlens-mcp"
    }
  }
}
```

Restart Claude Desktop. The server finds its `.env` on its own, so no other settings are needed.

### Run it as an HTTP service

```bash
freightlens-mcp --transport http        # MCP at http://127.0.0.1:8765/mcp, health check at /healthz
```

Or in Docker, next to a local FreightLens (secrets are passed at run time and are never in the image):

```bash
docker build -t freightlens-mcp .
docker run --rm -d --name freightlens-mcp -p 127.0.0.1:8765:8765 --env-file .env \
  -e FREIGHTLENS_API_URL=http://host.docker.internal:8000 \
  -e KEYCLOAK_JWKS_URL=http://host.docker.internal:8080/realms/freightlens/protocol/openid-connect/certs \
  freightlens-mcp
```

Connect any MCP client that supports Streamable HTTP (for example the MCP Inspector) to
`http://localhost:8765/mcp`.

| Setting | Default | Meaning |
|---|---|---|
| `MCP_TRANSPORT` / `--transport` | `stdio` | `stdio` or `http` |
| `MCP_HOST` / `--host` | `127.0.0.1` | Address to listen on (the Docker image uses `0.0.0.0`) |
| `MCP_PORT` / `--port` | `8765` | Port to listen on |
| `MCP_ALLOWED_HOSTS` | none | Extra `Host` names to accept, comma-separated (for example `mcp.example.com`). Requests for any other host are refused with `421`. |
| `KEYCLOAK_ISSUER` | required for HTTP | Who issues tokens, e.g. `http://localhost:8080/realms/freightlens`. Must equal the token's `iss`. |
| `MCP_RESOURCE_URL` | required for HTTP | This server's public URL, e.g. `http://localhost:8765/mcp`. Must be in the token's `aud`. |
| `KEYCLOAK_JWKS_URL` | issuer + `/protocol/openid-connect/certs` | Where to download Keycloak's public keys, when that address differs from the issuer (Docker). |
| `MCP_AUTH` | on | `none` turns token checks off, for a quick local try or CI only. |

### Authentication (HTTP)

The HTTP server is an OAuth 2.1 **resource server**: it checks tokens but never sees a password.
[Keycloak](https://www.keycloak.org) logs users in and signs their tokens (`docker compose up -d` starts it
locally, see `compose.yml`).

On every request the server (`auth.py`) checks the token's signature against Keycloak's published public keys
(RS256 only), then that `iss` is the configured issuer, that `aud` contains `MCP_RESOURCE_URL` and that it has
not expired. The MCP SDK then requires the `freightlens:read` scope and answers for the server:

| Request | Answer |
|---|---|
| No token, or one that fails a check | `401`, with a `WWW-Authenticate` header pointing to the metadata below |
| Valid token without `freightlens:read` | `403 insufficient_scope` |
| Valid token | the MCP request runs |

`GET /.well-known/oauth-protected-resource/mcp` (RFC 9728) tells a client which authorization server to log in
with. Without the Keycloak settings the HTTP server refuses to start, unless `MCP_AUTH=none` is set on purpose.

**Not yet:** the server still calls FreightLens with its own service account, so it knows *who* is asking but
does not yet limit them to their own company. Exchanging the caller's token for one made for FreightLens
(RFC 8693 token exchange) is the next step.

## Development

```bash
pytest          # 57 tests: client, server (in-process MCP client), HTTP (real uvicorn server) and auth
ruff check . && ruff format --check .
mypy            # strict
```

The server tests connect a real MCP `Client` to the server in-process and send real `tools/list`,
`tools/call`, `resources/read` and `prompts/get` requests. The HTTP tests start the real web app with uvicorn
and check MCP calls, the health check, host checking and that no session is created. The auth tests sign tokens
with a key pair made for each run and check that forged, expired, wrongly addressed and `alg: none` tokens are
refused, both by the verifier and by the running server. FreightLens and Keycloak are faked with
`httpx.MockTransport`, so no API, database or Keycloak is needed.

GitHub Actions runs ruff, mypy and pytest on Python 3.11 and 3.13, and builds the Docker image and waits for
its health check, on every push and pull request.

```
src/freightlens_mcp/
  client.py            HTTP client for the FreightLens API (login, token refresh, clear errors)
  views.py             what the tools return: small typed models, money formatted by code
  context.py           shared dependencies, handed to each handler through the SDK's context
  errors.py            FreightLens failures -> MCP tool and resource errors
  tools/               one module per topic, each with a register() that lists its tools
    documents.py       list_documents, get_document
    reconciliation.py  reconcile_invoice
  resources.py         the document resource template
  prompts.py           explain_discrepancies
  server.py            create_server(): assembles the parts above
  http_app.py          the web app: /mcp (stateless) and /healthz
  auth.py              checks Keycloak access tokens for the HTTP server
  cli.py               the freightlens-mcp command: stdio or HTTP (HTTP needs auth settings)
tests/
  test_client.py
  test_server.py
  test_http.py
  test_auth.py
Dockerfile              non-root image; settings and secrets arrive at run time
compose.yml             Keycloak for local development
.github/workflows/ci.yml
```

## Roadmap

- [x] Local server over stdio: three tools, a resource template, a prompt, 28 tests
- [x] Stateless Streamable HTTP transport, health check, DNS rebinding protection, Docker image, CI
- [x] OAuth 2.1 resource server: HTTP requests need a Keycloak token (signature, issuer, audience, expiry, scope)
- [ ] Token exchange (RFC 8693), so each caller is mapped to their own FreightLens company instead of a
      service account
- [ ] Deploy to AWS (ECS Fargate, Terraform) once OAuth is in place
- [ ] Threat model (tool poisoning, confused deputy, token passthrough)
- [ ] Tool-selection evaluation: does the model pick the right tool with the right arguments, and does it ever
      do arithmetic itself?
