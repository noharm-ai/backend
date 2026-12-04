"""Service: per-user request rate limit.

Counts the requests of each user in fixed one-minute windows, in redis, and
refuses the ones above the limit of the route's budget (RateLimitBudgetEnum).
Called by @api_endpoint right after authentication, before any database work.
The rules are in docs/agents/rate-limit.md.
"""

import json
import time

import redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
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


def check(user_id: int, budget: RateLimitBudgetEnum):
    """Count one request of the user against the budget.

    Raises RateLimitError when the user is over the budget's limit in the
    current minute. A redis failure never blocks: the request goes through.
    """
    global _paused_until  # pylint: disable=global-statement

    limit = get_limit(budget)
    if not is_enabled() or limit <= 0:
        return

    if time.monotonic() < _paused_until:
        return

    now = time.time()
    window = int(now // WINDOW_SECONDS)
    key = f"ratelimit:{budget.value}:{user_id}:{window}"

    try:
        pipeline = _get_client().pipeline(transaction=False)
        pipeline.incr(key)
        pipeline.expire(key, KEY_TTL_SECONDS)
        count = pipeline.execute()[0]
    except RedisError as error:
        _paused_until = time.monotonic() + FAILURE_PAUSE_SECONDS
        logger.backend_logger.warning(
            json.dumps(
                {
                    "event": "rate_limit_unavailable",
                    "message": str(error),
                    "pause_seconds": FAILURE_PAUSE_SECONDS,
                }
            )
        )
        return

    if count > limit:
        raise RateLimitError(
            retry_after=_seconds_to_next_window(now),
            limit=limit,
            count=count,
            budget=budget.value,
        )


def is_enabled() -> bool:
    """Tell whether requests are being counted in this environment"""
    return Config.RATE_LIMIT_ENABLED and Config.ENV != NoHarmENV.TEST.value


def get_limit(budget: RateLimitBudgetEnum) -> int:
    """Return the requests per user per minute the budget allows (0 = no limit)"""
    limits = {
        RateLimitBudgetEnum.DEFAULT: Config.RATE_LIMIT_DEFAULT,
        RateLimitBudgetEnum.BULK: Config.RATE_LIMIT_BULK,
        RateLimitBudgetEnum.INTEGRATION: Config.RATE_LIMIT_INTEGRATION,
    }

    return limits[budget]


def _seconds_to_next_window(now: float) -> int:
    """Return how long until the current window ends, at least one second"""
    return max(1, WINDOW_SECONDS - int(now % WINDOW_SECONDS))


def _get_client():
    """Return the limiter's own redis client, on the limiter's own redis.

    The counters live apart from the cache (RATE_LIMIT_REDIS_HOST), so neither
    load nor a failure of one reaches the other. The cache client also waits
    2s and retries: fine for a cache read, too much for a check that runs on
    every request. This one gives up fast and only once.
    """
    global _client  # pylint: disable=global-statement

    if _client is None:
        _client = redis.StrictRedis(
            host=Config.RATE_LIMIT_REDIS_HOST,
            port=Config.RATE_LIMIT_REDIS_PORT,
            db=0,
            decode_responses=True,
            ssl=Config.RATE_LIMIT_REDIS_SSL,
            ssl_cert_reqs=redis_cert_reqs(Config.ENV),
            socket_timeout=Config.RATE_LIMIT_REDIS_TIMEOUT,
            socket_connect_timeout=Config.RATE_LIMIT_REDIS_TIMEOUT,
            retry=Retry(NoBackoff(), 0),
        )

    return _client
