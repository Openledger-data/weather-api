"""fetch.download(): retries, fail-closed behaviour and the ETag cache. No real network, no real
backoff: the request and the sleep are injected, so these tests never wait."""

import gzip
import http.client
import json

import fetch
import pytest

URL = fetch.build_url("USW00094728")
GOOD = gzip.compress(b"USW00094728,20261214,TMAX,183,,,1,\n")
TRUNCATED = GOOD[:20]


def _run(monkeypatch, tmp_path, responses, cache_text=None):
    """Run download() with injected request/sleep. Returns (result, etags sent, backoff sleeps, cache)."""
    etags, sleeps = [], []

    def fake_request(url, etag):
        etags.append(etag)
        item = responses[len(etags) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(fetch, "_request", fake_request)
    monkeypatch.setattr(fetch.time, "sleep", lambda seconds: sleeps.append(seconds))
    cache = tmp_path / "cache.json"
    if cache_text is not None:
        fetch._write_atomic(cache, cache_text)
    result = fetch.download(URL, cache, min_interval=0)
    return result, etags, [s for s in sleeps if s], cache


def test_one_retry_then_success(monkeypatch, tmp_path):
    (body, headers), etags, backoffs, cache = _run(
        monkeypatch,
        tmp_path,
        [http.client.IncompleteRead(b"partial"), (200, GOOD, {"ETag": '"new"'})],
    )
    assert body == GOOD and headers["ETag"] == '"new"'
    assert len(etags) == 2 and backoffs == [
        fetch.BACKOFF_S[0]
    ]  # exactly one injected backoff
    assert json.loads(cache.read_text())["etag"] == '"new"'
    assert not (tmp_path / "cache.json.tmp").exists()


@pytest.mark.parametrize("status", [403, 429])
def test_403_429_stops_with_exit_2_and_no_further_request(
    monkeypatch, tmp_path, status
):
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, tmp_path, [(status, b"", {})])
    assert exc.value.code == 2
    assert not (tmp_path / "cache.json").exists()


def test_304_with_cached_body_returns_cache(monkeypatch, tmp_path):
    cached = json.dumps({"etag": '"abc"', "body": GOOD.hex()})
    (body, headers), etags, backoffs, _ = _run(
        monkeypatch, tmp_path, [(304, b"", {})], cached
    )
    assert body == GOOD and etags == ['"abc"'] and backoffs == []
    assert headers["ETag"] == '"abc"'


def test_304_without_cached_body_drops_etag(monkeypatch, tmp_path):
    # a stale ETag is stored without a body: the next attempt must not send it again
    (body, _), etags, _, _ = _run(
        monkeypatch,
        tmp_path,
        [(304, b"", {}), (200, GOOD, {"ETag": '"n"'})],
        json.dumps({"etag": '"stale"'}),
    )
    assert body == GOOD and etags == ['"stale"', None]


def test_truncated_gzip_payload_fails_closed(monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as exc:
        _run(monkeypatch, tmp_path, [(200, TRUNCATED, {})] * (fetch.MAX_RETRIES + 1))
    assert "fetch failed" in str(exc.value)
    assert not (tmp_path / "cache.json").exists()  # nothing partial was cached


def test_connection_reset_is_retryable(monkeypatch, tmp_path):
    (body, _), etags, _, _ = _run(
        monkeypatch, tmp_path, [ConnectionResetError(), (200, GOOD, {})]
    )
    assert body == GOOD and len(etags) == 2
