"""Shared helper: requests the dashboard accepts (session token header; stream ticket in the query)."""


def auth(dashboard, headers=None) -> dict:
    return {'X-AgentForge-Token': dashboard.web_token, **(headers or {})}


def stream(dashboard, path) -> str:
    return path + ('&' if '?' in path else '?') + 'token=' + dashboard.stream_token
