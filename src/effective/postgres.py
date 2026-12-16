"""Opening a Postgres store without its password reaching an error.

A store's URL carries its password, in its user part or its query, and psycopg quotes a URL it
cannot read in the error it raises: a malformed percent escape in the password puts the password
in the message. `checked` reads a URL as psycopg will before anything connects with it, and
refuses one it cannot read as `UnreadableDsn`, which names the URL without its user part and
with only the query parameters known to hold no secret (`redacted`), and keeps no psycopg error
as its cause or context. A URL in which libpq and `urlsplit` find different user parts (`plain`)
is refused too, and named by a description alone, since a redaction that reads it as `urlsplit`
does may show part of the password.
`connect` connects through `checked`. A connection psycopg refuses (`OperationalError`) then names
the host and the user, never the password, so it propagates as it is.
"""

from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class UnreadableDsn(ValueError):
    """A Postgres URL psycopg cannot read, named without its password."""

    def __init__(self, dsn: str, error: str) -> None:
        super().__init__(redacted(dsn), error)
        self.shown, self.error = redacted(dsn), error

    def __str__(self) -> str:
        return f"psycopg cannot read the Postgres URL {self.shown} ({self.error})"


SHOWN = frozenset({"mode", "cache", "immutable", "nolock", "sslmode", "connect_timeout"})
"""The query parameters an error may show, by their decoded names: none of them holds a secret."""


def redacted(location: str) -> str:
    """`location` as an error may show it: a URL without its user part and fragment, and with
    only the query parameters `SHOWN` names, decoded before they are matched, since the user part
    and the query parameters may hold a password, percent-encoded or not; a URL whose user part
    does not end where every reader ends it (`plain`), a libpq keyword string, which may hold a
    password anywhere, and a URL that cannot be read, as a description alone; a path, and a URL
    with nothing to remove, as given."""
    try:
        parts = urlsplit(location)
        kept = [(name, value) for name, value in parse_qsl(parts.query) if name in SHOWN]
    except ValueError:
        return "a store location"
    if not parts.scheme:
        return "a Postgres connection string" if "=" in location else location
    if not plain(location):
        return "a store location"
    host, query = parts.netloc.rpartition("@")[2], urlencode(kept)
    if (host, query, parts.fragment) == (parts.netloc, parts.query, ""):
        return location
    return urlunsplit(parts._replace(netloc=host, query=query, fragment=""))


def plain(url: str) -> bool:
    """Whether libpq and `urlsplit` find the same user part in `url`. libpq reads one wherever an
    `@` comes before the first `/` after the scheme; `urlsplit` reads one only in the authority,
    which ends at the first `/`, `?`, or `#`, and takes it to the authority's last `@`. A
    password with an unescaped `@`, `?`, `#`, or `/` makes the two disagree, and so does a
    control character anywhere, so a URL holding one is not plain. An `@` in a query's
    value after the path, as in `/db?user=name@server`, is plain."""
    if any(ord(character) < 0x20 or character == "\x7f" for character in url):
        return False  # libpq stops at a NUL, and `urlsplit` drops a tab or a newline
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.netloc.count("@") > 1 or "@" in parts.path + parts.fragment:
        return False
    before_path = url.partition("://")[2].partition("/")[0]
    return ("@" in before_path) == ("@" in parts.netloc)


def checked(dsn: str) -> str:
    """`dsn`, once psycopg can read it; else `UnreadableDsn`."""
    import psycopg
    import psycopg.conninfo

    # `plain` reads a URL before anything else does, catching what `urlsplit` raises.
    if "://" in dsn and not plain(dsn):
        raise UnreadableDsn(dsn, "a user part libpq and urlsplit read differently")
    try:
        psycopg.conninfo.conninfo_to_dict(dsn)
    except psycopg.Error as failed:
        error = type(failed).__name__
    else:
        return dsn
    raise UnreadableDsn(dsn, error)  # outside the handler, so psycopg's error is not its context


def connect(dsn: str, **options: Any) -> Any:
    """A psycopg connection to `dsn` with `options`, once `checked` reads it."""
    import psycopg

    return psycopg.connect(checked(dsn), **options)
