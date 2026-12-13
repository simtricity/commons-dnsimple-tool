"""record-create confirms like every other write; local reads say how fresh they are.

The CLI runs in-process with the API client's `_request` replaced by a stub, and the HTTP
layer itself made to fail, so nothing can reach DNSimple. Credentials are fake.
"""

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import dnsimple_cli
from dnsimple_cli import freshness
from dnsimple_cli.api import DNSimpleAPIError, DNSimpleClient
from dnsimple_cli.storage import Storage, process_api_data


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A synced synthetic state dir, fake credentials and an API that cannot be reached."""
    st = tmp_path / "state"
    monkeypatch.setenv("DNSIMPLE_STATE_DIR", str(st))
    monkeypatch.setenv("DNSIMPLE_ACCOUNT_ID", "1")
    monkeypatch.setenv("DNSIMPLE_ACCESS_TOKEN", "fake-token")
    monkeypatch.delenv("DNSIMPLE_STALE_HOURS", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)

    def no_network(*_args, **_kwargs):
        raise AssertionError("a test reached the HTTP layer")

    monkeypatch.setattr(httpx.Client, "request", no_network)

    domains = [{"name": "example.com", "state": "registered"}]
    zones = {"example.com": {"updated_at": "2026-09-01T00:00:00Z"}}
    records = {"example.com": [{"id": 101, "zone_id": "example.com", "name": "www",
                                "type": "CNAME", "content": "example.org", "ttl": 3600,
                                "priority": None}]}
    doms, meta = process_api_data(domains, zones, records, "1")
    with Storage() as s:
        s.save_domains(doms)
        s.save_metadata(meta)
    return st


class Api:
    """Stands in for `DNSimpleClient._request`: records calls, answers like DNSimple."""

    def __init__(self, error: DNSimpleAPIError | None = None):
        self.calls: list[tuple[str, str, object]] = []
        self.error = error

    def __call__(self, method, path, params=None, json_data=None, max_retries=3):
        del params, max_retries
        self.calls.append((method, path, json_data))
        if self.error:
            raise self.error
        if method == "POST" and path.endswith("/records"):
            return {"data": {"id": 999, **(json_data or {})}}
        if path.endswith("/records"):
            return {"data": [], "pagination": {"total_pages": 1}}
        return {"data": {"updated_at": "2026-12-13T00:00:00Z"}}

    def install(self, monkeypatch):
        """Replace `DNSimpleClient._request` with this stub (as a method, so `self` binds)."""
        monkeypatch.setattr(DNSimpleClient, "_request",
                            lambda _client, *a, **k: self(*a, **k))
        return self

    @property
    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PATCH", "PUT", "DELETE")]


@pytest.fixture
def api(monkeypatch):
    return Api().install(monkeypatch)


def run(capsys, *args):
    with pytest.raises(SystemExit) as ex:
        dnsimple_cli.main(list(args))
    out = capsys.readouterr()
    return ex.value.code, out.out, out.err


def one_json(stdout):
    lines = [line for line in stdout.splitlines() if line.strip()]
    assert len(lines) == 1, f"stdout must be exactly one JSON line, got: {stdout!r}"
    return json.loads(lines[0])


CREATE = ("record-create", "example.com", "TXT", "", "v=spf1 -all", "--ttl", "600")


# --- record-create -----------------------------------------------------------------------


def test_create_declined_writes_nothing(env, api, capsys, monkeypatch):
    monkeypatch.setattr("typer.confirm", lambda *_a, **_k: False)
    code, out, _ = run(capsys, *CREATE)
    assert code == 0
    assert "Record to create" in out and "v=spf1 -all" in out
    assert api.writes == [], "declining must not call the API"


def test_create_json_without_yes_refuses_with_plan(env, api, capsys):
    code, out, _ = run(capsys, *CREATE, "--json")
    assert code == 3
    assert one_json(out) == {
        "ok": False,
        "confirm_required": True,
        "error": "confirmation required: re-run with --yes to apply",
        "plan": {"zone": "example.com", "type": "TXT", "name": "", "content": "v=spf1 -all",
                 "ttl": 600, "priority": None},
    }
    assert api.calls == [], "a refused write makes no API call at all"


def test_create_with_yes_writes_once(env, api, capsys):
    code, out, _ = run(capsys, *CREATE, "--yes", "--json")
    assert code == 0
    assert len(api.writes) == 1
    method, path, body = api.writes[0]
    assert (method, path) == ("POST", "/1/zones/example.com/records")
    assert body is not None and body["content"] == "v=spf1 -all"
    d = one_json(out)
    assert d["ok"] is True and d["record"]["id"] == 999
    assert d["changes"][0]["op"] == "record.create"


def test_create_confirmed_interactively_writes_once(env, api, capsys, monkeypatch):
    monkeypatch.setattr("typer.confirm", lambda *_a, **_k: True)
    code, _, _ = run(capsys, *CREATE)
    assert code == 0 and len(api.writes) == 1


@pytest.mark.parametrize("args", [
    ("record-delete", "example.com", "101"),
    ("record-update", "example.com", "101", "--ttl", "60"),
])
def test_other_record_writes_refuse_under_json(env, capsys, monkeypatch, args):
    stub = Api()
    real = stub.__call__

    def answer(_client, method, path, params=None, json_data=None, max_retries=3):
        if method == "GET" and path.endswith("/records"):
            stub.calls.append((method, path, None))
            return {"data": [{"id": 101, "name": "www", "type": "CNAME",
                              "content": "example.org", "ttl": 3600, "priority": None}],
                    "pagination": {"total_pages": 1}}
        return real(method, path, params, json_data, max_retries)

    monkeypatch.setattr(DNSimpleClient, "_request", answer)
    code, out, _ = run(capsys, *args, "--json")
    d = one_json(out)
    assert code == 3 and d["confirm_required"] is True and d["plan"]["id"] == 101
    assert stub.writes == []


# --- freshness of local reads -------------------------------------------------------------


def test_stale_flag_at_the_threshold(env, monkeypatch):
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setenv("DNSIMPLE_STALE_HOURS", "10")
    under = freshness.local_fields(now - timedelta(hours=9, minutes=59), now)
    at = freshness.local_fields(now - timedelta(hours=10), now)
    assert under["stale"] is False and under["source"] == "local"
    assert at["stale"] is True and at["age_hours"] == 10.0
    assert at["stale_after_hours"] == 10.0


def test_stale_threshold_default_and_bad_values(monkeypatch):
    for raw in ("", "abc", "0", "-5"):
        monkeypatch.setenv("DNSIMPLE_STALE_HOURS", raw)
        assert freshness.stale_hours() == 72.0
    monkeypatch.setenv("DNSIMPLE_STALE_HOURS", "1.5")
    assert freshness.stale_hours() == 1.5


def test_never_synced_is_stale():
    assert freshness.local_fields(None)["stale"] is True


@pytest.mark.parametrize("args", [
    ("domains",), ("domain", "example.com"), ("records", "example.com"), ("services",),
    ("apps",), ("email",), ("health", "example.com"),
])
def test_local_reads_report_source_age_and_stale(env, api, capsys, args):
    code, out, err = run(capsys, *args, "--json")
    assert code == 0, err
    d = one_json(out)
    assert d["ok"] is True and d["source"] == "local"
    assert d["synced_at"].endswith("Z") and isinstance(d["age_hours"], float)
    assert d["stale"] is False and d["last_sync_error"] is None
    assert "Warning" not in err
    assert api.calls == [], "a local read makes no network call"


def test_stale_copy_warns_on_stderr(env, api, capsys):
    with Storage() as s:
        meta = s.get_metadata()
        assert meta is not None
        meta.synced_at = meta.synced_at - timedelta(hours=73)
        s.save_metadata(meta)
    code, out, err = run(capsys, "records", "example.com", "--json")
    assert code == 0
    d = one_json(out)
    assert d["stale"] is True and d["age_hours"] >= 73
    assert "stale after" in err and "dnsimple sync" in err


def test_401_on_sync_is_recorded_and_reported(env, capsys, monkeypatch):
    Api(error=DNSimpleAPIError("HTTP error: 401 - unauthorized", status_code=401)).install(
        monkeypatch)
    code, _, _ = run(capsys, "sync", "--json")
    assert code == 1
    assert freshness.last_sync_attempt() is not None

    code, out, err = run(capsys, "domains", "--json")
    assert code == 0
    d = one_json(out)
    assert d["ok"] is True
    assert d["last_sync_error"]["kind"] == "auth" and d["last_sync_error"]["status"] == 401
    assert "authentication failed (HTTP 401)" in err


def test_successful_sync_clears_the_error(env, capsys, monkeypatch):
    freshness.record_sync_attempt(ok=False, status_code=401)
    freshness.record_sync_attempt(ok=True)
    assert freshness.last_sync_error() is None


def test_no_data_says_why_under_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DNSIMPLE_STATE_DIR", str(tmp_path / "empty"))
    freshness.record_sync_attempt(ok=False, status_code=401)
    code, out, _ = run(capsys, "records", "example.com", "--json")
    d = one_json(out)
    assert code == 1 and d["ok"] is False
    assert d["error"].startswith("No sync data found") and "HTTP 401" in d["error"]
