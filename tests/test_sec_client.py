from __future__ import annotations

import pytest
import requests
import responses

from sec_agent.sec_client import SECClient, SECClientError


@responses.activate
def test_get_success():
    responses.add(responses.GET, "https://example.com/data", json={"ok": True}, status=200)
    client = SECClient(rate_per_second=0)
    resp = client.get("https://example.com/data")
    assert resp.status_code == 200


@responses.activate
def test_get_404_raises_immediately():
    responses.add(responses.GET, "https://example.com/missing", status=404)
    client = SECClient(rate_per_second=0)
    with pytest.raises(SECClientError, match="404"):
        client.get("https://example.com/missing")
    # Only one request sent — no retry on 404
    assert len(responses.calls) == 1


@responses.activate
def test_get_retries_429(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    responses.add(responses.GET, "https://example.com/slow", status=429)
    responses.add(responses.GET, "https://example.com/slow", status=429)
    responses.add(responses.GET, "https://example.com/slow", json={"ok": True}, status=200)
    client = SECClient(rate_per_second=0)
    resp = client.get("https://example.com/slow")
    assert resp.status_code == 200
    assert len(responses.calls) == 3


@responses.activate
def test_get_retries_500(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    responses.add(responses.GET, "https://example.com/err", status=500)
    responses.add(responses.GET, "https://example.com/err", json={"ok": True}, status=200)
    client = SECClient(rate_per_second=0)
    resp = client.get("https://example.com/err")
    assert resp.status_code == 200
    assert len(responses.calls) == 2


@responses.activate
def test_get_exhausts_retries_and_raises(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    # 1 initial + 3 retries = 4 total, all 503
    for _ in range(4):
        responses.add(responses.GET, "https://example.com/down", status=503)
    client = SECClient(rate_per_second=0)
    with pytest.raises(SECClientError, match="503"):
        client.get("https://example.com/down")
    assert len(responses.calls) == 4
