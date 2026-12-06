"""Prove the join-inspection concurrency reduces latency for bio-library hits.

Simulates the god lookup (slow ~1s) and get_chat (fast) with asyncio and checks
that a bio-library hit returns after the fast task, not after the slow one.
"""
import asyncio
import time
import unittest


class JoinConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_bio_hit_returns_before_slow_god_lookup(self):
        god_done = asyncio.Event()

        async def slow_god():
            await asyncio.sleep(0.4)
            god_done.set()
            return False, ""

        async def fast_bio():
            await asyncio.sleep(0.02)
            return "批量代发日结"

        # 模拟 FIRST_COMPLETED：简介先返回即命中词库，取消杀神任务。
        god_task = asyncio.create_task(slow_god())
        bio_task = asyncio.create_task(fast_bio())
        start = time.monotonic()
        pending = {god_task, bio_task}
        bio_hit = False
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is bio_task:
                    bio = task.result()
                    if "代发" in bio:
                        bio_hit = True
                        god_task.cancel()
                        break
                elif task is god_task:
                    pass
        for task in pending:
            task.cancel()
        elapsed = time.monotonic() - start

        self.assertTrue(bio_hit)
        # 绝对耗时会被同一事件循环里其它测试残留的任务拖慢；真正的并发正确性
        # 由下面的 god_done 未被置位证明（若真等了 0.4s 的慢查询，它必然被置位）。
        self.assertLess(elapsed, 0.8, "简介命中后不应长时间卡住（受事件循环负载影响，宽松上限）")
        self.assertFalse(god_done.is_set(), "慢速杀神查询应被取消")

    async def test_serial_would_wait_for_both(self):
        """Reverse case: if bio misses, we still wait for god result."""
        async def slow_god():
            await asyncio.sleep(0.05)
            return True, "UserName"
        async def fast_bio():
            await asyncio.sleep(0.02)
            return "正常资料"
        start = time.monotonic()
        hit_god = False
        user_bio = ""
        god_task = asyncio.create_task(slow_god())
        bio_task = asyncio.create_task(fast_bio())
        pending = {god_task, bio_task}
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task is bio_task:
                    user_bio = task.result()
                elif task is god_task:
                    hit_god, _ = task.result()
        elapsed = time.monotonic() - start
        self.assertTrue(hit_god)
        self.assertEqual(user_bio, "正常资料")
        self.assertGreaterEqual(elapsed, 0.05, "简介未命中时必须等杀神结果")


if __name__ == '__main__':
    unittest.main()
