"""The site a page is counted as when research corroborates a value: its owner's registrable
domain under the public suffix list. It reads addresses, so a workflow imports it rather than
`urllib` itself."""

import ipaddress
from contextlib import suppress
from urllib.parse import urlsplit

import idna
from publicsuffixlist import PublicSuffixList

SUFFIXES = PublicSuffixList(accept_unknown=False)
"""The public suffix list, as the `research` extra ships it. A host under an ending the list does
not hold is its own site."""


def site(url: str) -> str:
    """The owner a page is counted as: its host's registrable domain, so `docs.langchain.com` is
    `langchain.com`, while `alice.github.io` and `bob.github.io`, under a suffix the list shares
    out, are two. A name is compared in ASCII as the fetch spells it, so `bücher.de` is
    `xn--bcher-kva.de`, and an address in its canonical form. An address with no scheme is read
    as a host name, and one whose scheme names no host, such as `javascript:`, has no site.
    Sites that copy or rewrite one text are counted apart."""
    parts = urlsplit(url)
    name = (parts.hostname or ("" if parts.scheme else url)).rstrip(".")
    with suppress(ValueError):
        return str(ipaddress.ip_address(name))
    with suppress(idna.IDNAError):
        name = idna.encode(name.lower()).decode("ascii")
    return SUFFIXES.privatesuffix(name) or name
