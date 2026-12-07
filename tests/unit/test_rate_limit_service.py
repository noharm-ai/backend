"""Unit tests for ``rate_limit_service``.

The limiter counts the requests of each user in fixed one-minute windows, in
redis, and refuses the ones above the limit of the route's budget. Redis is
replaced with an in-memory fake that implements only what the limiter uses
(a pipeline with ``incr`` and ``expire``), and the clocks are patched, so each
rule can be driven directly:

* a user is refused from the request after the limit on, until the next minute;
* users and budgets are counted apart;
* a redis failure never blocks a request, and pauses the limiter so the
  timeout is not paid again on every request;
* the limiter is off in the test environment, with ``RATE_LIMIT_ENABLED`` off
  and for a budget whose limit is 0.
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from redis.connection import SSLConnection
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisClusterException
from redis.exceptions import TimeoutError as RedisTimeoutError

from exception.rate_limit_error import RateLimitError
from models.enums import NoHarmENV, RateLimitBudgetEnum
from services import rate_limit_service

# 12:00:20 of some day: 40 seconds before the minute ends
_NOW = 1_800_000_020.0


class _FakePipeline:
    """The two commands the limiter sends, applied when executed."""

    def __init__(self, store):
        self._store = store
        self._commands = []

    def incr(self, key):
        """Queue an INCR"""
        self._commands.append(("incr", key))

    def expire(self, key, seconds):
        """Queue an EXPIRE"""
        self._commands.append(("expire", key, seconds))

    def execute(self):
        """Run the queued commands and return their results, in order"""
        return [self._store.run(command) for command in self._commands]


class _FakeRedis:
    """Counters and their ttl, in memory."""

    def __init__(self):
        self.counters = {}
        self.ttl = {}
        self.round_trips = 0
        self.error = None

    def pipeline(self, transaction=True):
        """Open a pipeline, failing first when an error was armed"""
        assert transaction is False
        self.round_trips += 1
        if self.error is not None:
            raise self.error
        return _FakePipeline(self)

    def run(self, command):
        """Apply one command"""
        if command[0] == "incr":
            self.counters[command[1]] = self.counters.get(command[1], 0) + 1
            return self.counters[command[1]]

        self.ttl[command[1]] = command[2]
        return True


@pytest.fixture
def fake_redis():
    """The limiter switched on, counting in a fake redis, with a limit of 3"""
    fake = _FakeRedis()
    config = rate_limit_service.Config

    with patch.object(config, "ENV", NoHarmENV.PRODUCTION.value), patch.object(
        config, "RATE_LIMIT_ENABLED", True
    ), patch.object(
        config, "RATE_LIMIT_REDIS_HOST", "limiter.example.com"
    ), patch.object(config, "RATE_LIMIT_DEFAULT", 3), patch.object(
        config, "RATE_LIMIT_BULK", 5
    ), patch.object(
        config, "RATE_LIMIT_INTEGRATION", 4
    ), patch.object(
        rate_limit_service, "_get_client", return_value=fake
    ), patch.object(
        rate_limit_service, "_paused_until", 0.0
    ), patch.object(
        rate_limit_service.logger, "backend_logger"
    ):
        yield fake


@pytest.fixture
def clock():
    """The wall clock and the monotonic clock, both movable by the test"""
    state = MagicMock(now=_NOW, monotonic=1000.0)

    with patch.object(
        rate_limit_service.time, "time", side_effect=lambda: state.now
    ), patch.object(
        rate_limit_service.time, "monotonic", side_effect=lambda: state.monotonic
    ):
        yield state


def _check(user_id=42, budget=RateLimitBudgetEnum.DEFAULT, times=1):
    """Count ``times`` requests of the user"""
    for _ in range(times):
        rate_limit_service.check(user_id=user_id, budget=budget)


# --------------------------------------------------------------------------
# counting
# --------------------------------------------------------------------------


def test_requests_up_to_the_limit_go_through(fake_redis, clock):
    """The limit itself is still allowed"""
    _check(times=3)

    assert list(fake_redis.counters.values()) == [3]


def test_the_request_after_the_limit_is_refused(fake_redis, clock):
    """The error says how long to wait and what was exceeded"""
    _check(times=3)

    with pytest.raises(RateLimitError) as refused:
        _check()

    assert refused.value.retry_after == 40
    assert refused.value.limit == 3
    assert refused.value.count == 4
    assert refused.value.budget == "default"


def test_the_wait_is_never_shorter_than_a_second(fake_redis, clock):
    """At the very end of the minute the client is still told to wait"""
    clock.now = _NOW + 39.9
    _check(times=3)

    with pytest.raises(RateLimitError) as refused:
        _check()

    assert refused.value.retry_after == 1


def test_the_next_minute_starts_from_zero(fake_redis, clock):
    """A fixed window: the count does not carry over"""
    _check(times=3)
    clock.now = _NOW + 40

    _check(times=3)

    assert sorted(fake_redis.counters.values()) == [3, 3]


def test_each_user_has_its_own_count(fake_redis, clock):
    """One user at the limit does not block another"""
    _check(user_id=42, times=3)

    _check(user_id=43, times=3)


def test_each_budget_has_its_own_count_and_limit(fake_redis, clock):
    """A bulk action does not eat the default budget, and has a higher limit"""
    _check(budget=RateLimitBudgetEnum.DEFAULT, times=3)

    _check(budget=RateLimitBudgetEnum.BULK, times=5)

    with pytest.raises(RateLimitError) as refused:
        _check(budget=RateLimitBudgetEnum.BULK)

    assert refused.value.limit == 5
    assert refused.value.budget == "bulk"


def test_a_counter_expires_by_itself(fake_redis, clock):
    """Every key gets a ttl longer than its window"""
    _check()

    assert list(fake_redis.ttl.values()) == [120]


def test_a_request_costs_one_round_trip(fake_redis, clock):
    """INCR and EXPIRE travel in the same pipeline"""
    _check(times=2)

    assert fake_redis.round_trips == 2


# --------------------------------------------------------------------------
# redis failures
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        RedisConnectionError("unreachable"),
        RedisTimeoutError("too slow"),
        # the cluster client's own errors are not RedisError
        RedisClusterException("no reachable node"),
        RuntimeError("anything else"),
    ],
)
def test_a_redis_failure_lets_the_request_through(fake_redis, clock, error):
    """The limiter fails open: redis down must not stop the pharmacist"""
    fake_redis.error = error

    _check()


def test_a_client_that_cannot_be_created_lets_the_request_through(fake_redis, clock):
    """The cluster client connects when created: failing there is a redis failure"""
    with patch.object(
        rate_limit_service,
        "_get_client",
        side_effect=RedisClusterException("no reachable node"),
    ) as get_client:
        _check(times=3)

    assert get_client.call_count == 1


def test_a_redis_failure_pauses_the_limiter(fake_redis, clock):
    """The timeout is paid once, not again on every request"""
    fake_redis.error = RedisTimeoutError("too slow")

    _check(times=5)

    assert fake_redis.round_trips == 1


def test_the_limiter_comes_back_after_the_pause(fake_redis, clock):
    """Once the pause is over redis is tried again"""
    fake_redis.error = RedisTimeoutError("too slow")
    _check()
    fake_redis.error = None

    clock.monotonic += rate_limit_service.FAILURE_PAUSE_SECONDS - 1
    _check()
    assert fake_redis.round_trips == 1

    clock.monotonic += 1
    _check()
    assert fake_redis.round_trips == 2


# --------------------------------------------------------------------------
# development: in memory, never redis
# --------------------------------------------------------------------------


@pytest.fixture
def development(fake_redis, clock):
    """The limiter as it runs on a developer's machine, with empty counters"""
    with patch.object(
        rate_limit_service.Config, "ENV", NoHarmENV.DEVELOPMENT.value
    ), patch.object(rate_limit_service, "_memory_counters", {}), patch.object(
        rate_limit_service, "_memory_window", None
    ):
        yield fake_redis


def test_development_counts_without_redis(development, clock):
    """That environment cannot reach the limiter's redis: it is never called"""
    with patch.object(rate_limit_service, "_get_client") as get_client:
        _check(times=3)

    get_client.assert_not_called()
    assert development.round_trips == 0
    assert list(rate_limit_service._memory_counters.values()) == [3]


def test_development_refuses_over_the_limit(development, clock):
    """Same limits and same error as with redis"""
    _check(times=3)

    with pytest.raises(RateLimitError) as refused:
        _check()

    assert refused.value.count == 4
    assert refused.value.limit == 3
    assert refused.value.retry_after == 40


def test_development_counts_each_user_and_budget_apart(development, clock):
    """One counter per user and budget, as the redis keys"""
    _check(user_id=1, times=3)
    _check(user_id=2, times=3)
    _check(user_id=1, budget=RateLimitBudgetEnum.BULK, times=5)

    assert sorted(rate_limit_service._memory_counters.values()) == [3, 3, 5]


def test_development_keeps_only_the_current_minute(development, clock):
    """A new minute starts from zero and drops the counters of the last one"""
    _check(user_id=1, times=3)
    _check(user_id=2, times=2)

    clock.now += 60
    _check(user_id=1)

    assert list(rate_limit_service._memory_counters.values()) == [1]


def test_development_ignores_a_paused_redis(development, clock):
    """The pause after a redis failure belongs to the redis path only"""
    with patch.object(rate_limit_service, "_paused_until", clock.monotonic + 30):
        _check(times=3)

        with pytest.raises(RateLimitError):
            _check()


# --------------------------------------------------------------------------
# switches
# --------------------------------------------------------------------------


def test_nothing_is_counted_in_the_test_environment(fake_redis, clock):
    """Tests have no redis: the limiter is off there"""
    with patch.object(rate_limit_service.Config, "ENV", NoHarmENV.TEST.value):
        _check(times=10)

    assert fake_redis.round_trips == 0


def test_nothing_is_counted_when_the_limiter_is_disabled(fake_redis, clock):
    """RATE_LIMIT_ENABLED=false is the switch to turn it off in production"""
    with patch.object(rate_limit_service.Config, "RATE_LIMIT_ENABLED", False):
        _check(times=10)

    assert fake_redis.round_trips == 0


def test_nothing_is_counted_without_a_redis_of_its_own(fake_redis, clock):
    """No RATE_LIMIT_REDIS_HOST: the limiter is off, it never uses the cache redis"""
    config = rate_limit_service.Config

    with patch.object(config, "RATE_LIMIT_REDIS_HOST", ""), patch.object(
        config, "REDIS_HOST", "cache.example.com"
    ), patch.object(rate_limit_service, "_get_client") as get_client:
        _check(times=10)

        assert rate_limit_service.is_enabled() is False

    get_client.assert_not_called()
    assert fake_redis.round_trips == 0


def test_development_needs_no_redis_host(development, clock):
    """In memory there is nothing to connect to: the host is not asked for"""
    with patch.object(rate_limit_service.Config, "RATE_LIMIT_REDIS_HOST", ""):
        _check(times=3)

        with pytest.raises(RateLimitError):
            _check()


def test_a_budget_with_limit_zero_is_not_counted(fake_redis, clock):
    """0 turns one budget off and leaves the others on"""
    with patch.object(rate_limit_service.Config, "RATE_LIMIT_INTEGRATION", 0):
        _check(budget=RateLimitBudgetEnum.INTEGRATION, times=10)

    assert fake_redis.round_trips == 0


# --------------------------------------------------------------------------
# dry run (budgets that count without refusing)
# --------------------------------------------------------------------------


def _dry_run_counts(logger):
    """The counts of the rate_limit_exceeded_dry_run events logged"""
    events = [json.loads(call.args[0]) for call in logger.warning.call_args_list]

    return [e["count"] for e in events if e["event"] == "rate_limit_exceeded_dry_run"]


def test_the_names_budget_only_counts_by_default(fake_redis, clock):
    """Over its limit the names budget lets the request through"""
    with (
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES", 3),
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES_ENFORCE", False),
    ):
        _check(budget=RateLimitBudgetEnum.NAMES, times=10)


def test_a_dry_run_logs_once_every_limit_requests(fake_redis, clock):
    """Logged on the first request over the limit and once every ``limit``
    requests after it, so the peak shows without a line per request"""
    with (
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES", 3),
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES_ENFORCE", False),
        patch.object(rate_limit_service.logger, "backend_logger") as logger,
    ):
        _check(budget=RateLimitBudgetEnum.NAMES, times=10)

    assert _dry_run_counts(logger) == [4, 7, 10]
    event = json.loads(logger.warning.call_args_list[0].args[0])
    assert event == {
        "event": "rate_limit_exceeded_dry_run",
        "user": 42,
        "budget": "names",
        "limit": 3,
        "count": 4,
    }


def test_a_dry_run_logs_nothing_within_the_limit(fake_redis, clock):
    """Up to the limit there is nothing to log"""
    with (
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES", 3),
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES_ENFORCE", False),
        patch.object(rate_limit_service.logger, "backend_logger") as logger,
    ):
        _check(budget=RateLimitBudgetEnum.NAMES, times=3)

    assert _dry_run_counts(logger) == []


def test_the_names_budget_refuses_once_enforced(fake_redis, clock):
    """RATE_LIMIT_NAMES_ENFORCE switches the refusal on"""
    with (
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES", 3),
        patch.object(rate_limit_service.Config, "RATE_LIMIT_NAMES_ENFORCE", True),
    ):
        _check(budget=RateLimitBudgetEnum.NAMES, times=3)

        with pytest.raises(RateLimitError) as refused:
            _check(budget=RateLimitBudgetEnum.NAMES)

    assert refused.value.budget == "names"


def test_every_other_budget_is_enforced():
    """Only the names budget has a dry run"""
    for budget in RateLimitBudgetEnum:
        if budget != RateLimitBudgetEnum.NAMES:
            assert rate_limit_service.is_enforced(budget)


def test_every_budget_has_a_limit():
    """A new budget without a limit would fail on its first request"""
    for budget in RateLimitBudgetEnum:
        assert isinstance(rate_limit_service.get_limit(budget), int)


# --------------------------------------------------------------------------
# client
# --------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def standalone_redis():
    """The plain client, unless a test asks for the cluster one"""
    with patch.object(rate_limit_service.Config, "RATE_LIMIT_REDIS_CLUSTER", False):
        yield


def test_the_client_gives_up_fast_and_does_not_retry():
    """redis-py retries with backoff by default: too slow for a per-request check"""
    with patch.object(rate_limit_service, "_client", None), patch.object(
        rate_limit_service.Config, "RATE_LIMIT_REDIS_TIMEOUT", 0.25
    ):
        client = rate_limit_service._get_client()

    kwargs = client.connection_pool.connection_kwargs

    assert kwargs["socket_timeout"] == 0.25
    assert kwargs["socket_connect_timeout"] == 0.25
    assert kwargs["retry"].get_retries() == 0


def test_the_client_connects_to_the_limiters_own_redis():
    """The counters live apart from the cache: its host is never the target"""
    with patch.object(rate_limit_service, "_client", None), patch.object(
        rate_limit_service.Config, "REDIS_HOST", "cache.example.com"
    ), patch.object(
        rate_limit_service.Config, "RATE_LIMIT_REDIS_HOST", "limiter.example.com"
    ), patch.object(
        rate_limit_service.Config, "RATE_LIMIT_REDIS_PORT", "6380"
    ):
        client = rate_limit_service._get_client()

    kwargs = client.connection_pool.connection_kwargs

    assert kwargs["host"] == "limiter.example.com"
    assert kwargs["port"] == "6380"


@pytest.mark.parametrize("ssl", [True, False])
def test_the_client_follows_the_ssl_switch(ssl):
    """An instance without in-transit encryption is reached without TLS"""
    with patch.object(rate_limit_service, "_client", None), patch.object(
        rate_limit_service.Config, "RATE_LIMIT_REDIS_SSL", ssl
    ):
        client = rate_limit_service._get_client()

    is_ssl = issubclass(client.connection_pool.connection_class, SSLConnection)

    assert is_ssl is ssl


def test_a_serverless_redis_gets_the_cluster_client():
    """ElastiCache Serverless only supports clients of the cluster protocol"""
    config = rate_limit_service.Config

    with patch.object(rate_limit_service, "_client", None), patch.object(
        config, "RATE_LIMIT_REDIS_CLUSTER", True
    ), patch.object(
        config, "RATE_LIMIT_REDIS_HOST", "limiter.example.com"
    ), patch.object(
        config, "RATE_LIMIT_REDIS_PORT", "6379"
    ), patch.object(
        config, "RATE_LIMIT_REDIS_TIMEOUT", 0.25
    ), patch.object(
        rate_limit_service, "RedisCluster"
    ) as cluster:
        client = rate_limit_service._get_client()

    kwargs = cluster.call_args.kwargs

    assert client is cluster.return_value
    assert kwargs["host"] == "limiter.example.com"
    assert kwargs["port"] == "6379"
    assert kwargs["ssl"] is True
    assert kwargs["socket_timeout"] == 0.25
    assert kwargs["socket_connect_timeout"] == 0.25
    assert kwargs["retry"].get_retries() == 0
    # the endpoint is the cluster: the slots are always asked from it
    assert kwargs["dynamic_startup_nodes"] is False
    # the cluster client refuses a database number
    assert "db" not in kwargs


def test_the_client_is_created_once():
    """One client per container, reused by every request"""
    with patch.object(rate_limit_service, "_client", None), patch.object(
        rate_limit_service, "_create_client"
    ) as create:
        first = rate_limit_service._get_client()
        second = rate_limit_service._get_client()

    assert first is second
    assert create.call_count == 1
