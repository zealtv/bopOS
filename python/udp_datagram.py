"""Host-side helpers for JSON that travels in one UDP datagram.

An OSC message over UDP must fit one datagram. macOS caps a UDP send at
``net.inet.udp.maxdgram`` (9216 bytes by default); Linux allows a 65,507-byte
IPv4 payload. A manifest or listing past the cap fails with ``EMSGSIZE``
("Message too long"), which says neither how big the payload was nor what the
limit is. ``sendto`` here names both.
"""

import errno
import functools
import json
import subprocess
import sys

# The largest UDP payload IPv4 can carry (65,535 less the IP and UDP headers).
IPV4_UDP_MAX = 65507


def compact_json(text):
    """``text`` re-serialised without whitespace, or unchanged if it isn't JSON.

    The meaning is unchanged: the same values, keys in the same order.
    """
    try:
        compact = json.dumps(json.loads(text), separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False)
        # An escaped lone surrogate ("\\ud800") parses but can't be sent as UTF-8.
        compact.encode("utf-8")
        return compact
    except (TypeError, ValueError):
        return text


@functools.lru_cache(maxsize=1)
def send_limit():
    """This host's UDP send limit in bytes, or None when it isn't known.

    Read once per process: a stream of too-long sends must not fork ``sysctl``
    for each one.
    """
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["sysctl", "-n", "net.inet.udp.maxdgram"], capture_output=True,
                text=True, timeout=2, check=True)
            return int(result.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    if sys.platform.startswith("linux"):
        return IPV4_UDP_MAX
    return None


BROADCAST_MTU_PAYLOAD = 1472  # a 1,500-byte Ethernet MTU less the IP and UDP headers


def too_long_message(what, size, limit=None):
    """One line naming the payload, its size and the host's limit.

    When the payload is within the host's limit, ``EMSGSIZE`` came from the
    network instead (macOS refuses a broadcast bigger than the interface MTU,
    which it can't fragment), and the message says that.
    """
    if limit is not None and size <= limit:
        return (f"{what} is {size:,} bytes, too long to send on this network: "
                f"a broadcast must fit one packet, about "
                f"{BROADCAST_MTU_PAYLOAD:,} bytes")
    message = f"{what} is {size:,} bytes, over this host's UDP send limit"
    if limit is not None:
        message += f" of {limit:,} bytes"
    if sys.platform == "darwin":
        message += " (sysctl net.inet.udp.maxdgram)"
    return message


class DatagramTooLong(OSError):
    """A datagram too long to send; ``str()`` names its size and the limit."""

    def __init__(self, what, size, limit=None):
        super().__init__(too_long_message(what, size, limit))
        self.errno = errno.EMSGSIZE
        self.size = size
        self.limit = limit


def sendto(sock, packet, destination, what):
    """``sock.sendto(packet, destination)``, raising ``DatagramTooLong`` on EMSGSIZE."""
    try:
        return sock.sendto(packet, destination)
    except OSError as error:
        if error.errno != errno.EMSGSIZE:
            raise
        raise DatagramTooLong(what, len(packet), send_limit()) from error
