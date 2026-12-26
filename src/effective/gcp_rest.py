"""One request to a Google Cloud REST API with a bearer token, answered so that nothing the caller
keeps or raises holds the token: the request, the response, and a transport failure all stay in
the frame of `answered`.

    failure, text = answered(http, "GET", url, token(), params={"alt": "media"})
    if failure is not None:
        raise Unread(failure)      # a status, or the type of the failure that reached none

A caller raises its own exception from its own frame, outside any handler, so the exception has
no `__context__` that holds the request. The caller gets the token, so a failure to get one is
the caller's to raise or to report.
"""

from collections.abc import Mapping
from typing import Literal

import httpx2

from effective.interpreters.web import Authorization


def answered(
    http: httpx2.Client,
    method: Literal["GET", "POST"],
    url: httpx2.URL,
    token: str,
    *,
    params: Mapping[str, str] | None = None,
    content: bytes | None = None,
    content_type: str | None = None,
    accepted: frozenset[int] = frozenset(),
) -> tuple[int | str | None, str]:
    """`None` and the body's text for a successful answer, or for one whose status is in
    `accepted`; otherwise the status the service answered, or the type of the failure that reached
    no answer or could not be read, and no text. Any failure is caught here, an HTTP client's own
    (a closed client, a hook's) included, since its traceback holds this frame and so the token."""
    try:
        headers = {"Authorization": Authorization("Bearer", token).render()}
        if content_type is not None:
            headers["Content-Type"] = content_type
        answer = http.request(method, url, params=params, content=content, headers=headers)
        if not (answer.is_success or answer.status_code in accepted):
            return answer.status_code, ""
        return None, answer.text
    except Exception as failed:
        return type(failed).__name__, ""
