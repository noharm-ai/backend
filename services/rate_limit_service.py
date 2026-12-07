"""Service: per-user request rate limit.

Counts the requests of each user in fixed one-minute windows, in redis (in
memory in development), and refuses the ones above the limit of the route's
budget (RateLimitBudgetEnum).
Called right after authentication, before any database work: by @api_endpoint,
and by @rate_limited on the authenticated routes outside it (/names).
The rules are in docs/agents/rate-limit.md.
"""

import json
import threading
import time

import redis
from redis.backoff import NoBackoff
from redis.cluster import RedisCluster
from redis.retry import Retry

from config import Config
from exception.rate_limit_error import RateLimitError
from models.enums import NoHarmENV, RateLimitBudgetEnum
from models.main import redis_cert_reqs
from utils import logger

WINDOW_SECONDS = 60
# a key outlives its window, so a counter is never left behind without a ttl
KEY_TTL_SECONDS = WINDOW_SECONDS * 2
# after a redis failure the limiter stays off this long in this container,
# instead of paying the timeout again on every request
FAILURE_PAUSE_SECONDS = 30

_client = None
_paused_until = 0.0

# development only: the counters of the current minute, in this process
_memory_counters: dict[str, int] = {}
_memory_window = None
_memory_lock = threading.Lock()


def check(user_id: int, budget: RateLimitBudgetEnum):
    """Count one request of the user against the budget.

    Raises RateLimitError when the user is over the budget's limit in the
    current minute; a budget not enforced yet (is_enforced) only logs it.
    A failure of the limiter never blocks: whatever goes wrong while
    counting, the request goes through.
    """
    limit = get_limit(budget)
    if not is_enabled() or limit <= 0:
        return

    now = time.time()
    window = int(now // WINDOW_SECONDS)
    key = f"ratelimit:{budget.value}:{user_id}:{window}"

    if counts_in_memory():
        count = _count_in_memory(key=key, window=window)
        logger.backend_logger.debug(
            json.dumps(
                {
                    "event": "rate_limit_count",
                    "store": "memory",
                    "user": user_id,
                    "budget": budget.value,
                    "count": count,
                    "limit": limit,
                    "resets_in": _seconds_to_next_window(now),
                }
            )
        )
    else:
        count = _count_in_redis(key=key)

    if count is not None and count > limit:
        if not is_enforced(budget):
            _log_dry_run(user_id=user_id, budget=budget, limit=limit, count=count)
            return

        raise RateLimitError(
            retry_after=_seconds_to_next_window(now),
            limit=limit,
            count=count,
            budget=budget.value,
        )


def _count_in_redis(key: str) -> int | None:
    """Count the request in the limiter's redis.

    Returns None when it could not be counted: the limiter then stays off for
    FAILURE_PAUSE_SECONDS in this container.
    """
    global _paused_until  # pylint: disable=global-statement

    if time.monotonic() < _paused_until:
        return None

    try:
        pipeline = _get_client().pipeline(transaction=False)
        pipeline.incr(key)
        pipeline.expire(key, KEY_TTL_SECONDS)
        return pipeline.execute()[0]
    except Exception as error:  # pylint: disable=broad-exception-caught
        # every failure, not only RedisError: the cluster client raises errors
        # outside that hierarchy (RedisClusterException when no node answers),
        # and the limiter must never be the reason a request fails
        _paused_until = time.monotonic() + FAILURE_PAUSE_SECONDS
        logger.backend_logger.warning(
            json.dumps(
                {
                    "event": "rate_limit_unavailable",
                    "error": type(error).__name__,
                    "message": str(error),
                    "pause_seconds": FAILURE_PAUSE_SECONDS,
                }
            )
        )
        return None


def _count_in_memory(key: str, window: int) -> int:
    """Count the request in this process (development).

    Only the current minute is kept: the counters of the previous one are
    dropped when the minute changes.
    """
    global _memory_window  # pylint: disable=global-statement

    with _memory_lock:
        if window != _memory_window:
            if _memory_counters:
                logger.backend_logger.debug(
                    json.dumps(
                        {
                            "event": "rate_limit_window_reset",
                            "store": "memory",
                            "counters": dict(_memory_counters),
                        }
                    )
                )
            _memory_counters.clear()
            _memory_window = window

        _memory_counters[key] = _memory_counters.get(key, 0) + 1

        return _memory_counters[key]


def counts_in_memory() -> bool:
    """Tell whether this environment counts in memory instead of redis.

    Development cannot reach the limiter's redis (it lives inside the VPC), so
    there the limiter never connects to one: it counts in the process, which
    is enough for a single local server and is lost when it restarts.
    """
    return Config.ENV == NoHarmENV.DEVELOPMENT.value


def is_enabled() -> bool:
    """Tell whether requests are being counted in this environment.

    Outside development the limiter needs a redis of its own: without
    RATE_LIMIT_REDIS_HOST it is off, and it never counts in the cache redis.
    """
    if not Config.RATE_LIMIT_ENABLED or Config.ENV == NoHarmENV.TEST.value:
        return False

    return counts_in_memory() or bool(Config.RATE_LIMIT_REDIS_HOST)


def is_enforced(budget: RateLimitBudgetEnum) -> bool:
    """Tell whether a request over the budget's limit is refused.

    The names budget only counts (dry run) until RATE_LIMIT_NAMES_ENFORCE: its
    limit is not sized from production data yet, and refusing a name leaves it
    unresolved on the patient lists and stops a report's name load.
    """
    if budget == RateLimitBudgetEnum.NAMES:
        return Config.RATE_LIMIT_NAMES_ENFORCE

    return True


def _log_dry_run(user_id: int, budget: RateLimitBudgetEnum, limit: int, count: int):
    """Log a request over the limit of a budget that does not refuse yet.

    Logged on the first request over the limit and then once every ``limit``
    requests (count = limit + 1, 2 * limit + 1, ...), not on every request: a
    list without a batch url sends thousands of name requests in a minute.
    The highest count logged in a minute is the peak within ``limit``.
    """
    if (count - 1) % limit != 0:
        return

    logger.backend_logger.warning(
        json.dumps(
            {
                "event": "rate_limit_exceeded_dry_run",
                "user": user_id,
                "budget": budget.value,
                "limit": limit,
                "count": count,
            }
        )
    )


def get_limit(budget: RateLimitBudgetEnum) -> int:
    """Return the requests per user per minute the budget allows (0 = no limit)"""
    limits = {
        RateLimitBudgetEnum.DEFAULT: Config.RATE_LIMIT_DEFAULT,
        RateLimitBudgetEnum.BULK: Config.RATE_LIMIT_BULK,
        RateLimitBudgetEnum.INTEGRATION: Config.RATE_LIMIT_INTEGRATION,
        RateLimitBudgetEnum.NAMES: Config.RATE_LIMIT_NAMES,
    }

    return limits[budget]


def _seconds_to_next_window(now: float) -> int:
    """Return how long until the current window ends, at least one second"""
    return max(1, WINDOW_SECONDS - int(now % WINDOW_SECONDS))


def _get_client():
    """Return the limiter's redis client, created on the first request.

    The cluster client talks to the server when it is created (it asks for the
    slots), so this is only called from inside check's failure handling.
    """
    global _client  # pylint: disable=global-statement

    if _client is None:
        _client = _create_client()

    return _client


def _create_client():
    """Create the client of the limiter's own redis.

    The counters live apart from the cache (RATE_LIMIT_REDIS_HOST), so neither
    load nor a failure of one reaches the other. The cache client also waits
    2s and retries: fine for a cache read, too much for a check that runs on
    every request. This one gives up fast and does not retry.
    """
    options = {
        "host": Config.RATE_LIMIT_REDIS_HOST,
        "port": Config.RATE_LIMIT_REDIS_PORT,
        "decode_responses": True,
        "ssl": Config.RATE_LIMIT_REDIS_SSL,
        "ssl_cert_reqs": redis_cert_reqs(Config.ENV),
        "socket_timeout": Config.RATE_LIMIT_REDIS_TIMEOUT,
        "socket_connect_timeout": Config.RATE_LIMIT_REDIS_TIMEOUT,
        "retry": Retry(NoBackoff(), 0),
        # the limiter only reads integers: RESP2 needs no HELLO on connect
        "protocol": 2,
    }

    if Config.RATE_LIMIT_REDIS_CLUSTER:
        # ElastiCache Serverless only supports clients of the cluster protocol.
        # Its endpoint is the whole cluster: the client keeps asking it for the
        # slots instead of the nodes it learns (dynamic_startup_nodes)
        return RedisCluster(dynamic_startup_nodes=False, **options)

    return redis.StrictRedis(db=0, **options)
