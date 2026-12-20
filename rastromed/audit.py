"""Append-only audit log helpers: hash-chained events."""

from __future__ import annotations

from typing import Any

from .model import canonical_json, sha256_hex

GENESIS = "0" * 64


def event_hash(prev_hash: str, body: dict[str, Any]) -> str:
    """Hash of the previous link plus the canonical event body."""
    return sha256_hex(prev_hash + canonical_json(body))


def make_event(prev_hash: str, seq: int, event_type: str, message: str,
               data: dict[str, Any]) -> dict[str, Any]:
    body = {"seq": seq, "type": event_type, "message": message, "data": data}
    return {
        "seq": seq,
        "type": event_type,
        "message": message,
        "data": data,
        "prev_hash": prev_hash,
        "hash": event_hash(prev_hash, body),
    }


def build_chain(specs: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Build a chain from ``(type, message, data)`` tuples, seq starting at 1."""
    events: list[dict[str, Any]] = []
    prev = GENESIS
    for index, (event_type, message, data) in enumerate(specs, start=1):
        event = make_event(prev, index, event_type, message, data)
        events.append(event)
        prev = event["hash"]
    return events


def verify_chain(events: list[dict[str, Any]]) -> bool:
    """Check seq continuity, links and hashes of a persisted chain."""
    prev = GENESIS
    for index, event in enumerate(events, start=1):
        try:
            if event["seq"] != index or event["prev_hash"] != prev:
                return False
            body = {"seq": event["seq"], "type": event["type"],
                    "message": event["message"], "data": event["data"]}
            if event["hash"] != event_hash(prev, body):
                return False
            prev = event["hash"]
        except (KeyError, TypeError):
            return False
    return True
