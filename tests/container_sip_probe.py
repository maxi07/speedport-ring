#!/usr/bin/env python3
"""Einmaliger, datensparsamer SIP-REGISTER-Test im lokalen Netz."""
import getpass
import hashlib
import re
import secrets
import socket
import sys

HOST = "speedport.ip"
PORT = 5060
USER = "**71"
AUTH_USER = "nutzer-1@speedport.ip"
TIMEOUT = 4
REQUESTED_EXPIRES = 3600


def md5(value):
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def params(value):
    if not value.lower().startswith("digest "):
        raise ValueError("Challenge ist kein Digest-Verfahren")
    tokens = re.findall(r'(?:[^,"]|"[^"]*")+', value[7:])
    result = {}
    for token in tokens:
        if "=" in token:
            key, item = token.split("=", 1)
            result[key.strip().lower()] = item.strip().strip('"')
    return result


def response(packet):
    text = packet.decode("utf-8", "replace")
    head = text.replace("\r\n", "\n").split("\n\n", 1)[0]
    lines = head.splitlines()
    match = re.match(r"^SIP/2\.0\s+(\d{3})\b", lines[0] if lines else "")
    if not match:
        raise ValueError("Antwort ist keine SIP-Statusmeldung")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return int(match.group(1)), headers


def register(sock, dest, local_ip, local_port, call_id, tag, cseq, auth=None):
    uri = f"sip:{HOST}"
    address = f"{USER}@{HOST}"
    branch = secrets.token_hex(8)
    lines = [
        f"REGISTER {uri} SIP/2.0",
        f"Via: SIP/2.0/UDP {local_ip}:{local_port};branch=z9hG4bK{branch};rport",
        "Max-Forwards: 70",
        f"From: <sip:{address}>;tag={tag}",
        f"To: <sip:{address}>",
        f"Call-ID: {call_id}",
        f"CSeq: {cseq} REGISTER",
        f"Contact: <sip:{USER}@{local_ip}:{local_port}>",
        f"Expires: {REQUESTED_EXPIRES}",
        "User-Agent: Local-SIP-Registration-Probe",
    ]
    if auth:
        lines.append(f"{auth[0]}: {auth[1]}")
    lines.append("Content-Length: 0")
    sock.sendto(("\r\n".join(lines) + "\r\n\r\n").encode(), dest)
    while True:
        packet, source = sock.recvfrom(8192)
        if source[0] != dest[0] or source[1] != dest[1]:
            continue
        status, headers = response(packet)
        if headers.get("call-id") != call_id:
            continue
        if headers.get("cseq", "").split(" ", 1)[0] != str(cseq):
            continue
        return status, headers


def authorization(challenge, password, uri):
    values = params(challenge)
    realm = values.get("realm", "")
    nonce = values.get("nonce", "")
    algorithm = values.get("algorithm", "MD5")
    options = [item.strip().lower() for item in values.get("qop", "").split(",")]
    if not realm or not nonce:
        raise ValueError("Challenge ohne Realm oder Nonce")
    if algorithm.upper() not in {"MD5", "MD5-SESS"}:
        raise ValueError(f"Algorithmus nicht unterstützt: {algorithm}")
    if values.get("qop") and "auth" not in options:
        raise ValueError("Challenge bietet kein qop=auth")
    qop = "auth" if "auth" in options else ""
    cnonce = secrets.token_hex(8)
    ha1 = md5(f"{AUTH_USER}:{realm}:{password}")
    if algorithm.upper() == "MD5-SESS":
        ha1 = md5(f"{ha1}:{nonce}:{cnonce}")
    ha2 = md5(f"REGISTER:{uri}")
    digest = md5(f"{ha1}:{nonce}:00000001:{cnonce}:{qop}:{ha2}") if qop else md5(f"{ha1}:{nonce}:{ha2}")
    fields = [
        f'username="{AUTH_USER}"', f'realm="{realm}"', f'nonce="{nonce}"',
        f'uri="{uri}"', f'response="{digest}"', f'algorithm={algorithm}',
    ]
    if values.get("opaque"):
        fields.append(f'opaque="{values["opaque"]}"')
    if qop:
        fields.extend(("qop=auth", "nc=00000001", f'cnonce="{cnonce}"'))
    return "Digest " + ", ".join(fields)


def main():
    dest = (socket.gethostbyname(HOST), PORT)
    print("SIP-Registrierungstest im lokalen Netz; kein Testanruf.")
    password = getpass.getpass("Passwort des IP-Telefons nutzer-1: ")
    if not password:
        raise ValueError("Leeres Passwort; Test abgebrochen")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect(dest)
        local_ip = route.getsockname()[0]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(TIMEOUT)
        sock.bind((local_ip, 0))
        local_port = sock.getsockname()[1]
        call_id = f"{secrets.token_hex(12)}@{local_ip}"
        tag = secrets.token_hex(6)
        first, headers = register(sock, dest, local_ip, local_port, call_id, tag, 1)
        print(f"Erste Antwort: SIP {first}")
        if first == 423:
            minimum = headers.get("min-expires", "")
            if minimum.isdecimal() and 0 < int(minimum) <= 86400:
                print(f"Geforderte Mindestdauer: {int(minimum)} Sekunden")
            else:
                print("Geforderte Mindestdauer: nicht auswertbar")
        if first not in (401, 407):
            print("Keine Digest-Aufforderung; kein zweiter Versuch.")
            return
        name = "www-authenticate" if first == 401 else "proxy-authenticate"
        challenge = headers.get(name, "")
        values = params(challenge)
        print(f"Challenge: algorithm={values.get('algorithm', 'MD5')}, qop_auth={'auth' in values.get('qop', '').lower().split(',')}")
        header = "Authorization" if first == 401 else "Proxy-Authorization"
        auth = authorization(challenge, password, f"sip:{HOST}")
        second, _ = register(sock, dest, local_ip, local_port, call_id, tag, 2, (header, auth))
        print(f"Antwort nach Digest: SIP {second}")
        if second == 200:
            print("Registrierung angenommen; 3600 Sekunden angefordert, gewährte Laufzeit unbekannt.")
    password = ""


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(f"Test abgebrochen: {error.__class__.__name__}", file=sys.stderr)
        sys.exit(1)
