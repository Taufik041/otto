"""Sentry: off unless SENTRY_DSN is set (tests, local runs, a fork without an account), and when on,
it is tagged with the deployed commit and environment, sends no personal data, and reports the
errors the services catch and carry on from."""
import sentry_sdk

from shared import observability


def test_without_a_dsn_sentry_stays_off(monkeypatch):
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: calls.append(kw))
    assert observability.init_sentry("gateway", env={}) is False
    assert calls == []


def test_with_a_dsn_it_is_tagged_with_the_release_and_environment(monkeypatch):
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: calls.append(kw))
    tags = {}
    monkeypatch.setattr(sentry_sdk, "set_tag", lambda k, v: tags.__setitem__(k, v))
    env = {"SENTRY_DSN": "https://key@o1.ingest.sentry.io/1", "OTTO_VERSION": "9d7bde3abcde",
           "OTTO_ENV": "production"}
    assert observability.init_sentry("worker", env=env) is True
    (kw,) = calls
    assert kw["dsn"] == env["SENTRY_DSN"]
    assert kw["release"] == "otto@9d7bde3abcde"
    assert kw["environment"] == "production"
    assert kw["send_default_pii"] is False  # no emails, IPs, cookies or Authorization headers
    assert kw["traces_sample_rate"] == 0.0  # tracing is opt-in: the free plan's quota is small
    assert tags == {"component": "worker"}


def test_the_trace_rate_can_be_raised(monkeypatch):
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: calls.append(kw))
    monkeypatch.setattr(sentry_sdk, "set_tag", lambda k, v: None)
    observability.init_sentry("gateway", env={"SENTRY_DSN": "https://k@o1.ingest.sentry.io/1",
                                              "SENTRY_TRACES_SAMPLE_RATE": "0.05"})
    assert calls[0]["traces_sample_rate"] == 0.05


def test_report_sends_a_caught_error_and_never_raises(monkeypatch):
    sent = []
    monkeypatch.setattr(sentry_sdk, "capture_exception", lambda e: sent.append(e))
    err = RuntimeError("boom")
    observability.report(err)
    assert sent == [err]

    def broken(e):
        raise OSError("sentry is down")

    monkeypatch.setattr(sentry_sdk, "capture_exception", broken)
    observability.report(err)  # reporting is best effort: it must not take the caller down
