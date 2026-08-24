"""Small, dependency-free RouterOS API client used for connection checks.

The client defaults to API-SSL with certificate verification. It only implements
the sentence protocol needed by this project; higher-level hotspot operations
will be added behind this module in the next steps.
"""

import socket
import ssl

from django.conf import settings


class RouterConnectionError(Exception):
    """A safe, user-displayable router connection failure."""


def _encode_length(length):
    if length < 0x80:
        return bytes([length])
    if length < 0x4000:
        length |= 0x8000
        return bytes([(length >> 8) & 0xFF, length & 0xFF])
    if length < 0x200000:
        length |= 0xC00000
        return bytes([(length >> 16) & 0xFF, (length >> 8) & 0xFF, length & 0xFF])
    if length < 0x10000000:
        length |= 0xE0000000
        return bytes([
            (length >> 24) & 0xFF, (length >> 16) & 0xFF,
            (length >> 8) & 0xFF, length & 0xFF,
        ])
    return b"\xF0" + length.to_bytes(4, "big")


def _read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.recv(size - len(data))
        if not chunk:
            raise RouterConnectionError("The router closed the connection unexpectedly.")
        data.extend(chunk)
    return bytes(data)


def _read_length(stream):
    first = _read_exact(stream, 1)[0]
    if first < 0x80:
        return first
    if first < 0xC0:
        return ((first & 0x3F) << 8) | _read_exact(stream, 1)[0]
    if first < 0xE0:
        rest = _read_exact(stream, 2)
        return ((first & 0x1F) << 16) | int.from_bytes(rest, "big")
    if first < 0xF0:
        rest = _read_exact(stream, 3)
        return ((first & 0x0F) << 24) | int.from_bytes(rest, "big")
    if first == 0xF0:
        return int.from_bytes(_read_exact(stream, 4), "big")
    raise RouterConnectionError("The router returned an invalid API response.")


def _write_sentence(stream, words):
    payload = bytearray()
    for word in words:
        encoded = word.encode("utf-8")
        payload.extend(_encode_length(len(encoded)))
        payload.extend(encoded)
    payload.append(0)
    stream.sendall(payload)


def _read_sentence(stream):
    words = []
    while True:
        length = _read_length(stream)
        if length == 0:
            return words
        words.append(_read_exact(stream, length).decode("utf-8", errors="replace"))


def _read_reply(stream):
    sentences = []
    while True:
        sentence = _read_sentence(stream)
        if not sentence:
            continue
        if sentence[0] == "!trap" or sentence[0] == "!fatal":
            message = next((w[9:] for w in sentence if w.startswith("=message=")), None)
            raise RouterConnectionError(message or "RouterOS rejected the request.")
        if sentence[0] == "!done":
            return sentences
        if sentence[0] == "!re":
            sentences.append(sentence)


def _attributes(sentence):
    values = {}
    for word in sentence[1:]:
        if word.startswith("=") and "=" in word[1:]:
            key, value = word[1:].split("=", 1)
            values[key] = value
    return values


def get_router_identity(router):
    """Authenticate and return the RouterOS system identity over a short-lived connection."""
    timeout = getattr(settings, "ROUTER_CONNECT_TIMEOUT", 5)
    raw_socket = None
    stream = None
    try:
        raw_socket = socket.create_connection((router.ip_address, router.api_port), timeout=timeout)
        stream = raw_socket
        if router.use_tls:
            if router.verify_tls_certificate:
                context = ssl.create_default_context()
            else:
                context = ssl._create_unverified_context()
            stream = context.wrap_socket(
                raw_socket,
                server_hostname=str(router.ip_address) if router.verify_tls_certificate else None,
            )

        _write_sentence(stream, ["/login", f"=name={router.username}", f"=password={router.password}"])
        _read_reply(stream)
        _write_sentence(stream, ["/system/identity/print"])
        replies = _read_reply(stream)
        if not replies:
            raise RouterConnectionError("RouterOS returned no system identity.")
        return _attributes(replies[0]).get("name", "Unknown RouterOS device")
    except RouterConnectionError:
        raise
    except ssl.SSLCertVerificationError as exc:
        raise RouterConnectionError(
            "TLS certificate verification failed. Install a trusted certificate matching the router address."
        ) from exc
    except (OSError, ssl.SSLError, UnicodeError) as exc:
        raise RouterConnectionError("Could not establish a secure RouterOS API connection.") from exc
    finally:
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
        elif raw_socket is not None:
            raw_socket.close()

