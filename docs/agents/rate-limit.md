# Per-user Rate Limit (`rate_limit_service`, `@api_endpoint(rate_limit=...)`)

Every authenticated request is counted per user in redis, and a user over the limit gets `429`. It exists because of accounts driven by scripts (thousands of requests per minute): the API Gateway throttle is one global number and cannot tell users apart.

- **Where:** `@api_endpoint` calls `rate_limit_service.check` right after the JWT is verified, before the schema is set and before any query. A refused request costs one redis round trip and no database work. Don't move the check after database work, and don't add a query to it
- **Key:** the user id of the JWT, never the IP (a whole hospital leaves through one address) and never the schema (switching schema must not reset the count)
- **Window:** fixed clock minutes. `INCR` + `EXPIRE` in one pipeline, key `ratelimit:<budget>:<user id>:<minute>`, ttl of two windows
- **Budgets** (`RateLimitBudgetEnum`): a route counts against exactly one, each with its own limit per user per minute:

  | Budget | Routes | Env var | Default |
  |---|---|---|---|
  | `DEFAULT` | every route that names no other | `RATE_LIMIT_DEFAULT` | 200 |
  | `BULK` | `POST /prescriptions/status`, `GET /intervention/outcome-data`, `POST /intervention/set-outcome` | `RATE_LIMIT_BULK` | 600 |
  | `INTEGRATION` | `POST /static/prescriptions/status` | `RATE_LIMIT_INTEGRATION` | 300 |

  The numbers come from 14 days of production logs (November 2026): ordinary use stays at or below 62 requests per minute in 99.99% of the user-minutes; the frontend's multiple check and multiple outcome send one request per item and reached 432 and 330 per minute; the integrations peaked at 147
- **`BULK` is for frontend actions that send one request per item of a list**, not for "heavy" routes. If the frontend starts batching those actions, move the routes back to `DEFAULT`. A new route gets a budget of its own only with numbers that show the default would break a legitimate use
- **Answer:** `429`, code `errors.tooManyRequests`, the wait in seconds as `retryAfter` in the body and as the `Retry-After` header (exposed through CORS in `app/__init__.py`). ⚠ Contract with the **frontend**: its bulk actions wait and resume, and the evaluation keepalive ignores the 429 (`services/api.js`)
- **Its own redis:** the counters live in an instance apart from the cache one: `RATE_LIMIT_REDIS_HOST` / `RATE_LIMIT_REDIS_PORT`. Neither load nor a failure of one reaches the other, and the cache's eviction policy never drops a counter. Without a host of its own the limiter uses `REDIS_HOST` (development: a single local redis); production sets it. Losing its data only resets the current minute: no persistence or replica is required
- **Production is ElastiCache Serverless (Valkey)**, which only supports clients of the cluster protocol and always uses TLS: `RATE_LIMIT_REDIS_CLUSTER=true` (redis-py's `RedisCluster`), port `6379`, `RATE_LIMIT_REDIS_SSL` left on. A local redis is not a cluster, so the default is the plain client. What the cluster mode asks of the code:
  - **One key per check.** `INCR` and `EXPIRE` go in one pipeline because they name the same key, so the same slot and one round trip. A second key in that pipeline (another counter, a longer window) may live in another slot: it becomes another round trip, and `MULTI` or a script over both fails with `CROSSSLOT` unless the keys share a hash tag (`{...}`)
  - **The client connects when it is created** (it asks for the slots and the command table: three connections, once per container), so `_get_client` is only called inside `check`'s failure handling
  - **Its errors are not all `RedisError`** (`RedisClusterException` when no node answers): `check` catches everything on purpose. Don't narrow it
  - **No database number** (`db`) and no `SELECT`: the cluster client refuses them
- **Fails open:** a failure while counting never blocks a request. The limiter has its own redis client (`RATE_LIMIT_REDIS_TIMEOUT`, default 0.25s, no retry: redis-py retries with backoff by default) and after a failure it stays off for 30s in that container (`FAILURE_PAUSE_SECONDS`), so the timeout is not paid on every request. A server that refuses the connection costs under a millisecond; one that stops answering costs one timeout with the plain client and up to three with the cluster client (the pipeline, then the client asking for the slots again). A connection that went stale while the container was idle is replaced inside the same check. Don't reuse the cache client (`models.main.redis_client`, 2s timeout) here
- **Switches:** `RATE_LIMIT_ENABLED=false` turns the limiter off; a limit of `0` turns one budget off. It is always off in the test environment (no redis there)
- **Logs:** a refused request logs `rate_limited` (user, schema, path, budget, limit, count), the event to build the CloudWatch metric and alarm on; a redis failure logs `rate_limit_unavailable`
- **What it does not cover:** routes outside `@api_endpoint` (login, refresh, `/public/`), and automations that stay under the limit. Lambda-invoked jobs (`utils/static_context.py`) don't pass through `@api_endpoint` and are not counted
- **`GET /prescriptions` is refused (405):** the list is `POST /prescriptions`. In the same logs the only callers of the GET were scripts. It stays routed to be refused as the logged user: an unrouted method falls into the global handler (500 and a stack trace per call)
- Tests: `tests/unit/test_rate_limit_service.py` (counting, failures, switches), `tests/unit/test_api_endpoint_decorator.py` (the 429 and the budget of a route), `tests/integration/test_rate_limit.py` (the answer through real routes and the routes of each budget)
