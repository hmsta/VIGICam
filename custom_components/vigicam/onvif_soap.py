"""Shared SOAP 1.2 transport and WS-Security for ONVIF clients."""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from itertools import count
import logging
import os
import time
from urllib.parse import urlsplit
from uuid import uuid4
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import aiohttp
from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

_LOGGER = logging.getLogger(__name__)
_REQUEST_IDS = count(1)

NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "wsa5": "http://www.w3.org/2005/08/addressing",
    "wsa": "http://schemas.xmlsoap.org/ws/2004/08/addressing",
    "tev": "http://www.onvif.org/ver10/events/wsdl",
    "wsnt": "http://docs.oasis-open.org/wsn/b-2",
    "tt": "http://www.onvif.org/ver10/schema",
    "tptz": "http://www.onvif.org/ver20/ptz/wsdl",
    "trt": "http://www.onvif.org/ver10/media/wsdl",
    "tds": "http://www.onvif.org/ver10/device/wsdl",
    "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
    "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd",
}


class OnvifError(Exception):
    """A failed HTTP request or invalid ONVIF response."""


class OnvifFault(OnvifError):
    """A SOAP fault, including nested fault codes for lifecycle decisions."""

    def __init__(self, codes: tuple[str, ...], reason: str) -> None:
        self.codes = codes
        super().__init__(f"SOAP fault {'/'.join(codes)}: {reason[:500]}")


def envelope(
    url: str, action: str, body: str, username: str, password: str,
    reference_parameters: tuple[ET.Element, ...] = (),
) -> str:
    """Build a fresh authenticated request, preserving endpoint reference headers."""
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    nonce = os.urandom(16)
    digest = base64.b64encode(
        hashlib.sha1(nonce + created.encode() + password.encode()).digest()
    ).decode()
    references = []
    for parameter in reference_parameters:
        parameter = deepcopy(parameter)
        parameter.set(f"{{{NS['wsa5']}}}IsReferenceParameter", "true")
        references.append(ET.tostring(parameter, encoding="unicode"))
    namespaces = " ".join(f'xmlns:{key}="{value}"' for key, value in NS.items())
    return (
        f'<s:Envelope {namespaces}><s:Header>'
        '<wsse:Security s:mustUnderstand="1"><wsse:UsernameToken>'
        f'<wsse:Username>{escape(username)}</wsse:Username>'
        '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
        f'{digest}</wsse:Password>'
        '<wsse:Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
        f'{base64.b64encode(nonce).decode()}</wsse:Nonce>'
        f'<wsu:Created>{created}</wsu:Created>'
        '</wsse:UsernameToken></wsse:Security>'
        f'<wsa5:Action s:mustUnderstand="1">{escape(action)}</wsa5:Action>'
        f'<wsa5:To s:mustUnderstand="1">{escape(url)}</wsa5:To>'
        f'<wsa5:MessageID>urn:uuid:{uuid4()}</wsa5:MessageID>'
        f'<wsa5:ReplyTo><wsa5:Address>{NS["wsa5"]}/anonymous</wsa5:Address></wsa5:ReplyTo>'
        f'{"".join(references)}</s:Header><s:Body>{body}</s:Body></s:Envelope>'
    )


def parse_response(text: str, status: int) -> ET.Element:
    """Return the response operation, rejecting HTTP errors and SOAP faults."""
    try:
        root = fromstring(text)
    except (ET.ParseError, DefusedXmlException) as exc:
        raise OnvifError(f"HTTP {status}: invalid SOAP XML") from exc
    if root.tag != f"{{{NS['s']}}}Envelope":
        raise OnvifError(f"HTTP {status}: expected a SOAP 1.2 envelope")
    body = root.find("s:Body", NS)
    if body is None or len(body) != 1:
        raise OnvifError(f"HTTP {status}: missing or ambiguous SOAP body")
    fault = body.find("s:Fault", NS)
    if fault is not None:
        codes = tuple(
            (value.text or "").strip().split(":")[-1]
            for value in fault.findall(".//s:Value", NS)
        )
        reason = fault.findtext("s:Reason/s:Text", default="Unknown fault", namespaces=NS)
        raise OnvifFault(codes, reason)
    if not 200 <= status < 300:
        raise OnvifError(f"ONVIF request returned HTTP {status}")
    return body[0]


def require_response(response: ET.Element, tag: str) -> ET.Element:
    prefix, local = tag.split(":", 1)
    if response.tag != f"{{{NS[prefix]}}}{local}":
        raise OnvifError(f"Expected {tag}, received {response.tag}")
    return response


async def post_soap(
    session: aiohttp.ClientSession, url: str, action: str, request: str, timeout: float,
) -> ET.Element:
    request_id = next(_REQUEST_IDS)
    operation = action.rsplit("/", 1)[-1]
    endpoint = debug_endpoint(url)
    started = time.monotonic()
    context = {"connection": "untraced"}
    status = None
    _LOGGER.debug(
        "ONVIF HTTP start id=%s operation=%s endpoint=%s timeout=%.1fs",
        request_id, operation, endpoint, timeout,
    )
    try:
        async with session.post(
            url,
            data=request.encode(),
            headers={"Content-Type": f'application/soap+xml; charset=utf-8; action="{action}"'},
            timeout=aiohttp.ClientTimeout(total=timeout),
            allow_redirects=False,
            trace_request_ctx=context,
        ) as response:
            status = response.status
            text = await response.text()
            result = parse_response(text, status)
            _LOGGER.debug(
                "ONVIF HTTP done id=%s operation=%s endpoint=%s status=%s elapsed=%.3fs "
                "connection=%s response=%s response_chars=%s server_connection=%s keep_alive=%s",
                request_id, operation, endpoint, status, time.monotonic() - started,
                context["connection"], result.tag.rsplit("}", 1)[-1], len(text),
                response.headers.get("Connection", "-")[:80],
                response.headers.get("Keep-Alive", "-")[:80],
            )
            return result
    except (Exception, asyncio.CancelledError) as exc:
        # Log metadata only: request XML contains UsernameToken credentials, and
        # arbitrary exception strings or response bodies can echo sensitive data.
        _LOGGER.debug(
            "ONVIF HTTP failed id=%s operation=%s endpoint=%s status=%s elapsed=%.3fs "
            "connection=%s error=%s fault_codes=%s",
            request_id, operation, endpoint, status, time.monotonic() - started,
            context["connection"], type(exc).__name__, getattr(exc, "codes", ()),
        )
        raise


def debug_endpoint(url: str) -> str:
    """Identify the service without URL credentials, query parameters or fragments."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or "unknown"
        if ":" in host:
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port is not None else ""
        return f"{parsed.scheme}://{host}{port}{parsed.path[:160]}"
    except ValueError:
        return "invalid-endpoint"


def soap_trace_config() -> aiohttp.TraceConfig:
    """Observe connection acquisition without changing pooling or timeout policy."""
    trace = aiohttp.TraceConfig()

    async def creating(_session, context, _params):
        if context.trace_request_ctx is not None:
            context.trace_request_ctx["connection"] = "connecting"

    async def created(_session, context, _params):
        if context.trace_request_ctx is not None:
            context.trace_request_ctx["connection"] = "new"

    async def reused(_session, context, _params):
        if context.trace_request_ctx is not None:
            context.trace_request_ctx["connection"] = "reused"

    trace.on_connection_create_start.append(creating)
    trace.on_connection_create_end.append(created)
    trace.on_connection_reuseconn.append(reused)
    return trace


async def discover_services(
    session: aiohttp.ClientSession, device_url: str, username: str, password: str,
) -> dict[str, str]:
    """Use camera-advertised endpoints instead of assuming a unified service."""
    action = f"{NS['tds']}/GetCapabilities"
    body = "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>"
    try:
        response = await post_soap(
            session, device_url, action, envelope(device_url, action, body, username, password), 10,
        )
    except OnvifFault as exc:
        if not {"ActionNotSupported", "OptionalActionNotImplemented"}.intersection(exc.codes):
            raise
        # Older VIGI firmware exposes one endpoint but may lack discovery.
        return {name: device_url for name in ("Events", "Media", "PTZ")}
    require_response(response, "tds:GetCapabilitiesResponse")
    return {
        name: address.strip()
        for name in ("Events", "Media", "PTZ")
        if (address := response.findtext(f"tds:Capabilities/tt:{name}/tt:XAddr", namespaces=NS))
    }
