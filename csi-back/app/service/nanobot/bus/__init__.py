"""Message bus module for decoupled channel-agent communication."""

from app.service.nanobot.bus.events import InboundMessage, OutboundMessage

__all__ = ["InboundMessage", "OutboundMessage"]
