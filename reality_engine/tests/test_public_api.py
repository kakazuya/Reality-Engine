import json
from datetime import datetime, timedelta, timezone

import pytest

from reality_engine.scripts import public_api as api
from reality_engine.scripts import role_router as rr


@pytest.fixture
def batch(tmp_path):
    source, output = tmp_path / "in.jsonl", tmp_path / "out.jsonl"
    row = dict(id="public-1", kind="public_filing", task="judge",
               text="Compare reported and prior year sales.", max_output_tokens=20)
    api.append(source, row)
    return source, output, dict(ledger=tmp_path / "ledger.jsonl", prior=(tmp_path / "prior.jsonl", tmp_path / "second.jsonl"))


def fake(endpoint, body):
    assert body["model"] == "gpt-6.3-astra"
    if endpoint:
        assert endpoint == "/input_tokens"
        return {"input_tokens": 10}
    assert not body["store"]
    return dict(status="completed", usage=dict(input_tokens=10, output_tokens=4, total_tokens=14),
                output=[dict(type="message", content=[dict(type="output_text", text="verified")])])


def test_resume_and_drift(batch):
    source, output, opts = batch
    assert api.run(source, output, 30, request=fake, **opts) == 14
    assert api.run(source, output, 30, request=None, **opts) == 14
    assert len(list(api.lines(output))) == 1
    source.write_text(source.read_text().replace("sales", "earnings"))
    with pytest.raises(api.Stop, match="changed"):
        api.run(source, output, 30, request=None, **opts)


def test_cap_includes_prior(batch):
    source, output, opts = batch
    api.append(opts["prior"][0], {"at": api.stamp(), "in": 10, "out": 2})
    api.append(opts["prior"][1], {"at": api.stamp(), "in": 5, "out": 2})
    with pytest.raises(api.Stop, match="daily"):
        api.run(source, output, 48, request=fake, **opts)
    assert not output.exists() and not opts["ledger"].exists()
    assert api.run(source, output, 49, request=fake, **opts) == 33


@pytest.mark.parametrize("endpoint", ["/input_tokens", ""])
def test_first_refusal_stops_whole_day(batch, endpoint):
    source, output, opts = batch
    api.append(source, dict(next(api.lines(source)), id="public-2"))
    calls = []

    def refused(path, body):
        calls.append(path)
        if path == endpoint:
            raise api.Stop("HTTP 429")
        return fake(path, body)

    with pytest.raises(api.Stop, match="429"):
        api.run(source, output, request=refused, **opts)
    assert calls == (["/input_tokens"] if endpoint else ["/input_tokens", ""])
    assert not output.exists()
    with pytest.raises(api.Stop):
        api.run(source, output, request=None, **opts)


def test_uncertain_charge_remains_held(batch):
    source, output, opts = batch

    def crash(path, body):
        if path:
            return fake(path, body)
        raise TimeoutError

    with pytest.raises(api.Stop, match="reconcile"):
        api.run(source, output, request=crash, **opts)
    assert api.usage(api.stamp()[:10], **opts)[0] == 30
    with pytest.raises(api.Stop, match="reconcile"):
        api.run(source, output, request=None, **opts)


@pytest.mark.parametrize("change", [dict(kind="internal"), dict(text="password=foo"),
                                    dict(text=" "), dict(max_output_tokens=True)])
def test_bad_rows_make_no_request(batch, change):
    source, output, opts = batch
    source.write_text(json.dumps(dict(next(api.lines(source)), **change)))
    with pytest.raises(api.Stop):
        api.run(source, output, request=None, **opts)


def test_board_activities_and_daily_budget(monkeypatch, tmp_path):
    now = datetime(2026, 12, 23, 6, tzinfo=timezone.utc)
    jobs = {"held": dict(started=now.isoformat(), finished=None, costs={"p/week": 2}),
            "done": dict(started=(now - timedelta(hours=4)).isoformat(),
                         finished=(now - timedelta(hours=2)).isoformat(), costs={"p/short": 4})}
    assert rr.pool_activity(jobs, "p/week", now) == ("0.0", 1)
    assert rr.pool_activity(jobs, "p/short", now) == ("2.0", 1)
    assert rr.pool_activity(jobs, "p/other", now) == ("-", 0)
    monkeypatch.setattr(api, "usage", lambda day: (100, True, None, {}))
    monkeypatch.setattr(api, "AUTH", tmp_path / "unused")
    api.AUTH.touch()
    line = rr.api_board(now)
    assert "left=399900" in line and "wait" in line


def test_refused_job_can_resume_tomorrow(batch, monkeypatch):
    source, output, opts = batch
    monkeypatch.setattr(api, "stamp", lambda: "2026-12-23T23:59:00+05:30")

    def billing(path, body):
        if path:
            return fake(path, body)
        raise api.Stop("HTTP 402")

    with pytest.raises(api.Stop, match="402"):
        api.run(source, output, request=billing, **opts)
    monkeypatch.setattr(api, "stamp", lambda: "2026-12-24T00:01:00+05:30")
    assert api.run(source, output, request=fake, **opts) == 14


def test_no_cap_bypass(batch):
    source, output, opts = batch
    with pytest.raises(api.Stop, match="cap"):
        api.run(source, output, 400_001, request=None, **opts)


def test_only_authorised_date_has_higher_cap():
    assert api.daily_cap("2026-12-22") == api.daily_cap("2026-12-24") == 250_000
    assert api.daily_cap("2026-12-23") == 400_000


def test_board_respects_both_daily_sources_and_reset(tmp_path, monkeypatch):
    now = datetime(2026, 12, 23, 6, tzinfo=timezone.utc)
    led = tmp_path / "common"
    prior = (tmp_path / "first", tmp_path / "second")
    for path, used in zip(prior, [136046, 135479]):
        api.append(path, {"at": "2026-12-23 09:00:00", "in": used, "out": 0})
    usage = api.usage
    monkeypatch.setattr(api, "usage", lambda day: usage(day, led, prior))
    assert "used=271525 left=128475" in rr.api_board(now)
    assert "used=0 left=250000" in rr.api_board(now + timedelta(days=1))


def test_options_count_identical_and_resume_protected(batch):
    source, output, opts = batch
    options = {"criterion": "Compare sales.", "schema": {"type": "object", "properties": {},
                                                         "additionalProperties": False}}
    calls = []

    def structured(path, body):
        calls.append(body)
        reply = fake(path, body)
        if not path:
            reply["output"][0]["content"][0]["text"] = "{}"
        return reply

    assert api.run(source, output, options=options, request=structured, **opts) == 14
    assert calls[0]["instructions"] == options["criterion"]
    assert calls[0]["text"]["format"]["schema"] == options["schema"]
    assert all(calls[1][key] == value for key, value in calls[0].items())
    with pytest.raises(api.Stop, match="changed"):
        api.run(source, output, request=None, **opts)


def test_eight_simultaneous_holds(batch):
    import threading
    source, output, opts = batch
    row = next(api.lines(source))
    for i in range(2, 10):
        api.append(source, dict(row, id=f"public-{i}"))
    barrier = threading.Barrier(8, timeout=5)
    holds = []

    def concurrent(path, body):
        if not path and not holds:
            barrier.wait()
            holds.append(api.usage(api.stamp()[:10], **opts)[0])
            barrier.wait()
        return fake(path, body)

    assert api.run(source, output, cap=240, workers=8, request=concurrent, **opts) == 126
    assert holds == [240] * 8
    assert len(list(api.lines(output))) == 9
    with pytest.raises(api.Stop, match="options"):
        api.run(source, output, workers=9, **opts)


def test_timeout_does_not_starve_following_jobs(batch, capsys):
    source, output, opts = batch
    api.append(source, dict(next(api.lines(source)), id="ok", text="Second public filing"))

    def sometimes(path, body):
        if not path and body["input"].startswith("Compare"):
            raise TimeoutError
        return fake(path, body)

    with pytest.raises(api.Stop, match="reconcile"):
        api.run(source, output, request=sometimes, **opts)
    assert "public-1" in capsys.readouterr().err
    assert [r["id"] for r in api.lines(output)] == ["ok"]
    assert api.usage(api.stamp()[:10], **opts)[:2] == (44, False)
    api.append(source, dict(next(api.lines(source)), id="third"))
    with pytest.raises(api.Stop, match="reconcile"):
        api.run(source, output, request=fake, **opts)
    assert [r["id"] for r in api.lines(output)] == ["ok", "third"]


def test_parallel_refusal_drains_started_calls_and_blocks_new_work(batch):
    import threading
    source, output, opts = batch
    row = next(api.lines(source))
    api.append(source, dict(row, id="second", text="second"))
    api.append(source, dict(row, id="third", text="third"))
    started = threading.Barrier(2, timeout=5)

    def refuse(path, body):
        assert body["input"] != "third"
        if not path:
            started.wait()
            if body["input"] == "second":
                raise api.Stop("HTTP 401")
        return fake(path, body)

    with pytest.raises(api.Stop, match="401"):
        api.run(source, output, workers=2, request=refuse, **opts)
    assert [r["id"] for r in api.lines(output)] == ["public-1"]
    assert api.usage(api.stamp()[:10], **opts)[:2] == (14, True)


def test_one_bad_response_does_not_block_others(batch):
    source, output, opts = batch
    api.append(source, dict(next(api.lines(source)), id="ok", text="ok"))

    def broken(path, body):
        if not path and body["input"] != "ok":
            raise ValueError("bad request")
        return fake(path, body)

    with pytest.raises(api.Stop, match="reconcile"):
        api.run(source, output, workers=2, request=broken, **opts)
    assert api.usage(api.stamp()[:10], **opts)[:2] == (44, False)
    assert [r["id"] for r in api.lines(output)] == ["ok"]


@pytest.mark.parametrize("error", ["IncompleteRead", "BadStatusLine"])
def test_connection_break_is_local(batch, capsys, error):
    import http.client
    source, output, opts = batch
    api.append(source, dict(next(api.lines(source)), id="ok", text="ok"))

    def broken(path, body):
        if not path and body["input"] != "ok":
            raise getattr(http.client, error)(b"bad")
        return fake(path, body)

    with pytest.raises(api.Stop, match="reconcile"):
        api.run(source, output, request=broken, **opts)
    assert "public-1" in capsys.readouterr().err
    assert [x["id"] for x in api.lines(output)] == ["ok"]


def test_public_risk_terms_and_real_secret_shape(batch):
    row = next(api.lines(batch[0]))
    api.prepare(dict(row, text="risk-weighted-assets Risk-Management-Committee risk-adjusted-return"), {})
    with pytest.raises(api.Stop):
        api.prepare(dict(row, text="sk-" + "a"*20), {})


def test_preflight_reports_all_before_work(batch, capsys):
    source, output, opts = batch
    row = next(api.lines(source))
    with source.open("a") as f:
        f.write("\n{broken\n")
    api.append(source, dict(row, id="bad-four", text=" "))
    api.append(source, dict(row, id="ok"))

    def inspect(path, body):
        if not output.exists() and path:
            report = capsys.readouterr().err
            assert "bad-four" in report and "3" in report and "4" in report
        return fake(path, body)

    with pytest.raises(api.Stop, match="invalid"):
        api.run(source, output, request=inspect, **opts)
    assert [x["id"] for x in api.lines(output)] == ["public-1", "ok"]


def test_overrun_charged_and_blocks_over_cap(batch):
    source, output, opts = batch
    api.append(source, dict(next(api.lines(source)), id="other"))

    def over(path, body):
        data = fake(path, body)
        if not path:
            data["usage"].update(input_tokens=56, total_tokens=60)
        return data

    with pytest.raises(api.Stop):
        api.run(source, output, 50, request=over, **opts)
    assert api.usage(api.stamp()[:10], **opts)[0] == 60
    assert [x["text"] for x in api.lines(output)] == ["verified"]


@pytest.fixture
def transport(batch, monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    auth = batch[0].parent / "fake.json"
    auth.write_text(json.dumps({"OPENAI_API_KEY": "dummy-value\n"}))
    monkeypatch.setattr(api, "AUTH", auth)
    monkeypatch.setattr(api, "owner_held", lambda: False)  # fake transport, nothing leaves
    calls, replies = [], []

    class Mock:
        def open(self, req, timeout):
            calls.append((req.get_header("Authorization"), timeout))
            item = replies.pop(0)
            if isinstance(item, tuple):
                status, code = item
                payload = json.dumps({"error": {"code": code}}).encode()
                raise HTTPError("mock", status, "mock", {"Retry-After": "2"}, BytesIO(payload))
            if isinstance(item, Exception):
                raise item
            return BytesIO(json.dumps(item).encode())

    monkeypatch.setattr(api, "build_opener", lambda *args: Mock())
    batch[2]["request"] = api.post
    return calls, replies


def test_schema_failure_stops_count_without_hold(batch, transport):
    source, output, opts = batch
    calls, replies = transport
    api.append(source, dict(next(api.lines(source)), id="other"))
    replies.extend([(400, "invalid_json_schema")]*2)
    with pytest.raises(api.Stop, match="400.*invalid_json_schema"):
        api.run(source, output, options={"schema": {"type": "object"}}, **opts)
    assert len(calls) == 1 and not opts["ledger"].exists()


def test_credentials_sanitised_and_timeout_scales(transport):
    calls, replies = transport
    replies.extend([{}, {}, ValueError("dummy-value")])
    for limit in (16, 16384):
        api.post("", {"max_output_tokens": limit})
    assert calls[0][0] == "Bearer dummy-value"
    assert calls[1][1] > calls[0][1]
    with pytest.raises(ValueError) as exc:
        api.post("", {})
    assert "dummy-value" not in str(exc.value)


def test_minute_limit_retry_then_stop_batch(batch, transport, monkeypatch):
    source, output, opts = batch
    calls, replies = transport
    api.append(source, dict(next(api.lines(source)), id="next"))
    replies.extend([{"input_tokens": 10}] + [(429, "rate_limit_exceeded")]*3 +
                   [{"input_tokens": 10}, fake("", {"model": api.MODEL, "store": False})])
    sleeps = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    with pytest.raises(api.Stop):
        api.run(source, output, **opts)
    assert sleeps == [2, 2] and len(calls) == 4
    assert not output.exists()
    assert not api.usage(api.stamp()[:10], **{k:v for k,v in opts.items() if k != "request"})[1]


@pytest.mark.parametrize("tokens", [None, 18])
def test_200_refusal_keeps_charge(batch, transport, tokens):
    source, output, opts = batch
    _, replies = transport
    result = {"error": {"code": "insufficient_quota"}}
    if tokens:
        result["usage"] = {"total_tokens": tokens}
    replies.extend([{"input_tokens": 10}, result])
    with pytest.raises(api.Stop):
        api.run(source, output, **opts)
    used, blocked, *_ = api.usage(api.stamp()[:10], opts["ledger"], opts["prior"])
    assert blocked and used == (tokens or 30)


def test_settle_full_preserves_original_day(batch):
    _, _, opts = batch
    ledger = opts["ledger"]
    api.append(ledger, dict(id="old", at="2026-12-22T23:59:00+05:30", tokens=30, state="pending"))
    assert api.holds(ledger) == {"old": 30}
    api.holds(ledger, "old")
    assert api.holds(ledger) == {}
    assert api.usage("2026-12-22", **opts)[0] == 30
    with pytest.raises(api.Stop):
        api.holds(ledger, "old")


def test_report_survives_bad_line_after_timeout(batch, capsys):
    source, output, opts = batch
    with source.open("a") as f:
        f.write("null\n")

    def timeout(path, body):
        if path:
            return fake(path, body)
        raise TimeoutError

    with pytest.raises(api.Stop):
        api.run(source, output, request=timeout, **opts)
    message = capsys.readouterr().err
    assert "public-1" in message and "timeout" in message and "2" in message


def test_rate_limit_then_success_and_quota_no_retry(batch, transport, monkeypatch):
    source, output, opts = batch
    calls, replies = transport
    api.append(source, dict(next(api.lines(source)), id="quota"))
    replies.extend([(429, "rate_limit_exceeded"), {"input_tokens": 10},
                    fake("", {"model": api.MODEL, "store": False}), (429, "insufficient_quota")])
    sleeps = []
    monkeypatch.setattr("time.sleep", sleeps.append)
    with pytest.raises(api.Stop, match="429"):
        api.run(source, output, **opts)
    assert sleeps == [2] and len(calls) == 4
    assert [row["id"] for row in api.lines(output)] == ["public-1"]
    assert api.usage(api.stamp()[:10], opts["ledger"], opts["prior"])[:2] == (14, True)


def test_content_refusal_does_not_block_next_job(batch):
    source, output, opts = batch
    api.append(source, dict(next(api.lines(source)), id="second", text="ok"))

    def content(path, body):
        if not path and body["input"] != "ok":
            return {"output": [{"type": "message", "content": [{"type": "refusal"}]}],
                    "usage": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}}
        return fake(path, body)

    with pytest.raises(api.Stop, match="unresolved"):
        api.run(source, output, request=content, **opts)
    assert api.usage(api.stamp()[:10], **opts)[:2] == (27, False)
    assert [row["id"] for row in api.lines(output)] == ["second"]


def test_no_ledger_reconciliation_for_rejected_count(batch, transport, capsys):
    source, output, opts = batch
    _, replies = transport
    replies.append((400, "invalid_request_error"))
    with pytest.raises(api.Stop, match="unresolved"):
        api.run(source, output, **opts)
    assert "400 invalid_request_error" in capsys.readouterr().err
    assert not opts["ledger"].exists()


@pytest.mark.parametrize("status", [429, 400])
def test_hundred_rejections_release_and_resume(batch, monkeypatch, status):
    source, output, opts = batch
    row = dict(next(api.lines(source)), max_output_tokens=2990)
    source.write_text("".join(json.dumps(dict(row, id=str(i))) + "\n" for i in range(100)))
    calls = []
    monkeypatch.setattr("time.sleep", lambda _: None)

    def reject(path, body):
        if path:
            return {"input_tokens": 10}
        calls.append(body)
        if status == 429:
            raise api.RequestError(status, "rate_limit_exceeded", 1)
        raise api.RequestError(status, "invalid_json_schema")

    options = {"schema": {"type": "object"}} if status == 400 else {}
    with pytest.raises(api.Stop, match="batch stopped"):
        api.run(source, output, 250000, options=options, request=reject, **opts)
    assert len(calls) == (3 if status == 429 else 1)
    assert api.usage(api.stamp()[:10], **opts)[:2] == (0, False)
    assert not api.holds(opts["ledger"])

    def success(path, body):
        result = fake(path, body)
        if not path:
            result["output"][0]["content"][0]["text"] = "{}"
        return result

    assert api.run(source, output, 250000, options=options, request=success, **opts) == 1400
    assert len(list(api.lines(output))) == 100


@pytest.mark.parametrize("status,held", [(400, 0), (404, 0), (503, 30)])
def test_generation_rejection_accounting(batch, status, held):
    source, output, opts = batch

    def reject(path, body):
        if path:
            return {"input_tokens": 10}
        raise api.RequestError(status, "invalid_request")

    with pytest.raises(api.Stop):
        api.run(source, output, request=reject, **opts)
    used, blocked, _, states = api.usage(api.stamp()[:10], **opts)
    assert used == held and not blocked
    assert states["public-1"]["state"] == ("pending" if held else "released")


def test_never_sent_on_rollover(batch, monkeypatch):
    source, output, opts = batch
    append = api.append
    monkeypatch.setattr(api, "stamp", lambda: "2026-12-23T23:59:59+05:30")

    def rollover(path, data):
        append(path, data)
        if data["state"] == "pending":
            monkeypatch.setattr(api, "stamp", lambda: "2026-12-24T00:00:00+05:30")

    monkeypatch.setattr(api, "append", rollover)
    with pytest.raises(api.Stop):
        api.run(source, output, request=fake, **opts)
    assert api.usage("2026-12-23", **opts)[:2] == (0, False)
    assert not api.holds(opts["ledger"])


@pytest.mark.parametrize("value", ["121", "86400", "9"*5000], ids=["over", "day", "huge"])
def test_long_delay_no_sleep(batch, monkeypatch, value):
    source, output, opts = batch
    monkeypatch.setattr("time.sleep", lambda _: pytest.fail("unexpected sleep"))

    def reject(path, body):
        if path:
            return {"input_tokens": 10}
        raise api.RequestError(429, "rate_limit_exceeded", api.retry_delay(value))

    with pytest.raises(api.Stop, match="batch stopped"):
        api.run(source, output, request=reject, **opts)
    assert not api.holds(opts["ledger"])
    assert api.retry_delay("bad date") == 1


@pytest.mark.parametrize("quota", [True, False])
def test_partial_refusal_keeps_full_hold(batch, quota):
    source, output, opts = batch

    def refuse(path, body):
        if path:
            return {"input_tokens": 10}
        return {"usage": {"input_tokens": 10},
                "error": {"code": "insufficient_quota" if quota else "content_filter"}}

    with pytest.raises(api.Stop):
        api.run(source, output, request=refuse, **opts)
    assert api.usage(api.stamp()[:10], **opts)[:2] == (30, quota)


def test_parallel_exhaustion_preserves_completed_peer(batch, monkeypatch):
    import threading
    source, output, opts = batch
    row = next(api.lines(source))
    api.append(source, dict(row, id="second", text="second"))
    api.append(source, dict(row, id="third", text="third"))
    barrier = threading.Barrier(2, timeout=5)
    attempts = []
    monkeypatch.setattr("time.sleep", lambda _: None)

    def limited(path, body):
        assert body["input"] != "third"
        if not path:
            if body["input"] == "second":
                barrier.wait()
            else:
                if not attempts:
                    barrier.wait()
                attempts.append(1)
                raise api.RequestError(429, "rate_limit_exceeded", 1)
        return fake(path, body)

    with pytest.raises(api.Stop, match="batch stopped"):
        api.run(source, output, workers=2, request=limited, **opts)
    assert len(attempts) == 3
    assert [r["id"] for r in api.lines(output)] == ["second"]
    assert api.usage(api.stamp()[:10], **opts)[:2] == (14, False)
    assert api.run(source, output, request=fake, **opts) == 42


def test_boundary_delay_accepted(batch, monkeypatch):
    source, output, opts = batch
    delays = []
    monkeypatch.setattr("time.sleep", delays.append)

    def limited(path, body):
        if not path and not delays:
            raise api.RequestError(429, "rate_limit_exceeded", api.retry_delay("120"))
        return fake(path, body)

    assert api.run(source, output, request=limited, **opts) == 14
    assert delays == [120]


def test_the_hold_stops_python_callers_before_any_ledger_or_network(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "owner_held", lambda: True)
    monkeypatch.setattr(api, "AUTH", tmp_path / "absent.json")
    ledger = tmp_path / "ledger.jsonl"
    with pytest.raises(api.Stop, match="owner ruling"):
        api.post("", {})
    with pytest.raises(api.Stop, match="owner ruling"):
        api.run(tmp_path / "in.jsonl", tmp_path / "out.jsonl", ledger=ledger)
    assert not ledger.exists()
