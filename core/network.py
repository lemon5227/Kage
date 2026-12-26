"""Whether a request failed because this Mac has no internet. Asked only after a failure: a check before every request
would cost time, and some networks only let the browser's proxy out."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
import socket

OFFLINE = '现在没有联网，这个查不了。连上网再跟我说一遍。'
# Reached by number, so that a broken name lookup is told apart from no network. One of them answers in every country.
HOSTS = ('1.1.1.1', '223.5.5.5', '8.8.8.8')
_NETWORK = re.compile(r'nodename nor servname|getaddrinfo|Failed to resolve|Temporary failure in name|unreachable|No route to host'
                      r'|Network is down|urlopen error|Cannot connect|ConnectionError|timed? ?out|超时', re.I)


def _reaches(host: str) -> bool:
    try:
        socket.create_connection((host, 443), timeout=1.5).close()
        return True
    except OSError:
        return False


def online() -> bool:
    with ThreadPoolExecutor(len(HOSTS)) as pool:
        return any(pool.map(_reaches, HOSTS))


def is_offline(error: str) -> bool:
    return bool(_NETWORK.search(str(error or ''))) and not online()
