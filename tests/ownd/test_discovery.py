import asyncio
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import pytest

from ownd import discovery as d

URL = "http://192.0.2.1/device.xml"


def http_session(body, error=None):
    response = Mock()
    response.raise_for_status.side_effect = error
    async def chunks(size):
        for offset in range(0, len(body), size):
            yield body[offset:offset + size]
    response.content.iter_chunked = chunks
    response_context = Mock(__aenter__=AsyncMock(return_value=response), __aexit__=AsyncMock(return_value=False))
    session = Mock(request=Mock(return_value=response_context))
    context = Mock(__aenter__=AsyncMock(return_value=session), __aexit__=AsyncMock(return_value=False))
    return context, session, response_context


@pytest.mark.asyncio
async def test_http_timeout_status_and_resource_cleanup():
    context, session, response = http_session(b"<root><Port>20000</Port></root>")
    with patch.object(d.aiohttp, "ClientSession", return_value=context) as factory:
        assert d._xml_text(await d._fetch_xml(URL), "Port") == "20000"
    assert factory.call_args.kwargs["timeout"].total == 5
    response.__aexit__.assert_awaited_once()
    context.__aexit__.assert_awaited_once()
    assert session.request.call_args.args == ("GET", URL)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"<root>", b"x" * (d.MAX_XML_BYTES + 1), b'<!DOCTYPE root [<!ENTITY x "expanded">]><root>&x;</root>', '<!DOCTYPE root [<!ENTITY x "expanded">]><root>&x;</root>'.encode("utf-16")])
async def test_malformed_or_oversized_xml_closes_http_session(body):
    context, _, response = http_session(body)
    with patch.object(d.aiohttp, "ClientSession", return_value=context):
        with pytest.raises((ValueError, ET.ParseError)):
            await d._fetch_xml(URL)
    response.__aexit__.assert_awaited_once()
    context.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
async def test_http_error_closes_response():
    context, _, response = http_session(b"", aiohttp.ClientError("failed"))
    with patch.object(d.aiohttp, "ClientSession", return_value=context):
        with pytest.raises(aiohttp.ClientError):
            await d._fetch_xml(URL)
    response.__aexit__.assert_awaited_once()
    context.__aexit__.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("body,expected", [("<x><Port>20001</Port></x>", 20001), ('<x xmlns="urn:test"><Port> 20002 </Port></x>', 20002), ("<x/>", 20000), ("<x><Port>0</Port></x>", 20000), ("<x><Port>65536</Port></x>", 20000)])
async def test_soap_port_and_fallback(body, expected):
    with patch.object(d, "_fetch_xml", AsyncMock(return_value=ET.fromstring(body))) as fetch:
        assert await d.get_port(URL) == expected
    assert fetch.call_args.kwargs["method"] == "POST"
    ET.fromstring(fetch.call_args.kwargs["data"])


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [aiohttp.ClientError(), OSError(), TimeoutError(), ET.ParseError()])
async def test_unsupported_soap_uses_default_port(error):
    with patch.object(d, "_fetch_xml", AsyncMock(side_effect=error)):
        assert await d.get_port(URL) == 20000


@pytest.mark.asyncio
async def test_optional_upnp_fields_and_namespace():
    xml = ET.fromstring('<root xmlns="urn:test"><device><modelName>F452</modelName><serialNumber>000350010c37</serialNumber><manufacturerURL /></device></root>')
    with patch.object(d, "_fetch_xml", AsyncMock(return_value=xml)), patch.object(d, "get_port", AsyncMock(return_value=20000)):
        info = await d._get_scpd_details(URL)
    assert info["serialNumber"] == "000350010c37"
    assert info["manufacturerURL"] is None and info["port"] == 20000
    with patch.object(d, "_fetch_xml", AsyncMock(return_value=ET.fromstring("<root/>"))):
        with pytest.raises(ValueError, match="identity"):
            await d._get_scpd_details(URL)


@pytest.mark.asyncio
async def test_discovery_deduplicates_and_isolates_failed_devices():
    loop = asyncio.get_running_loop()
    transport = Mock()
    async def endpoint(factory, **kwargs):
        assert kwargs["local_addr"] == ("0.0.0.0", 0)
        protocol = factory()
        for url in (URL, URL, "http://192.0.2.2/bad.xml"):
            protocol._recvq.put_nowait({"address": "192.0.2.1", "ssdp_location": url, "ssdp_st": "upnp:rootdevice"})
        return transport, protocol
    details = AsyncMock(side_effect=[{"serialNumber": "abc"}, ValueError("bad")])
    with patch.object(loop, "create_datagram_endpoint", endpoint), patch.object(d.asyncio, "sleep", AsyncMock()), patch.object(d, "_get_scpd_details", details):
        results = await d.find_gateways()
    assert len(results) == 1 and results[0]["serialNumber"] == "abc"
    assert details.await_count == 2
    transport.close.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("during_send", [True, False])
async def test_discovery_always_closes_transport(during_send):
    transport = Mock()
    if during_send:
        transport.sendto.side_effect = OSError
    loop = asyncio.get_running_loop()
    with patch.object(loop, "create_datagram_endpoint", AsyncMock(return_value=(transport, Mock()))), patch.object(d.asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises((OSError, asyncio.CancelledError)):
            await d.find_gateways()
    transport.close.assert_called_once()


@pytest.mark.asyncio
async def test_cancelled_http_does_not_fall_back_to_port():
    with patch.object(d, "_fetch_xml", AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises(asyncio.CancelledError):
            await d.get_port(URL)


def test_ssdp_roundtrip():
    request = d.SSDPRequest("M-SEARCH", headers={"MX": "2", "ST": "upnp:rootdevice"})
    decoded = d.SSDPRequest.parse(bytes(request).decode())
    assert decoded.method == "M-SEARCH" and decoded.headers_dictionary["mx"] == "2"
    assert bytes(decoded).endswith(b"\r\n\r\n")


@pytest.mark.parametrize("url", ["file:///config/secrets.yaml", "http://user:pass@192.0.2.1/", "http:///missing", "ftp://192.0.2.1"])
def test_discovery_rejects_non_http_or_credentials(url):
    with pytest.raises(ValueError):
        d._validate_url(url)
