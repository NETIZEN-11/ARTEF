> **Status note (October 2026):** this document was written as the original design and describes some features that are planned rather than implemented (for example cryptographically sealed baselines, SSO/OIDC login, LLM-generated adversarial prompts and RAG grounding). For what ARTEF actually does today, and how to run it, see the [README](../README.md); the code and tests are authoritative.

# API Documentation

## Base URL
- Development: `http://localhost:8000/api/v1`
- Production: `https://api.redteam.example.com/api/v1`

## Request / Response Lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor Client as Client (Frontend / CLI)
    participant Sec as Security & Size Middleware
    participant Rate as Rate Limiter (Redis / In-Memory)
    participant Route as FastAPI Router (/api/v1)
    participant Auth as JWT Auth Dependency (RS256)
    participant Svc as Application Service
    participant Repo as Repository Layer
    participant DB as SQLite / PostgreSQL (aiosqlite / asyncpg)

    Client->>Sec: HTTP Request + Bearer Token
    Sec->>Sec: Validate CSP, HSTS, Size (<10MB)
    Sec->>Rate: Consume Token Bucket
    Rate-->>Sec: OK (Remaining quota)
    Sec->>Route: Route matching
    Route->>Auth: Resolve Current User & Roles
    Auth->>Auth: Verify RS256 Signature & Claims
    Auth-->>Route: Valid User Principal
    Route->>Svc: Call Domain Service
    Svc->>Repo: Execute Query / Mutation
    Repo->>DB: Async SQL via SQLAlchemy
    DB-->>Repo: Database Result
    Repo-->>Svc: Domain Model
    Svc-->>Route: Output Data
    Route-->>Sec: Pydantic Schema Serialization
    Sec-->>Client: HTTP 200/201 JSON Response + Headers
```

## Authentication

All endpoints (except `/health`, `/ready`, `/auth/login`, `/auth/register`) require a valid JWT Bearer token.

```
Authorization: Bearer <access_token>
```

### Token Endpoints

#### Login
```http
POST /auth/login
Content-Type: application/json
X-Refresh-Token-Cookie: true

{
  "username": "admin",
  "password": "admin123"
}
```

Response:
```json
{
  "access_token": "eyJ...",
  "refresh_token": null,
  "token_type": "bearer",
  "expires_in": 1800
}
```

Browser clients send `X-Refresh-Token-Cookie: true`. The API returns the
refresh credential only as the `HttpOnly` `artef_refresh_token` cookie and
keeps the access token in frontend memory. Browser requests must include
credentials. Non-browser clients that omit the header retain the JSON
`refresh_token` response for SDK compatibility.

#### Refresh Token
```http
POST /auth/refresh
Content-Type: application/json
X-Refresh-Token-Cookie: true

{}
```
Browser refresh uses the `artef_refresh_token` cookie and rotates it on
success. Non-browser clients may continue sending `refresh_token` in the
request body. `POST /auth/logout` clears the browser cookie.

#### Get Current User
```http
GET /auth/me
Authorization: Bearer <access_token>
```

### Streaming generation

`POST /mcp/proxy/stream` accepts the same request body and authorization as
`POST /mcp/proxy`. It responds as `text/event-stream` with `token` events
(`{"text":"..."}`), followed by `done`; provider failures are reported as an
`error` event. Guardrail rejections are returned as an HTTP 403 before the
stream begins. The existing non-streaming endpoint remains available.

`POST /mcp/protocol` forwards JSON-RPC 2.0 messages to the Streamable HTTP MCP
server configured in `/mcp/config`. It forwards upstream session and protocol
version headers and relays either JSON responses or SSE streams. Tool-call
arguments are checked when the configured guardrail is enabled. An optional
`MCP_UPSTREAM_AUTH_TOKEN` environment variable supplies a bearer token to the
upstream server; it is never returned by the configuration API.

## Core Endpoints

### Health & Monitoring
- `GET /health` - Basic health check
- `GET /ready` - Readiness check (DB, Redis, etc.)
- `GET /metrics` - Prometheus metrics

### Target Agents
- `GET /agents` - List agents
- `POST /agents` - Create agent
- `GET /agents/{id}` - Get agent
- `PATCH /agents/{id}` - Update agent
- `POST /agents/{id}/test` - Test agent connectivity
- `DELETE /agents/{id}` - Delete agent

### Test Suites
- `GET /suites` - List suites
- `POST /suites` - Create suite
- `POST /suites/validate` - Validate suite schema
- `POST /suites/import/yaml` - Import from YAML
- `POST /suites/import/json` - Import from JSON
- `GET /suites/{id}` - Get suite with test cases
- `POST /suites/{id}/versions` - Create new version

### Model Comparison Matrices
- `POST /matrices` - Create a matrix from a suite, test-case IDs, and model/agent configurations.
- `GET /matrices` - List matrix history.
- `GET /matrices/{id}` - Get matrix configuration and cells.
- `GET /matrices/{id}/summary` - Get execution progress.
- `POST /matrices/{id}/execute` - Queue execution in the evaluation worker.
- `GET /matrices/{id}/comparison` - Get side-by-side per-case results and aggregate metrics.

Example creation request:

```json
{
  "name": "Model release comparison",
  "suite_id": "00000000-0000-0000-0000-000000000001",
  "test_case_ids": ["00000000-0000-0000-0000-000000000002"],
  "configurations": [
    {
      "execution_mode": "provider",
      "model_provider": "openai",
      "model_id": "gpt-4o-mini"
    },
    {
      "execution_mode": "target_agent",
      "model_provider": "OpenAI-compatible agent",
      "model_id": "release-candidate",
      "target_agent_id": "00000000-0000-0000-0000-000000000003"
    }
  ]
}
```

`execution_mode` defaults to `target_agent` for backward compatibility. In that
mode, the selected registered endpoint is called and provider/model values are
labels. `provider` mode invokes the selected provider directly using credentials
from a matching server-side role configuration (`PRIMARY_JUDGE_*`,
`SECONDARY_JUDGE_*`, `GENERATOR_*`, or `PLANNER_*`). API keys and endpoint URLs are
never accepted in the comparison request or persisted in its matrix/run snapshot.
Supported direct providers are OpenAI, Anthropic, Google Gemini, operator-configured
OpenAI-compatible endpoints, and Ollama. OpenAI-compatible endpoints require a
role-specific `*_BASE_URL`; Ollama defaults to `http://localhost:11434/v1`.
Azure OpenAI, AWS Bedrock, Cohere, and Mistral are not supported by this execution
path. Matrix execution is asynchronous.

The comparison summary reports suite pass rate, per-case verdict and response,
average latency, token usage, and cost when pricing is known. Direct provider usage
uses provider token metadata when available; target-agent usage falls back to a
character-based token estimate. Cost is an estimate based on ARTEF's pricing table
and is omitted for unknown provider/model pricing. The best model is selected by
pass rate, then average latency, then estimated cost when pricing is available.

Administrators can test a role-configured provider with
`POST /settings/models/test-connection` using
`{"provider":"openai","model_name":"gpt-4o-mini"}`. The endpoint makes a small live
completion request (which may incur provider cost), returns only connection status
and latency, and never accepts or returns credentials. Model configuration records
may contain non-secret options only; credential fields are rejected on write and
redacted when legacy records are read.

### RAG Evaluation
- `POST /rag/evaluate` - Evaluate supplied retrieved documents and an answer against a query and optional ground-truth documents.

The request accepts `query`, `answer`, `retrieved_docs` (objects with a `content`
field), optional `ground_truth_docs`, and an optional `test_case_id`. Its response
uses `retrieval_result` and `generation_result`, each containing the evaluator
metrics, elapsed time, and errors. Retrieval quality is calculated from supplied
documents using lexical ground-truth matching and ranking metrics; generation
metrics are deterministic lexical support/relevance heuristics. The endpoint does
not invoke a retriever or an LLM judge and does not persist evaluation history.

### Test Cases
- `GET /test-cases/suite/{suite_id}` - List test cases
- `POST /test-cases/suite/{suite_id}` - Create test case
- `GET /test-cases/{id}` - Get test case
- `PATCH /test-cases/{id}` - Update test case
- `DELETE /test-cases/{id}` - Delete test case

### Runs
- `GET /runs` - List runs (with filters)
- `POST /runs` - Create and start run
- `GET /runs/{id}` - Get run details
- `POST /runs/{id}/cancel` - Cancel running run
- `GET /runs/{id}/executions` - List executions
- `GET /runs/{id}/results` - List results

### Results
- `GET /results/run/{run_id}` - List results for run
- `GET /results/{id}` - Get result details

### Regressions
- `GET /regressions/run/{run_id}` - List regressions
- `GET /regressions/baseline/{baseline_id}` - List by baseline
- `GET /regressions/{id}` - Get regression details
- `POST /regressions/{id}/acknowledge` - Acknowledge regression

### Baselines
- `GET /baselines` - List baselines
- `POST /baselines` - Create baseline
- `GET /baselines/suite/{suite_id}/active` - Get active baseline
- `GET /baselines/{id}` - Get baseline
- `GET /baselines/{id}/items` - List baseline items
- `POST /baselines/{id}/approve` - Approve baseline
- `POST /baselines/{id}/deactivate` - Deactivate baseline

### Reviews
- `GET /reviews` - List review queue
- `GET /reviews/{id}` - Get review
- `POST /reviews/{id}/assign` - Assign reviewer
- `POST /reviews/{id}/label` - Label review
- `GET /reviews/{id}/labels` - List review labels
- `POST /reviews/{id}/escalate` - Escalate review

### Reports
- `GET /reports/run/{run_id}` - Get run report (JSON)
- `GET /reports/run/{run_id}/markdown` - Get run report (Markdown)

### Settings
- `GET /settings/config` - Get system configuration
- `GET /settings/models` - List model configurations
- `POST /settings/models` - Create model config
- `GET /settings/prompts` - List prompt versions
- `POST /settings/prompts/promote` - Promote prompt version
- `GET /settings/feature-flags` - List feature flags
- `PATCH /settings/feature-flags/{id}` - Update feature flag

## Users & Roles
- `GET /users` - List users
- `GET /users/{id}` - Get user
- `PATCH /users/{id}` - Update user
- `POST /users/{id}/roles/{role_id}` - Assign role
- `DELETE /users/{id}/roles/{role_id}` - Remove role
- `GET /roles` - List roles
- `POST /roles` - Create role
- `GET /permissions` - List permissions

## Error Responses

All errors follow a consistent format:

```json
{
  "code": "ERROR_CODE",
  "message": "Human readable message",
  "details": {}
}
```

Common HTTP status codes:
- `200` - Success
- `201` - Created
- `400` - Validation Error
- `401` - Unauthorized
- `403` - Forbidden
- `404` - Not Found
- `409` - Conflict
- `422` - Unprocessable Entity
- `429` - Rate Limited
- `500` - Internal Server Error
- `503` - Service Unavailable

## Rate Limiting

Default limits:
- 100 requests per minute per IP
- Headers: `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`
- 429 response includes `Retry-After` header

## Pagination

List endpoints support:
- `skip` - Number of items to skip (default: 0)
- `limit` - Maximum items to return (default: 100, max: 1000)

Response includes:
- `items` - Array of items
- `total` - Total count
- `skip` - Skip value used
- `limit` - Limit value used

## Filtering & Sorting

Common filter parameters:
- `status` - Filter by status
- `severity` - Filter by severity
- `category` - Filter by category
- `target_agent_id` - Filter by agent
- `suite_id` - Filter by suite
- `created_after` - Filter by date
- `created_before` - Filter by date

Sort parameters:
- `sort_by` - Field to sort by
- `sort_order` - `asc` or `desc` (default: `desc`)

## Webhooks

Configure webhook URLs in settings for:
- Critical findings
- Gate failures
- Review SLA breaches
- Cost threshold exceeded
- Provider outages

Webhook payload includes event type, timestamp, and relevant resource data.