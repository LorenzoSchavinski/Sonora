"""Caller identity for every route: the session id the middleware attached."""
from fastapi import Request


def get_session_id(request: Request) -> str:
    return request.state.session_id
