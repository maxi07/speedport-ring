"""Small asynchronous, audio-free SIP/UDP ring monitor."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import re
import socket
import string
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .const import (
    CALL_TIMEOUT,
    CONF_AUTH_USERNAME,
    CONF_LISTEN_PORT,
    CONF_PASSWORD,
    CONF_REGISTRAR,
    CONF_REGISTRAR_PORT,
    CONF_USERNAME,
    REGISTER_EXPIRES,
    REGISTER_RETRY,
)

_LOGGER = logging.getLogger(__name__)


class RegistrationRejected(OSError):
    """Authenticated REGISTER was refused; avoid repeated login attempts."""


def _token(length: int = 16) -> str:
    return "".join(random.SystemRandom().choices(string.hexdigits.lower(), k=length))


def _canonical_header(name: str) -> str:
    compact = {
        "i": "Call-ID",
        "f": "From",
        "t": "To",
        "v": "Via",
        "m": "Contact",
        "l": "Content-Length",
    }
    lowered = name.strip().lower()
    if lowered in compact:
        return compact[lowered]
    return "-".join(part.capitalize() for part in lowered.split("-"))


@dataclass(slots=True)
class SIPMessage:
    """Parsed SIP message."""

    start_line: str = ""
    method: str = ""
    status: int = 0
    headers: dict[str, list[str]] = field(default_factory=dict)
    body: str = ""

    def header(self, name: str) -> str:
        values = self.headers.get(_canonical_header(name), [])
        return values[0] if values else ""

    def headers_for(self, name: str) -> list[str]:
        return self.headers.get(_canonical_header(name), [])


def parse_message(raw: bytes | str) -> SIPMessage:
    """Parse a SIP message without interpreting its SDP body."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    head, separator, body = text.replace("\r\n", "\n").partition("\n\n")
    lines = head.splitlines()
    message = SIPMessage(body=body if separator else "")
    if not lines:
        return message
    message.start_line = lines[0].strip()
    start = message.start_line.split()
    if start and start[0].upper().startswith("SIP/2.0") and len(start) > 1:
        try:
            message.status = int(start[1])
        except ValueError:
            pass
    elif start:
        message.method = start[0].upper()
    for line in lines[1:]:
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        message.headers.setdefault(_canonical_header(name), []).append(value.strip())
    return message


def _split_digest_parameters(value: str) -> dict[str, str]:
    value = re.sub(r"^\s*Digest\s+", "", value, flags=re.IGNORECASE)
    parts = re.findall(r'(?:[^,"]|"[^"]*")+', value)
    result: dict[str, str] = {}
    for part in parts:
        if "=" not in part:
            continue
        key, item = part.split("=", 1)
        result[key.strip().lower()] = item.strip().strip('"')
    return result


def _challenge_diagnostics(challenge: str) -> str:
    """Report only a strict allowlist, never realm, nonce or raw headers."""
    values = _split_digest_parameters(challenge)
    algorithm = values.get("algorithm", "MD5").upper()
    qop = [item.strip().lower() for item in values.get("qop", "").split(",")]
    return (
        f"algorithm={algorithm if algorithm in {'MD5', 'MD5-SESS'} else 'other'}, "
        f"qop_auth={'auth' in qop}, realm_present={bool(values.get('realm'))}, "
        f"nonce_present={bool(values.get('nonce'))}, "
        f"opaque_present={bool(values.get('opaque'))}"
    )


def _response_diagnostics(message: SIPMessage) -> str:
    """Describe a SIP response without disclosing headers or identifiers."""
    try:
        minimum = int(message.header("Min-Expires"))
    except ValueError:
        minimum = None
    if minimum is not None and not 0 <= minimum <= 86400:
        minimum = None
    return f"status={message.status}, min_expires={minimum}"


def digest_authorization(
    challenge: str,
    username: str,
    password: str,
    method: str,
    uri: str,
    nonce_count: int = 1,
) -> str:
    """Build an RFC 2617/7616 MD5 digest authorization."""
    values = _split_digest_parameters(challenge)
    realm = values.get("realm", "")
    nonce = values.get("nonce", "")
    if not realm or not nonce:
        raise ValueError("digest challenge has no realm or nonce")
    algorithm = values.get("algorithm", "MD5")
    if algorithm.upper() not in {"MD5", "MD5-SESS"}:
        raise ValueError("unsupported digest algorithm")
    qop_options = [item.strip().lower() for item in values.get("qop", "").split(",")]
    if values.get("qop") and "auth" not in qop_options:
        raise ValueError("digest challenge does not offer qop=auth")
    qop = "auth" if "auth" in qop_options else ""
    cnonce = _token()
    nc = f"{nonce_count:08x}"

    def md5(value: str) -> str:
        return hashlib.md5(value.encode(), usedforsecurity=False).hexdigest()

    ha1 = md5(f"{username}:{realm}:{password}")
    if algorithm.upper() == "MD5-SESS":
        ha1 = md5(f"{ha1}:{nonce}:{cnonce}")
    ha2 = md5(f"{method}:{uri}")
    response = (
        md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
        if qop
        else md5(f"{ha1}:{nonce}:{ha2}")
    )

    def quoted(value: str) -> str:
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("invalid digest parameter")
        return value.replace("\\", "\\\\").replace('"', '\\"')

    fields = [
        f'username="{quoted(username)}"',
        f'realm="{quoted(realm)}"',
        f'nonce="{quoted(nonce)}"',
        f'uri="{quoted(uri)}"',
        f'response="{response}"',
        f"algorithm={algorithm}",
    ]
    if opaque := values.get("opaque"):
        fields.append(f'opaque="{quoted(opaque)}"')
    if qop:
        fields.extend((f"qop={qop}", f"nc={nc}", f'cnonce="{cnonce}"'))
    elif algorithm.upper() == "MD5-SESS":
        fields.append(f'cnonce="{cnonce}"')
    return "Digest " + ", ".join(fields)


def _party(value: str) -> tuple[str, str, str]:
    display_name = ""
    uri = ""
    if "<" in value:
        display_name, remainder = value.split("<", 1)
        uri = remainder.split(">", 1)[0]
        display_name = display_name.strip().strip('"')
    else:
        uri = value.split(";", 1)[0].strip()
    uri = uri.split(";", 1)[0].strip()
    address = uri.removeprefix("sip:")
    user = address.split("@", 1)[0]
    return display_name, uri, user


def _build_response(
    request: SIPMessage,
    status: int,
    reason: str,
    contact: str,
    to_tag: str | None = None,
) -> bytes:
    lines = [f"SIP/2.0 {status} {reason}"]
    lines.extend(f"Via: {via}" for via in request.headers_for("Via"))
    for header in ("From", "To", "Call-ID", "CSeq"):
        if not (value := request.header(header)):
            continue
        if header == "To" and to_tag and ";tag=" not in value.lower():
            value += f";tag={to_tag}"
        lines.append(f"{header}: {value}")
    if status in {180, 200}:
        lines.append(f"Contact: <sip:speedport-ring@{contact}>")
    lines.extend(("User-Agent: Home Assistant Speedport Ring", "Content-Length: 0"))
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


@dataclass(slots=True)
class _ActiveCall:
    invite: SIPMessage
    remote: tuple[str, int]
    to_tag: str
    timeout: asyncio.TimerHandle


def validate_configuration(config: Mapping[str, Any]) -> None:
    """Validate values before using them in SIP headers or socket addresses."""
    for key in (CONF_REGISTRAR, CONF_USERNAME, CONF_AUTH_USERNAME, CONF_PASSWORD):
        value = config.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"missing or invalid {key}")
    host = config[CONF_REGISTRAR]
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("invalid registrar")
    identity = config[CONF_USERNAME].removeprefix("sip:")
    if not re.fullmatch(r"[^@\s<>;:\"\\]+(?:@[A-Za-z0-9.-]+)?", identity):
        raise ValueError("invalid SIP username")
    if any(ord(char) < 32 or ord(char) == 127 for char in config[CONF_AUTH_USERNAME]):
        raise ValueError("invalid authentication username")
    for key in (CONF_REGISTRAR_PORT, CONF_LISTEN_PORT):
        value = config.get(key)
        minimum = 1024 if key == CONF_LISTEN_PORT else 1
        if type(value) is not int or not minimum <= value <= 65535:
            raise ValueError(f"invalid {key}")


class _SIPProtocol(asyncio.DatagramProtocol):
    def __init__(self, client: SIPDoorbellClient) -> None:
        self.client = client

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.client._transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.client._datagram_received(data, addr)

    def error_received(self, exc: Exception) -> None:
        _LOGGER.warning("SIP UDP transport error: %s", exc)


class SIPDoorbellClient:
    """Register a SIP user and turn incoming INVITEs into callbacks."""

    def __init__(self, config: Mapping[str, Any]) -> None:
        self._config = config
        self._transport: asyncio.DatagramTransport | None = None
        self._registrar: tuple[str, int] | None = None
        self._contact = ""
        self._registration_task: asyncio.Task[None] | None = None
        self._pending: dict[tuple[str, str, str], asyncio.Future[SIPMessage]] = {}
        self._calls: dict[str, _ActiveCall] = {}
        self._completed: dict[tuple[str, str], tuple[bytes, asyncio.TimerHandle]] = {}
        self._ring_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._availability_listeners: list[Callable[[], None]] = []
        self._registered = False
        self._sequence = random.SystemRandom().randint(1, 10000)
        self._registration_diagnostics: dict[str, Any] = {"phase": "not_started"}
        self._registration_call_id = _token()
        self._registration_tag = _token(12)

    @property
    def registered(self) -> bool:
        return self._registered

    @property
    def active_call_count(self) -> int:
        return len(self._calls)

    @property
    def registration_diagnostics(self) -> dict[str, Any]:
        """Only preselected, non-secret fields are retained."""
        return dict(self._registration_diagnostics)

    async def async_start(self) -> None:
        """Bind the UDP listener and start registration."""
        validate_configuration(self._config)
        try:
            loop = asyncio.get_running_loop()
            addresses = await loop.getaddrinfo(
                self._config[CONF_REGISTRAR],
                self._config[CONF_REGISTRAR_PORT],
                family=socket.AF_INET,
                type=socket.SOCK_DGRAM,
            )
            self._registrar = addresses[0][4]
            listen_port = self._config[CONF_LISTEN_PORT]
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _SIPProtocol(self),
                local_addr=("0.0.0.0", listen_port),
                family=socket.AF_INET,
            )
            self._transport = transport
            route_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                route_socket.connect(self._registrar)
                source_ip = route_socket.getsockname()[0]
            finally:
                route_socket.close()
            self._contact = f"{source_ip}:{listen_port}"
            self._registration_task = asyncio.create_task(
                self._registration_loop(), name="speedport_ring_registration"
            )
        except BaseException:
            await self.async_stop()
            raise

    async def async_stop(self) -> None:
        """Stop registration, calls and UDP transport."""
        if self._registration_task:
            self._registration_task.cancel()
            await asyncio.gather(self._registration_task, return_exceptions=True)
            self._registration_task = None
        if self._registered and self._transport:
            try:
                await self._register_once(expires=0)
            except (TimeoutError, OSError, ValueError) as err:
                _LOGGER.warning("SIP unregister failed: %s", type(err).__name__)
        for future in self._pending.values():
            future.cancel()
        self._pending.clear()
        for call in self._calls.values():
            call.timeout.cancel()
        self._calls.clear()
        for _, timeout in self._completed.values():
            timeout.cancel()
        self._completed.clear()
        if self._transport:
            self._transport.close()
            self._transport = None
        self._set_registered(False)
        self._registration_diagnostics["phase"] = "stopped"

    def add_ring_listener(
        self, listener: Callable[[dict[str, Any]], None]
    ) -> Callable[[], None]:
        self._ring_listeners.append(listener)
        return lambda: self._ring_listeners.remove(listener)

    def add_availability_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        self._availability_listeners.append(listener)
        return lambda: self._availability_listeners.remove(listener)

    def _set_registered(self, registered: bool) -> None:
        if self._registered == registered:
            return
        self._registered = registered
        if not registered:
            for call in self._calls.values():
                call.timeout.cancel()
            self._calls.clear()
        self._notify_state()

    def _notify_state(self) -> None:
        for listener in self._availability_listeners:
            listener()

    async def _registration_loop(self) -> None:
        while True:
            try:
                granted_expires = await self._register_once()
            except asyncio.CancelledError:
                raise
            except (TimeoutError, OSError, ValueError) as err:
                self._registration_diagnostics["phase"] = "failed"
                self._registration_diagnostics["failure_type"] = type(err).__name__
                self._set_registered(False)
                _LOGGER.warning("SIP registration failed: %s", err)
                if isinstance(err, RegistrationRejected):
                    _LOGGER.warning(
                        "Registration rejected: check the dedicated IP-phone credentials "
                        "and stop other clients using this account before restarting"
                    )
                    return
                await asyncio.sleep(REGISTER_RETRY.total_seconds())
                continue
            self._registration_diagnostics["phase"] = "registered"
            self._registration_diagnostics["granted_seconds"] = granted_expires
            self._set_registered(True)
            _LOGGER.info("SIP registration successful")
            await asyncio.sleep(granted_expires * 0.8)

    @staticmethod
    def _granted_expires(response: SIPMessage) -> int:
        contact = response.header("Contact")
        match = re.search(r"(?:^|;)\s*expires=(\d+)", contact, re.IGNORECASE)
        value = match[1] if match else response.header("Expires")
        try:
            seconds = int(value)
        except ValueError:
            seconds = int(REGISTER_EXPIRES.total_seconds())
        if seconds <= 0:
            raise OSError("registrar granted no registration lifetime")
        return min(seconds, 86400)

    async def _register_once(self, expires: int | None = None) -> int:
        username = self._config[CONF_USERNAME]
        auth_username = self._config.get(CONF_AUTH_USERNAME) or username
        password = self._config[CONF_PASSWORD]
        host = self._config[CONF_REGISTRAR]
        port = self._config[CONF_REGISTRAR_PORT]
        requested = (
            int(REGISTER_EXPIRES.total_seconds()) if expires is None else expires
        )
        uri = f"sip:{host}" if port == 5060 else f"sip:{host}:{port}"
        call_id = self._registration_call_id
        from_tag = self._registration_tag
        sequence = self._next_sequence()
        self._registration_diagnostics = {
            "phase": "initial",
            "requested_seconds": requested,
            "local_port": self._config[CONF_LISTEN_PORT],
            "source_is_docker_bridge": self._contact.split(":", 1)[0].startswith(
                "172.17."
            ),
            "sip_user_qualified": "@" in username,
            "auth_user_present": bool(auth_username),
        }
        _LOGGER.info(
            "SIP registration attempt: expires=%s, local_port=%s, "
            "sip_user_qualified=%s, auth_user_present=%s, source_is_docker_bridge=%s",
            requested,
            self._config[CONF_LISTEN_PORT],
            "@" in username,
            bool(auth_username),
            self._contact.split(":", 1)[0].startswith("172.17."),
        )
        response = await self._send_register(
            sequence, username, uri, call_id, from_tag, None, requested
        )
        if response.status == 423 and requested:
            try:
                minimum = int(response.header("Min-Expires"))
            except ValueError:
                raise ValueError("registrar sent invalid minimum lifetime") from None
            if not requested < minimum <= 86400:
                raise ValueError("registrar sent unsupported minimum lifetime")
            requested = minimum
            self._registration_diagnostics["requested_seconds"] = minimum
            response = await self._send_register(
                self._next_sequence(), username, uri, call_id, from_tag, None, requested
            )
        self._registration_diagnostics["initial_status"] = response.status
        _LOGGER.info("SIP initial response: %s", _response_diagnostics(response))
        if 200 <= response.status < 300:
            if not requested:
                return 0
            granted = self._granted_expires(response)
            _LOGGER.info("SIP granted registration duration: %s seconds", granted)
            return granted
        if response.status not in {401, 407}:
            if response.status == 403:
                raise RegistrationRejected("registration returned SIP 403")
            raise OSError(f"registrar returned SIP {response.status}")
        proxy_auth = response.status == 407
        challenge = response.header(
            "Proxy-Authenticate" if proxy_auth else "WWW-Authenticate"
        )
        challenge_info = _challenge_diagnostics(challenge)
        self._registration_diagnostics["phase"] = "challenged"
        self._registration_diagnostics["challenge_type"] = (
            "proxy" if proxy_auth else "registrar"
        )
        self._registration_diagnostics["challenge"] = challenge_info
        _LOGGER.info(
            "SIP challenge: type=%s, %s",
            "proxy" if proxy_auth else "registrar",
            challenge_info,
        )
        authorization = digest_authorization(
            challenge, auth_username, password, "REGISTER", uri
        )
        response = await self._send_register(
            self._next_sequence(),
            username,
            uri,
            call_id,
            from_tag,
            (
                "Proxy-Authorization" if proxy_auth else "Authorization",
                authorization,
            ),
            requested,
        )
        self._registration_diagnostics["authenticated_status"] = response.status
        _LOGGER.info("SIP authenticated response: %s", _response_diagnostics(response))
        if not 200 <= response.status < 300:
            if response.status in {401, 403, 407}:
                raise RegistrationRejected(
                    f"authenticated registration returned SIP {response.status}"
                )
            raise OSError(f"authenticated registration returned SIP {response.status}")
        granted = self._granted_expires(response) if requested else 0
        _LOGGER.info("SIP granted registration duration: %s seconds", granted)
        return granted

    def _next_sequence(self) -> int:
        self._sequence += 1
        return self._sequence

    async def _send_register(
        self,
        sequence: int,
        username: str,
        uri: str,
        call_id: str,
        from_tag: str,
        authorization: tuple[str, str] | None,
        expires: int,
    ) -> SIPMessage:
        host = self._config[CONF_REGISTRAR]
        # Preserve an explicitly qualified SIP identity without appending
        # the registrar again. Contact must still point to our local socket.
        identity = username.removeprefix("sip:")
        if (
            not identity
            or identity.count("@") > 1
            or "<" in identity
            or ">" in identity
        ):
            raise ValueError("invalid SIP username")
        sip_address = identity if "@" in identity else f"{identity}@{host}"
        contact_user = identity.split("@", 1)[0]
        lines = [
            f"REGISTER {uri} SIP/2.0",
            f"Via: SIP/2.0/UDP {self._contact};branch=z9hG4bK-{_token()};rport",
            "Max-Forwards: 70",
            f"From: <sip:{sip_address}>;tag={from_tag}",
            f"To: <sip:{sip_address}>",
            f"Call-ID: {call_id}",
            f"CSeq: {sequence} REGISTER",
            f"Contact: <sip:{contact_user}@{self._contact}>",
            f"Expires: {expires}",
            "User-Agent: Home Assistant Speedport Ring",
        ]
        if authorization:
            lines.append(f"{authorization[0]}: {authorization[1]}")
        lines.append("Content-Length: 0")
        payload = ("\r\n".join(lines) + "\r\n\r\n").encode()
        return await self._send_and_wait(payload, "REGISTER", sequence)

    async def _send_and_wait(
        self, payload: bytes, method: str, sequence: int
    ) -> SIPMessage:
        if not self._transport or not self._registrar:
            raise OSError("SIP transport is not ready")
        request = parse_message(payload)
        key = (request.header("Call-ID"), request.header("CSeq"), request.header("Via"))
        future = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 8
            delay = 0.5
            while True:
                self._transport.sendto(payload, self._registrar)
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise TimeoutError("SIP transaction timed out")
                try:
                    return await asyncio.wait_for(
                        asyncio.shield(future), timeout=min(delay, remaining)
                    )
                except TimeoutError:
                    delay = min(delay * 2, 4)
        finally:
            self._pending.pop(key, None)
            future.cancel()

    def _datagram_received(self, data: bytes, remote: tuple[str, int]) -> None:
        message = parse_message(data)
        if message.status:
            if not self._registrar or remote != self._registrar:
                _LOGGER.warning(
                    "Ignoring SIP response from unexpected endpoint %s:%s",
                    remote[0],
                    remote[1],
                )
                return
            if message.status < 200:
                return
            # Responses may append received/rport parameters to the Via.
            branch = re.search(r";branch=([^;\s]+)", message.header("Via"))
            future = next(
                (
                    pending
                    for (call_id, cseq, via), pending in self._pending.items()
                    if call_id == message.header("Call-ID")
                    and cseq == message.header("CSeq")
                    and branch
                    and (sent_branch := re.search(r";branch=([^;\s]+)", via))
                    and branch[1] == sent_branch[1]
                ),
                None,
            )
            if future and not future.done():
                future.set_result(message)
            return
        if not message.method or not self._registrar:
            return
        if message.method in {"INVITE", "CANCEL", "BYE", "OPTIONS"}:
            _LOGGER.info(
                "SIP incoming request: method=%s, from_registrar=%s, registered=%s",
                message.method,
                remote[0] == self._registrar[0],
                self._registered,
            )
        if remote[0] != self._registrar[0]:
            _LOGGER.warning("Ignoring SIP request from unexpected host %s", remote[0])
            return
        if not self._registered and message.method != "OPTIONS":
            return
        self._handle_request(message, remote)

    def _handle_request(self, message: SIPMessage, remote: tuple[str, int]) -> None:
        if not self._transport:
            return
        method = message.method
        call_id = message.header("Call-ID")
        if method == "ACK":
            return
        if any(
            not message.header(key) for key in ("Via", "From", "To", "Call-ID", "CSeq")
        ):
            self._transport.sendto(
                _build_response(message, 400, "Bad Request", self._contact), remote
            )
            return
        if method == "INVITE":
            transaction = (call_id, message.header("CSeq").split()[0])
            if completed := self._completed.get(transaction):
                self._transport.sendto(completed[0], remote)
                return
            to_tag = (
                self._calls[call_id].to_tag if call_id in self._calls else _token(12)
            )
            self._transport.sendto(
                _build_response(message, 100, "Trying", self._contact), remote
            )
            self._transport.sendto(
                _build_response(message, 180, "Ringing", self._contact, to_tag), remote
            )
            if call_id in self._calls:
                return
            timeout = asyncio.get_running_loop().call_later(
                CALL_TIMEOUT.total_seconds(), self._expire_call, call_id
            )
            self._calls[call_id] = _ActiveCall(message, remote, to_tag, timeout)
            self._notify_state()
            caller_name, caller_uri, caller_user = _party(message.header("From"))
            callee_name, callee_uri, callee_user = _party(message.header("To"))
            attributes = {
                "call_id": call_id,
                "caller_display_name": caller_name,
                "caller_uri": caller_uri,
                "caller_user": caller_user,
                "callee_display_name": callee_name,
                "callee_uri": callee_uri,
                "callee_user": callee_user,
                "user_agent": message.header("User-Agent"),
                "occurred_at": datetime.now(UTC).isoformat(),
            }
            for listener in self._ring_listeners:
                listener(attributes)
            return
        if method == "CANCEL":
            call = self._calls.get(call_id)
            sequence = message.header("CSeq").split()[0]
            matches_active = (
                call is not None and sequence == call.invite.header("CSeq").split()[0]
            )
            if not matches_active and (call_id, sequence) not in self._completed:
                self._transport.sendto(
                    _build_response(
                        message, 481, "Call/Transaction Does Not Exist", self._contact
                    ),
                    remote,
                )
                return
            self._transport.sendto(
                _build_response(message, 200, "OK", self._contact), remote
            )
            if matches_active:
                self._finish_call(call_id)
            return
        if method == "BYE":
            self._transport.sendto(
                _build_response(message, 200, "OK", self._contact), remote
            )
            self._finish_call(call_id)
            return
        if method == "OPTIONS":
            self._transport.sendto(
                _build_response(message, 200, "OK", self._contact), remote
            )
            return
        self._transport.sendto(
            _build_response(message, 501, "Not Implemented", self._contact), remote
        )

    def _expire_call(self, call_id: str) -> None:
        self._finish_call(call_id)
        _LOGGER.info("SIP call timed out")

    def _finish_call(self, call_id: str) -> None:
        if not (call := self._calls.pop(call_id, None)):
            return
        call.timeout.cancel()
        response = _build_response(
            call.invite, 487, "Request Terminated", self._contact, call.to_tag
        )
        transaction = (call_id, call.invite.header("CSeq").split()[0])
        timeout = asyncio.get_running_loop().call_later(
            32, self._completed.pop, transaction, None
        )
        self._completed[transaction] = (response, timeout)
        if self._transport:
            self._transport.sendto(response, call.remote)
        self._notify_state()
