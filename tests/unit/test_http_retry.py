"""Unit tests for src/lib/_http.py retry helper."""

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.lib._http import SourceBlocked, describe_error, retry_request


def _make_response(status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, request=httpx.Request("GET", "http://test"))


class TestRetryRequest:
    """Tests for retry_request()."""

    @pytest.mark.asyncio
    async def test_success_first_attempt(self):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_make_response(200))

        resp = await retry_request(client, "GET", "http://test/ok")
        assert resp.status_code == 200
        assert client.get.call_count == 1

    @pytest.mark.asyncio
    async def test_retry_on_500(self):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=[
            _make_response(503),
            _make_response(200),
        ])

        with patch("src.lib._http.asyncio.sleep", new_callable=AsyncMock):
            resp = await retry_request(client, "GET", "http://test/retry", backoff_base=0.01)
        assert resp.status_code == 200
        assert client.get.call_count == 2

    @pytest.mark.asyncio
    async def test_no_retry_on_4xx(self):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_make_response(404))

        with pytest.raises(httpx.HTTPStatusError):
            await retry_request(client, "GET", "http://test/404")
        assert client.get.call_count == 1

    @pytest.mark.asyncio
    async def test_retry_on_transport_error(self):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=[
            httpx.ConnectError("connection refused"),
            _make_response(200),
        ])

        with patch("src.lib._http.asyncio.sleep", new_callable=AsyncMock):
            resp = await retry_request(client, "GET", "http://test/conn", backoff_base=0.01)
        assert resp.status_code == 200
        assert client.get.call_count == 2

    @pytest.mark.asyncio
    async def test_all_retries_exhausted(self):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=httpx.ConnectError("connection refused"))

        with patch("src.lib._http.asyncio.sleep", new_callable=AsyncMock):
            with pytest.raises(httpx.ConnectError):
                await retry_request(
                    client, "GET", "http://test/fail",
                    max_retries=2, backoff_base=0.01,
                )
        assert client.get.call_count == 3

    @pytest.mark.asyncio
    async def test_passes_kwargs_to_request(self):
        client = AsyncMock()
        client.post = AsyncMock(return_value=_make_response(200))

        await retry_request(
            client, "POST", "http://test/post",
            data={"key": "value"}, params={"q": "test"},
        )
        client.post.assert_called_once_with(
            "http://test/post",
            data={"key": "value"}, params={"q": "test"},
        )

    @pytest.mark.asyncio
    async def test_exponential_backoff_timing(self):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=[
            httpx.ConnectError("fail"),
            httpx.ConnectError("fail"),
            _make_response(200),
        ])

        sleep_calls = []
        async def mock_sleep(duration):
            sleep_calls.append(duration)

        with patch("src.lib._http.asyncio.sleep", side_effect=mock_sleep):
            await retry_request(
                client, "GET", "http://test/backoff",
                max_retries=2, backoff_base=1.0,
            )
        assert sleep_calls == [1.0, 2.0]


# The page www.consob.it served to the published server on 2027-01-01 (HTTP 200), shortened.
_BOT_WALL = """<html><head><title>Radware Captcha Page</title></head><body>
<h1>We apologize for the inconvenience...</h1>
<p>...but your activity and behavior on this site made us think that <b>you are</b> a bot.</p>
<p>Incident ID:</p><p>Please solve this CAPTCHA to request unblock to the website</p></body></html>"""


def _html(text: str, url: str = "http://test/", status: int = 200) -> httpx.Response:
    return httpx.Response(status, html=text, request=httpx.Request("GET", url))


class TestBotWall:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("response", [
        _html(_BOT_WALL),
        _html(_BOT_WALL, status=403),
        _html("<html></html>", url="https://validate.perfdrive.com/abc"),
    ])
    async def test_raises_once_and_is_not_a_consulted_source(self, response):
        client = AsyncMock()
        client.get = AsyncMock(return_value=response)
        with patch("src.lib._http.note_source") as note, pytest.raises(SourceBlocked, match="CAPTCHA"):
            await retry_request(client, "GET", "http://test/", dataset="consob")
        assert client.get.call_count == 1
        note.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("response", [
        _html("<p>La Corte esamina un bot che ordina merci online.</p>"),
        _html("<p>" + "testo " * 30_000 + "made us think that you are a bot</p>"),
        httpx.Response(200, content=b"%PDF-1.7 made us think that you are a bot",
                       request=httpx.Request("GET", "http://test/")),
    ])
    async def test_ordinary_documents_pass(self, response):
        client = AsyncMock()
        client.get = AsyncMock(return_value=response)
        assert await retry_request(client, "GET", "http://test/") is response


class TestTotalTimeout:
    @pytest.mark.asyncio
    async def test_bounds_attempts_and_pauses_together(self):
        async def slow(url, **kwargs):
            await asyncio.sleep(5)

        client = AsyncMock()
        client.get = slow
        with pytest.raises(httpx.ReadTimeout, match="0.05 secondi"):
            await retry_request(client, "GET", "http://test/", total_timeout=0.05)

    @pytest.mark.asyncio
    async def test_answer_in_time_is_returned(self):
        client = AsyncMock()
        client.get = AsyncMock(return_value=_make_response(200))
        resp = await retry_request(client, "GET", "http://test/", total_timeout=5)
        assert resp.status_code == 200


def test_describe_error_never_empty():
    # str() of an httpx timeout is "": the tools printed "cgue non raggiungibile." and no reason.
    assert "non ha risposto in tempo" in describe_error(httpx.ReadTimeout(""))
    assert describe_error(ValueError()) == "ValueError"
    assert describe_error(ValueError("motivo")) == "motivo"


@pytest.mark.asyncio
async def test_source_is_noted_also_under_a_total_timeout():
    # Before Python 3.12 asyncio.wait_for runs the call in a task of its own: the note must
    # still reach the answer being built, or "fonti_consultate" loses the source.
    from src.lib import _sources
    client = AsyncMock()
    client.get = AsyncMock(return_value=_make_response(200))
    with _sources.recording() as consulted:
        await retry_request(client, "GET", "http://test/", dataset="cgue", total_timeout=5)
    assert {dataset for dataset, _ in consulted} == {"cgue"}
