"""Offline regressions for the detached catalog and pricing follow-up."""

import asyncio
import unittest
from decimal import Decimal, localcontext

from sigma.provider_accounting import Tariff, maximum_liability, usage_cost
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_routing import CatalogScope


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_suppression_cannot_escape_capacity(self):
        cache = CatalogCache(max_inflight=1)
        scope = CatalogScope("o", "c", "openai", "p", None, None, "g", "v")
        other = CatalogScope("o", "d", "openai", "p", None, None, "g", "v")
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        finish = asyncio.Event()

        async def load():
            entered.set()
            try:
                await asyncio.Future()
                raise AssertionError("Cancellation fixture unexpectedly resumed")
            except asyncio.CancelledError:
                cancelled.set()
                await finish.wait()
                return ()

        task = asyncio.create_task(cache.get(scope, load))
        await entered.wait()
        cache.invalidate(scope)
        await cancelled.wait()
        try:
            with self.assertRaises(RuntimeError):
                await cache.get(other, load)
        finally:
            finish.set()
        with self.assertRaises(RuntimeError):
            await task

    async def test_timeout_suppression_does_not_publish(self):
        cache = CatalogCache(deadline=0.01)
        scope = CatalogScope("o", "c", "openai", "p", None, None, "g", "v")

        async def load():
            try:
                await asyncio.Future()
                raise AssertionError("Cancellation fixture unexpectedly resumed")
            except asyncio.CancelledError:
                return ()

        with self.assertRaises(TimeoutError):
            await cache.get(scope, load)


class AccountingTests(unittest.TestCase):
    def test_ambient_decimal_context_cannot_lower_liability(self):
        tariff = Tariff(
            "v",
            Decimal("2.123456789"),
            Decimal("3.123456789"),
            Decimal("1.123456789"),
            Decimal("3.123456789"),
        )
        expected = maximum_liability(tariff, 123456, 56789)
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(maximum_liability(tariff, 123456, 56789), expected)
            self.assertEqual(
                usage_cost(
                    tariff,
                    input_tokens=123456,
                    output_tokens=56789,
                    cached_input_tokens=0,
                    reasoning_output_tokens=0,
                ),
                expected,
            )


if __name__ == "__main__":
    unittest.main()
