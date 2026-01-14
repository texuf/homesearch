"""Base API client with rate limiting, retry logic, and circuit breaker."""

import asyncio
import logging
import time
from typing import Any, Optional

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


class RateLimitError(Exception):
    """Raised when rate limit is exceeded."""

    pass


class CircuitBreaker:
    """
    Circuit breaker to stop calling an API when it's failing.

    States:
    - CLOSED: Normal operation, requests go through
    - OPEN: API is failing, reject all requests immediately
    - HALF_OPEN: Testing if API is back, allow one request

    Transitions:
    - CLOSED -> OPEN: After failure_threshold consecutive failures
    - OPEN -> HALF_OPEN: After recovery_timeout seconds
    - HALF_OPEN -> CLOSED: On success
    - HALF_OPEN -> OPEN: On failure
    """

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"

    def __init__(
        self,
        name: str,
        failure_threshold: int = 3,
        recovery_timeout: float = 60.0,
    ):
        """
        Initialize the circuit breaker.

        Args:
            name: Name for logging
            failure_threshold: Number of consecutive failures before opening
            recovery_timeout: Seconds to wait before trying again
        """
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.state = self.CLOSED
        self.failure_count = 0
        self.last_failure_time: Optional[float] = None
        self._lock = asyncio.Lock()

    async def can_execute(self) -> bool:
        """Check if a request should be allowed."""
        async with self._lock:
            if self.state == self.CLOSED:
                return True

            if self.state == self.OPEN:
                # Check if we should transition to half-open
                if self.last_failure_time and \
                   time.monotonic() - self.last_failure_time >= self.recovery_timeout:
                    self.state = self.HALF_OPEN
                    logger.info(f"Circuit breaker {self.name}: OPEN -> HALF_OPEN (trying recovery)")
                    return True
                return False

            # HALF_OPEN: allow one request to test
            return True

    async def record_success(self) -> None:
        """Record a successful request."""
        async with self._lock:
            if self.state == self.HALF_OPEN:
                logger.info(f"Circuit breaker {self.name}: HALF_OPEN -> CLOSED (recovered)")
            self.failure_count = 0
            self.state = self.CLOSED

    async def record_failure(self) -> None:
        """Record a failed request."""
        async with self._lock:
            self.failure_count += 1
            self.last_failure_time = time.monotonic()

            if self.state == self.HALF_OPEN:
                self.state = self.OPEN
                logger.warning(f"Circuit breaker {self.name}: HALF_OPEN -> OPEN (still failing)")
            elif self.failure_count >= self.failure_threshold:
                if self.state != self.OPEN:
                    self.state = self.OPEN
                    logger.warning(
                        f"Circuit breaker {self.name}: CLOSED -> OPEN "
                        f"(after {self.failure_count} failures, pausing for {self.recovery_timeout}s)"
                    )

    def is_open(self) -> bool:
        """Check if the circuit is open (rejecting requests)."""
        return self.state == self.OPEN


class TokenBucketRateLimiter:
    """Token bucket rate limiter for API calls."""

    def __init__(self, rate: float, capacity: Optional[int] = None):
        """
        Initialize the rate limiter.

        Args:
            rate: Tokens per second to add
            capacity: Maximum tokens (burst size). Defaults to rate.
        """
        self.rate = rate
        self.capacity = capacity or max(1, int(rate))
        self.tokens = float(self.capacity)
        self.last_update = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: int = 1) -> None:
        """Wait until tokens are available, then consume them."""
        async with self._lock:
            while True:
                self._add_tokens()

                if self.tokens >= tokens:
                    self.tokens -= tokens
                    return

                # Calculate wait time for needed tokens
                needed = tokens - self.tokens
                wait_time = needed / self.rate
                await asyncio.sleep(wait_time)

    def _add_tokens(self) -> None:
        """Add tokens based on elapsed time."""
        now = time.monotonic()
        elapsed = now - self.last_update
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.last_update = now


class BaseAPIClient:
    """Base class for API clients with rate limiting and retry."""

    def __init__(
        self,
        base_url: str,
        rate_limiter: TokenBucketRateLimiter,
        timeout: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.rate_limiter = rate_limiter
        self.client = httpx.AsyncClient(timeout=timeout)

    async def close(self) -> None:
        """Close the HTTP client."""
        await self.client.aclose()

    @retry(
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.ConnectError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def get(
        self,
        endpoint: str,
        params: Optional[dict] = None,
        headers: Optional[dict] = None,
    ) -> Any:
        """Make a GET request with rate limiting and retries."""
        await self.rate_limiter.acquire()

        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        logger.debug(f"GET {url} params={params}")

        response = await self.client.get(url, params=params, headers=headers)

        if response.status_code == 429:
            logger.warning(f"Rate limited on {url}")
            raise RateLimitError(f"Rate limited: {url}")

        response.raise_for_status()
        return response.json()

    @retry(
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.ConnectError)),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    async def post(
        self,
        endpoint: str,
        data: Optional[str] = None,
        json_data: Optional[dict] = None,
        headers: Optional[dict] = None,
    ) -> Any:
        """Make a POST request with rate limiting and retries."""
        await self.rate_limiter.acquire()

        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        logger.debug(f"POST {url}")

        response = await self.client.post(
            url, content=data, json=json_data, headers=headers
        )

        if response.status_code == 429:
            logger.warning(f"Rate limited on {url}")
            raise RateLimitError(f"Rate limited: {url}")

        response.raise_for_status()

        # Some endpoints return plain text
        content_type = response.headers.get("content-type", "")
        if "application/json" in content_type:
            return response.json()
        return response.text
