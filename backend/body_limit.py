"""
How much a request may contain, counted while it arrives.

Without this, a form or a registration would be read into memory, or a file
written to the disk, for as long as someone keeps sending, and the sign-in
pages must answer people who have not signed in.
"""

import re

from fastapi import HTTPException
from starlette.responses import JSONResponse

from . import backup, config, oauth

MB = 1024 * 1024
OPEN_BYTES = 64 * 1024  # the sign-in form and what assistants send to sign in
OTHER_BYTES = 8 * MB  # questions, entries, settings: from the owner, who is signed in
FORM_BYTES = 64 * 1024  # what surrounds an uploaded file

_DOCUMENTS = re.compile(r"^/api/projects/[^/]+/documents/?$")


def allowed(path: str) -> int:
    if path == "/login" or path in oauth.PUBLIC_PATHS or path.startswith("/oauth/"):
        return OPEN_BYTES
    if _DOCUMENTS.match(path):
        return config.MAX_DOCUMENT_BYTES + FORM_BYTES
    if path == "/api/backups/restore-upload":
        return backup.MAX_RESTORE_BYTES + FORM_BYTES
    return OTHER_BYTES


def refusal(path: str) -> str:
    if _DOCUMENTS.match(path):
        return f"The file is larger than the {config.MAX_DOCUMENT_BYTES // MB:,} MB import limit."
    return "The request is too large."


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, most, seen = scope["path"], allowed(scope["path"]), 0
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > most:
            return await JSONResponse({"detail": refusal(path)}, 413)(scope, receive, send)

        async def counted():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body") or b"")
            if seen > most:
                raise HTTPException(413, refusal(path))
            return message

        await self.app(scope, counted, send)
