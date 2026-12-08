import random
import unittest

from agentforge.recovery import (Attempt, Category, CooldownRegistry, Failure, RecoveryPolicy,
                                 classify_failure, plan_next)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class ClassifyTests(unittest.TestCase):
    def cat(self, out="", code=1, **kw):
        return classify_failure(code, out, **kw).category

    def test_rules(self):
        cases = {
            "HTTP 401 bad": Category.AUTH, "Forbidden": Category.AUTH, "Invalid API Key": Category.AUTH,
            "permission revoked": Category.AUTH, "Unauthorized": Category.AUTH,
            "free-models-per-day exceeded": Category.GLOBAL_QUOTA, "Daily limit": Category.GLOBAL_QUOTA,
            "Quota exceeded": Category.GLOBAL_QUOTA,
            "error 429": Category.MODEL_RATE_LIMIT, "Rate limit hit": Category.MODEL_RATE_LIMIT,
            "rate-limit": Category.MODEL_RATE_LIMIT, "provider.rate_limited": Category.MODEL_RATE_LIMIT,
            "Model not found": Category.MODEL_UNAVAILABLE, "no longer available": Category.MODEL_UNAVAILABLE,
            "does not support tools": Category.MODEL_UNAVAILABLE, "tool use is not supported": Category.MODEL_UNAVAILABLE,
            "Executable not found": Category.CONFIG_FATAL, "'x' is not recognized as a cmd": Category.CONFIG_FATAL,
            "unsupported version": Category.CONFIG_FATAL, "Invalid config": Category.CONFIG_FATAL,
            "502 bad gateway": Category.TRANSIENT, "503": Category.TRANSIENT, "504": Category.TRANSIENT,
            "connection reset": Category.TRANSIENT, "timed out": Category.TRANSIENT, "ECONNRESET": Category.TRANSIENT,
            "temporarily unavailable": Category.TRANSIENT, "boom": Category.TRANSIENT, "": Category.TRANSIENT,
        }
        for out, want in cases.items():
            with self.subTest(out=out):
                self.assertEqual(self.cat(out), want)

    def test_http_codes_whole_numbers(self):
        self.assertEqual(self.cat("id 14290 and 24013"), Category.TRANSIENT)

    def test_cancel_and_timeouts_first(self):
        self.assertEqual(self.cat("401", cancelled=True), Category.CANCELLED)
        self.assertEqual(self.cat("401", timeout_kind="startup"), Category.STARTUP_TIMEOUT)
        self.assertEqual(self.cat("", timeout_kind="idle"), Category.IDLE_TIMEOUT)
        self.assertEqual(self.cat("", timeout_kind="exec"), Category.EXEC_TIMEOUT)
        self.assertEqual(self.cat("", code=0, cancelled=True), Category.CANCELLED)

    def test_retry_after(self):
        self.assertEqual(classify_failure(1, "429 Retry-After: 30").retry_after, 30.0)
        self.assertEqual(classify_failure(1, "rate limit, retry after 12 seconds").retry_after, 12.0)
        self.assertIsNone(classify_failure(1, "429").retry_after)

    def test_zero_exit(self):
        with self.assertRaises(ValueError):
            classify_failure(0, "ok")


class PolicyTests(unittest.TestCase):
    def test_defaults_roundtrip(self):
        p = RecoveryPolicy()
        self.assertEqual((p.max_attempts, p.backoff, p.recovery_budget), (4, (3.0, 8.0, 15.0), 300.0))
        self.assertEqual(RecoveryPolicy.from_dict(p.to_dict()), p)
        self.assertEqual(RecoveryPolicy.from_dict(None), p)

    def test_from_dict_ignores_unknown(self):
        p = RecoveryPolicy.from_dict({"max_attempts": 2, "nope": 1, "backoff": [1, 2]})
        self.assertEqual((p.max_attempts, p.backoff), (2, (1.0, 2.0)))

    def test_invalid(self):
        for bad in ({"max_attempts": 0}, {"jitter": 1.5}, {"jitter": -0.1}, {"same_model_retries": -1},
                    {"idle_timeout": 0}, {"exec_timeout": -5}, {"recovery_budget": "x"}, {"backoff": []},
                    {"backoff": [0]}, {"max_attempts": 1.5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                RecoveryPolicy.from_dict(bad)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.reg = CooldownRegistry(self.clock, 600.0)

    def test_cycle(self):
        self.assertTrue(self.reg.allow("k"))
        self.reg.trip("k")
        self.assertTrue(self.reg.is_open("k"))
        self.assertFalse(self.reg.allow("k"))
        self.assertEqual(self.reg.remaining("k"), 600.0)
        self.assertEqual(self.reg.snapshot()["k"]["state"], "open")
        self.clock.t += 601
        self.assertFalse(self.reg.is_open("k"))
        self.assertEqual(self.reg.snapshot()["k"]["state"], "half_open")
        self.assertTrue(self.reg.allow("k"))
        self.assertFalse(self.reg.allow("k"))
        self.assertFalse(self.reg.allow("k"))
        self.reg.record_success("k")
        self.assertTrue(self.reg.allow("k"))
        self.assertEqual(self.reg.snapshot(), {})

    def test_reopen_doubles_and_caps(self):
        self.reg.trip("k", 1000)
        for want in (2000, 3600, 3600):
            self.clock.t += 5000
            self.assertTrue(self.reg.allow("k"))
            self.reg.record_failure("k")
            self.assertEqual(self.reg.remaining("k"), want)
            self.assertFalse(self.reg.allow("k"))

    def test_custom_seconds(self):
        self.reg.trip("k", 5)
        self.clock.t += 6
        self.assertTrue(self.reg.allow("k"))


def hist(*models, cat=Category.TRANSIENT):
    return [Attempt(i + 1, m, cat, 0.0, 1.0) for i, m in enumerate(models)]


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.reg = CooldownRegistry(self.clock)
        self.policy = RecoveryPolicy()
        self.cands = ["a/m1", "b/m2", "c/m3"]

    def plan(self, models, failure, **kw):
        kw.setdefault("first_failure_at", 0.0)
        kw.setdefault("now", 10.0)
        kw.setdefault("rng", random.Random(0))
        return plan_next(hist(*models), failure, kw.pop("candidates", self.cands), self.policy, self.reg, **kw)

    def f(self, out="boom", **kw):
        return classify_failure(1, out, **kw)

    def test_transient_retry_then_pinned_fallback(self):
        d = self.plan(["a/m1"], self.f())
        self.assertEqual((d.action, d.model, d.attempts_remaining), ("retry", "a/m1", 2))
        d = self.plan(["a/m1", "a/m1"], self.f(), pinned_fallback="c/m3")
        self.assertEqual((d.action, d.model, d.attempts_remaining), ("switch", "c/m3", 1))

    def test_two_fails_then_fallback_success_path(self):
        self.assertEqual(self.plan(["a/m1"], self.f(timeout_kind="idle")).action, "retry")
        d = self.plan(["a/m1", "a/m1"], self.f(timeout_kind="idle"), pinned_fallback="z/fb")
        self.assertEqual(d.model, "z/fb")
        self.reg.record_success("model:z/fb")
        self.assertEqual(self.reg.snapshot(), {})

    def test_rate_limit_trips_only_that_model(self):
        d = self.plan(["a/m1"], self.f("429 Retry-After: 45"))
        self.assertEqual((d.action, d.model), ("switch", "b/m2"))
        self.assertEqual(self.reg.remaining("model:a/m1"), 45.0)
        self.assertFalse(self.reg.is_open("model:b/m2"))

    def test_rate_limit_default_cooldown_and_skips_open_circuit(self):
        self.reg.trip("model:b/m2")
        d = self.plan(["a/m1"], self.f("429"))
        self.assertEqual(d.model, "c/m3")
        self.assertEqual(self.reg.remaining("model:a/m1"), 600.0)

    def test_rate_limit_retry_after_beyond_budget(self):
        d = self.plan(["a/m1"], self.f("429 retry-after: 9999"))
        self.assertEqual((d.action, d.model), ("switch", "b/m2"))
        self.assertGreater(self.reg.remaining("model:a/m1"), 9000)

    def test_rate_limit_single_model_exhausted(self):
        d = self.plan(["a/m1"], self.f("429"), candidates=["a/m1"])
        self.assertEqual(d.action, "exhausted")

    def test_model_unavailable_trips_an_hour(self):
        d = self.plan(["a/m1"], self.f("model not found"))
        self.assertEqual(d.action, "switch")
        self.assertEqual(self.reg.remaining("model:a/m1"), 3600.0)

    def test_global_quota_without_independent_alternative(self):
        d = self.plan(["a/m1"], self.f("free-models-per-day"), candidates=["a/m2", "a/m3"])
        self.assertEqual(d.action, "exhausted")
        self.assertTrue(self.reg.is_open("account:openrouter"))

    def test_global_quota_with_other_provider(self):
        d = self.plan(["a/m1"], self.f("daily limit"), candidates=["a/m2", "b/m3"])
        self.assertEqual((d.action, d.model), ("switch", "b/m3"))

    def test_auth_config_cancel(self):
        self.assertEqual(self.plan(["a/m1"], self.f("401")).action, "fatal")
        self.assertEqual(self.plan(["a/m1"], self.f("invalid config")).action, "fatal")
        d = self.plan(["a/m1"], self.f(cancelled=True))
        self.assertEqual((d.action, d.attempts_remaining), ("cancelled", 3))

    def test_max_attempts_exhausted(self):
        d = self.plan(["a/m1", "a/m1", "b/m2", "b/m2"], self.f())
        self.assertEqual((d.action, d.attempts_remaining), ("exhausted", 0))
        self.assertIn("max attempts", d.reason)

    def test_budget_exhausted(self):
        d = self.plan(["a/m1"], self.f(), now=301.0)
        self.assertEqual(d.action, "exhausted")
        self.assertIn("budget", d.reason)

    def test_retry_delay_beyond_budget_exhausted(self):
        d = self.plan(["a/m1"], self.f(), now=299.0)
        self.assertEqual(d.action, "exhausted")

    def test_switch_delay_zero_when_beyond_budget(self):
        d = self.plan(["a/m1", "a/m1"], self.f(), now=299.0)
        self.assertEqual((d.action, d.delay), ("switch", 0.0))

    def test_delay_within_jitter_bounds(self):
        for n, base in ((1, 3.0), (2, 8.0), (3, 15.0)):
            for seed in range(20):
                models = ["a/m1"] * 1 if n == 1 else ["a/m1", "b/m2", "c/m3"][:n]
                d = self.plan(models, self.f(), rng=random.Random(seed))
                self.assertTrue(base * 0.8 <= d.delay <= base * 1.2, (n, d))

    def test_retry_delay_at_least_retry_after(self):
        d = self.plan(["a/m1"], classify_failure(1, "boom"), rng=random.Random(0))
        self.assertLess(d.delay, 10)
        d = self.plan(["a/m1"], Failure(Category.TRANSIENT, 20.0, ""))
        self.assertGreaterEqual(d.delay, 20.0)

    def test_open_circuit_prevents_same_model_retry(self):
        self.reg.trip("model:a/m1")
        d = self.plan(["a/m1"], self.f())
        self.assertEqual((d.action, d.model), ("switch", "b/m2"))


if __name__ == "__main__":
    unittest.main()
