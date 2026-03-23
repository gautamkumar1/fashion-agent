"""Tests for support ticket router and flow (when Halo cannot answer)."""

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.graph.nodes import support_ticket_router_node, support_ticket_node
from app.core.config import get_settings


@pytest.mark.asyncio
async def test_support_ticket_router_normal_when_no_offer() -> None:
    """When support_ticket_offer_sent is not set, route to normal."""
    state = {"messages": [HumanMessage(content="hello")], "support_ticket_offer_sent": None}
    out = await support_ticket_router_node(state)
    assert out.get("support_ticket_route") == "normal"


@pytest.mark.asyncio
async def test_support_ticket_router_normal_when_offer_sent_but_user_says_no() -> None:
    """When offer was sent but user says no, route to normal and clear the offer flag."""
    state = {
        "messages": [HumanMessage(content="no thanks")],
        "support_ticket_offer_sent": True,
    }
    out = await support_ticket_router_node(state)
    assert out.get("support_ticket_route") == "normal"
    assert out.get("support_ticket_offer_sent") is False


@pytest.mark.asyncio
async def test_support_ticket_router_clears_offer_when_user_sends_different_question() -> None:
    """When offer was sent but user asks a different question, clear the offer flag."""
    state = {
        "messages": [HumanMessage(content="What were my last orders?")],
        "support_ticket_offer_sent": True,
    }
    out = await support_ticket_router_node(state)
    assert out.get("support_ticket_route") == "normal"
    assert out.get("support_ticket_offer_sent") is False


@pytest.mark.asyncio
async def test_support_ticket_router_to_flow_when_offer_sent_and_user_says_yes() -> None:
    """When offer was sent and user says yes, route to support_ticket and set flow."""
    state = {
        "messages": [HumanMessage(content="yes")],
        "support_ticket_offer_sent": True,
    }
    out = await support_ticket_router_node(state)
    assert out.get("support_ticket_route") == "support_ticket"
    assert out.get("support_ticket_flow") == "verify"
    assert out.get("support_ticket_offer_sent") is False
    assert out.get("support_ticket_draft") == {}


@pytest.mark.asyncio
async def test_support_ticket_router_to_flow_when_already_in_flow() -> None:
    """When support_ticket_flow is already set, route to support_ticket."""
    state = {
        "messages": [HumanMessage(content="my@email.com")],
        "support_ticket_flow": "verify_asked",
    }
    out = await support_ticket_router_node(state)
    assert out.get("support_ticket_route") == "support_ticket"


@pytest.mark.asyncio
async def test_support_ticket_node_verify_asks_email() -> None:
    """First step (verify) asks for email."""
    settings = get_settings()
    state = {
        "messages": [HumanMessage(content="yes")],
        "support_ticket_flow": "verify",
        "support_ticket_draft": {},
    }
    out = await support_ticket_node(state, settings=settings)
    assert out.get("support_ticket_flow") == "verify_asked"
    msgs = out.get("messages") or []
    assert len(msgs) == 1 and isinstance(msgs[0], AIMessage)
    assert "email" in (msgs[0].content or "").lower()


@pytest.mark.asyncio
async def test_support_ticket_node_confirm_yes_returns_create_request() -> None:
    """When user confirms yes, node returns support_ticket_create_request."""
    settings = get_settings()
    state = {
        "messages": [HumanMessage(content="yes")],
        "support_ticket_flow": "confirm_asked",
        "support_ticket_draft": {
            "category": "Technical",
            "body": "Cannot log in",
            "unanswered_question": "How do I reset password?",
        },
    }
    out = await support_ticket_node(state, settings=settings)
    assert out.get("support_ticket_flow") is None
    assert out.get("support_ticket_draft") is None
    req = out.get("support_ticket_create_request")
    assert isinstance(req, dict)
    assert req.get("category") == "Technical"
    assert req.get("body") == "Cannot log in"
    assert req.get("unanswered_question") == "How do I reset password?"


@pytest.mark.asyncio
async def test_support_ticket_router_clears_create_request_from_previous_turn() -> None:
    """Router clears any leftover create_request from previous turn to prevent duplicate tickets."""
    state = {
        "messages": [HumanMessage(content="Hello")],
        "support_ticket_create_request": {
            "category": "Technical",
            "body": "Old ticket that was already processed",
        },
    }
    out = await support_ticket_router_node(state)
    assert out.get("support_ticket_route") == "normal"
    assert out.get("support_ticket_create_request") is None
