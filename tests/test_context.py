import tempfile
import unittest
from pathlib import Path

from vault_gates import context


class TestRunContext(unittest.TestCase):
    def setUp(self):
        self._prev = context.install(context.RunContext())

    def tearDown(self):
        context.install(self._prev)

    def test_new_context_is_isolated(self):
        old = context.current()
        old.cancel.set()
        old.set_process_limit(1)
        fresh = context.new_context()
        self.assertFalse(fresh.cancelled)
        self.assertEqual(fresh.process_limit, context.DEFAULT_PROCESS_LIMIT)
        self.assertIsNot(old, fresh)

    def test_reserve_and_release_target(self):
        ctx = context.current()
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "a.jxl"
            key = ctx.reserve_target(dst)
            self.assertIsNotNone(key)
            self.assertIsNone(ctx.reserve_target(dst))
            ctx.release_target(key)
            self.assertIsNotNone(ctx.reserve_target(dst))

    def test_process_limit_lower_bound(self):
        ctx = context.current()
        ctx.set_process_limit(0)
        self.assertEqual(ctx.process_limit, 1)
        ctx.set_process_limit(8)
        self.assertEqual(ctx.process_limit, 8)

    def test_install_restores_previous(self):
        old = context.current()
        other = context.RunContext(2)
        prev = context.install(other)
        self.assertIs(prev, old)
        self.assertIs(context.current(), other)
        context.install(prev)
        self.assertIs(context.current(), old)


if __name__ == "__main__":
    unittest.main()
