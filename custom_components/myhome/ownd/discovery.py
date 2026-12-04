""" OWNd mechanism for discovering gateways on local network """

import asyncio
import email.parser
import socket
import logging
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

import aiohttp

_LOGGER = logging.getLogger(__name__)
HTTP_TIMEOUT = 5
MAX_XML_BYTES = 1024 * 1024


class SSDPMessage:
    """Simplified HTTP message to serve as a SSDP message."""

    def __init__(self, version="HTTP/1.1", headers=None):
        if headers is None:
            headers = []
        elif isinstance(headers, dict):
            headers = headers.items()

        self.version = version
        self.headers = list(headers)
        self.headers_dictionary = {}
        for header in self.headers:
            self.headers_dictionary.setdefault(header[0].lower(), header[1])

    @classmethod
    def parse(cls, msg):
        """
        Parse message a string into a :class:`SSDPMessage` instance.
        Args:
            msg (str): Message string.
        Returns:
            SSDPMessage: Message parsed from string.
        """
        raise NotImplementedError()

    @classmethod
    def parse_headers(cls, msg):
        """
        Parse HTTP headers.
        Args:
            msg (str): HTTP message.
        Returns:
            (List[Tuple[str, str]]): List of header tuples.
        """
        return list(email.parser.Parser().parsestr(msg).items())

    def __str__(self):
        """Return full HTTP message."""
        raise NotImplementedError()

    def __bytes__(self):
        """Return full HTTP message as bytes."""
        _bytes = self.__str__().encode().replace(b"\n", b"\r\n")
        _bytes = _bytes + b"\r\n\r\n"
        return _bytes


class SSDPResponse(SSDPMessage):
    """Simple Service Discovery Protocol (SSDP) response."""

    def __init__(self, status_code, reason, **kwargs):
        self.status_code = int(status_code)
        self.reason = reason
        super().__init__(**kwargs)

    @classmethod
    def parse(cls, msg):
        """Parse message string to response object."""
        lines = msg.splitlines()
        version, status_code, reason = lines[0].split(maxsplit=2)
        headers = cls.parse_headers("\r\n".join(lines[1:]))
        return cls(
            version=version, status_code=status_code, reason=reason, headers=headers
        )

    def __str__(self):
        """Return complete SSDP response."""
        lines = list()
        lines.append(" ".join([self.version, str(self.status_code), self.reason]))
        for header in self.headers:
            lines.append("%s: %s" % header)
        return "\n".join(lines)


class SSDPRequest(SSDPMessage):
    """Simple Service Discovery Protocol (SSDP) request."""

    def __init__(self, method, uri="*", version="HTTP/1.1", headers=None):
        self.method = method
        self.uri = uri
        super().__init__(version=version, headers=headers)

    @classmethod
    def parse(cls, msg):
        """Parse message string to request object."""
        lines = msg.splitlines()
        method, uri, version = lines[0].split()
        headers = cls.parse_headers("\r\n".join(lines[1:]))
        return cls(version=version, uri=uri, method=method, headers=headers)

    def __str__(self):
        """Return complete SSDP request."""
        lines = list()
        lines.append(" ".join([self.method, self.uri, self.version]))
        for header in self.headers:
            lines.append("%s: %s" % header)
        return "\n".join(lines)


class SimpleServiceDiscoveryProtocol(asyncio.DatagramProtocol):
    """
    Simple Service Discovery Protocol (SSDP).
    SSDP is part of UPnP protocol stack. For more information see:
    https://en.wikipedia.org/wiki/Simple_Service_Discovery_Protocol
    """

    def __init__(self, recvq, excq):
        """
        @param recvq    - asyncio.Queue for new datagrams
        @param excq     - asyncio.Queue for exceptions
        """
        self._recvq = recvq
        self._excq = excq

        # Transports are connected at the time a connection is made.
        self._transport = None

    def connection_made(self, transport):
        self._transport = transport

    def datagram_received(self, data, addr):
        try:
            if len(data) > 8192:
                return
            data = data.decode("ascii")
            if not data.startswith("HTTP/"):
                return
            response = SSDPResponse.parse(data)
            headers = response.headers_dictionary
            if response.status_code != 200 or not headers.get("usn", "").lower().startswith((
                "uuid:pnp-webserver-", "uuid:pnp-scheduler-", "uuid:pnp-scheduler201-",
                "uuid:pnp-touchscreen-", "uuid:pnp-myhomeserver1-",
                "uuid:upnp-basic gateway-", "uuid:upnp-ipscenariomodule-",
            )):
                return
            location = headers["location"]
            _validate_url(location)
            self._recvq.put_nowait({"address": addr[0], "ssdp_location": location, "ssdp_st": headers["st"]})
        except (UnicodeError, ValueError, IndexError, KeyError, asyncio.QueueFull):
            # One malformed or duplicate datagram must not abort discovery.
            return

    def error_received(self, exc):
        try:
            self._excq.put_nowait(exc)
        except asyncio.QueueFull:
            pass

    def connection_lost(self, exc):
        if exc is not None:
            self.error_received(exc)
        self._transport = None


def _validate_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Invalid UPnP URL")
    return parsed


def _get_soap_body(namespace: str, action: str) -> str:
    return (
        '<?xml version="1.0"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/" '
        'soap:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        f'<soap:Body><m:{action} xmlns:m="{namespace}" /></soap:Body></soap:Envelope>'
    )


async def _fetch_xml(url, *, method="GET", data=None, headers=None):
    _validate_url(url)
    timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.request(method, url, data=data, headers=headers) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > MAX_XML_BYTES:
                    raise ValueError("UPnP response exceeds size limit")
    # UPnP does not need DTDs or entity declarations. Reject them before parsing.
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("UPnP XML declarations are not supported")
    return ET.fromstring(body, parser=ET.XMLParser(target=_NoDoctypeTreeBuilder()))


class _NoDoctypeTreeBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        """Reject DTDs even when XML arrives in UTF-16 or another encoding."""
        raise ValueError("UPnP DTDs are not supported")


def _xml_text(root, name):
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] == name:
            return element.text.strip() if element.text else None
    return None


async def get_port(scpd_location: str) -> int:
    parsed = _validate_url(scpd_location)
    namespace = "urn:schemas-bticino-it:service:openserver:1"
    action = "getopenserverPort"
    try:
        root = await _fetch_xml(
            f"{parsed.scheme}://{parsed.netloc}/upnp/pwdControl",
            method="POST", data=_get_soap_body(namespace, action),
            headers={"SOAPAction": f'"{namespace}#{action}"', "Content-Type": "text/xml"},
        )
        port = int(_xml_text(root, "Port") or "")
        if not 1 <= port <= 65535:
            raise ValueError("Invalid OpenWebNet port")
        return port
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError, ET.ParseError):
        # Older gateways do not expose this SOAP action; OpenWebNet defaults to 20000.
        return 20000


async def _get_scpd_details(scpd_location: str) -> dict:
    root = await _fetch_xml(scpd_location)
    details = {name: _xml_text(root, name) for name in (
        "deviceType", "friendlyName", "manufacturer", "manufacturerURL", "modelName",
        "modelNumber", "serialNumber", "UDN",
    )}
    if not details["serialNumber"] or not details["modelName"]:
        raise ValueError("UPnP description lacks gateway identity")
    details["port"] = await get_port(scpd_location)
    return details


async def find_gateways() -> list:
    loop = asyncio.get_running_loop()
    recvq = asyncio.Queue(maxsize=128)
    excq = asyncio.Queue(maxsize=8)
    request = bytes(SSDPRequest("M-SEARCH", headers={
        "MX": "2", "ST": "upnp:rootdevice", "MAN": '"ssdp:discover"',
        "HOST": "239.255.255.250:1900", "Content-Length": "0",
    }))
    transport, _ = await loop.create_datagram_endpoint(
        lambda: SimpleServiceDiscoveryProtocol(recvq, excq),
        family=socket.AF_INET, local_addr=("0.0.0.0", 0),
    )
    try:
        transport.sendto(request, ("239.255.255.250", 1900))
        await asyncio.sleep(2)
    finally:
        transport.close()
    if not excq.empty() and recvq.empty():
        raise excq.get_nowait()
    gateways = []
    seen = set()
    while not recvq.empty():
        info = recvq.get_nowait()
        key = (info["address"], info["ssdp_location"])
        if key in seen:
            continue
        seen.add(key)
        try:
            info.update(await _get_scpd_details(info["ssdp_location"]))
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError, ET.ParseError):
            _LOGGER.debug("Ignoring unavailable or malformed UPnP description")
            continue
        gateways.append(info)
    return gateways


async def get_gateway(address: str) -> dict | None:
    return next((gateway for gateway in await find_gateways() if gateway["address"] == address), None)
