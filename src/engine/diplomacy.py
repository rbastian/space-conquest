"""Free-text diplomacy between seats (contract for scon-dfw; never binding).

CONTRACT (scon-dfw). Written by the planner; the engine piece implements the
function bodies. Every other piece (env/arena/trajectory, LLM players, human
interface) builds against the names and formats below and must not change them.

Life cycle of a message
-----------------------
1. During turn T a controller produces ``OutgoingMessage`` values together with
   its orders. Controllers expose them through the optional
   ``pop_outgoing_messages()`` hook (see ``src/env/controller.py``).
2. The turn loop calls ``submit_messages(game, sender, outgoing)`` for each
   living seat BEFORE ``TurnExecutor.execute_phase_orders`` of turn T (so
   ``game.turn == T``). ``GameEnv.step(actions, messages=...)`` does this itself.
   Accepted messages are appended to ``game.message_log`` with ``turn_sent = T``.
3. The messages are "delivered at the start of turn T+1": the observation built
   at turn T+1 (``build_observation``) lists them in ``messages_received`` of
   each recipient and in ``messages_sent`` of the sender. Nothing is delivered to
   a recipient who is eliminated by then.

``game.message_log`` (``list[Message]``, oldest first, in submission order) is
part of the saved game (``src/utils/serialization.py``); saves without it load
with an empty log. It is NOT part of ``tests/property/driver.canonical_state``'s
existing keys, so 2-player canonical state is unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..models.game import Game

# Longest accepted text, in characters (Python ``len``). Longer text is truncated
# to its first MAX_MESSAGE_CHARS characters (not rejected).
MAX_MESSAGE_CHARS = 500

# The ``to`` value of an OutgoingMessage that addresses every other living seat.
BROADCAST = "all"


@dataclass(frozen=True)
class OutgoingMessage:
    """What a controller wants to send this turn.

    to:   a seat id ("p1".."p4", not the sender) or BROADCAST ("all").
    text: free text; truncated to MAX_MESSAGE_CHARS on submission. Text that is
          empty after ``str.strip()`` is rejected.
    Written by controllers (humans, LLM players); read by ``submit_messages``.
    """

    to: str
    text: str


@dataclass(frozen=True)
class Message:
    """A message accepted by the engine; immutable record in ``game.message_log``.

    sender:     seat id of the author.
    recipients: seat ids that receive it, in seat order. For a private message a
                single seat; for a broadcast every seat other than the sender
                that was alive when it was submitted.
    broadcast:  True when sent with ``to == BROADCAST``.
    text:       the (possibly truncated) text, at most MAX_MESSAGE_CHARS chars.
    turn_sent:  ``game.turn`` at submission; delivered in turn ``turn_sent + 1``.
    Written by ``submit_messages``; read by observations, trajectory logs, the
    TUI/text display, the LLM memory log and reflect.
    """

    sender: str
    recipients: tuple[str, ...]
    broadcast: bool
    text: str
    turn_sent: int


def submit_messages(game: Game, sender: str, outgoing: Sequence[OutgoingMessage]) -> list[str]:
    """Validate ``outgoing`` from ``sender`` for this turn and record the accepted ones.

    Rules, applied to ``outgoing`` in list order:
    * A sender that is eliminated (or not a seat of this game) sends nothing:
      every message is rejected.
    * If the list contains at least one broadcast, the first broadcast is the
      only message accepted; every other message is rejected.
    * Otherwise at most one message per recipient is accepted (the first one
      that passes the other checks); later messages to the same seat are
      rejected. A recipient that is the
      sender, not a seat of this game, or eliminated is rejected.
    * Text that is empty after strip is rejected; longer than
      MAX_MESSAGE_CHARS is truncated (accepted).
    * Calling it twice for the same sender in the same turn applies the limits
      across both calls (messages already accepted this turn count).

    Accepted messages are appended to ``game.message_log``. Returns one
    human-readable error string per rejected message (empty list when all were
    accepted). Never raises for bad input; never touches RNG streams.
    """
    seats = game.seats
    errors: list[str] = []
    if sender not in seats or not game.is_alive(sender):
        return [f"{sender} cannot send messages (not a living seat)" for _ in outgoing]
    sent_now = [m for m in game.message_log if m.sender == sender and m.turn_sent == game.turn]
    has_broadcast = any(m.broadcast for m in sent_now)
    taken = {r for m in sent_now for r in m.recipients}
    first_broadcast = next((i for i, m in enumerate(outgoing) if m.to == BROADCAST), None)
    for i, msg in enumerate(outgoing):
        text = msg.text[:MAX_MESSAGE_CHARS]
        if first_broadcast is not None and i != first_broadcast:
            errors.append(f"Message to {msg.to} rejected: a broadcast is the only message per turn")
            continue
        if has_broadcast:
            errors.append(f"Message to {msg.to} rejected: you already broadcast this turn")
            continue
        if not text.strip():
            errors.append(f"Message to {msg.to} rejected: empty text")
            continue
        if msg.to == BROADCAST:
            if sent_now:
                errors.append("Broadcast rejected: you already sent a message this turn")
                continue
            recipients = tuple(seat for seat in game.living_seats() if seat != sender)
            if not recipients:
                errors.append("Broadcast rejected: nobody to receive it")
                continue
            broadcast = True
        else:
            if msg.to == sender:
                errors.append("Message rejected: you cannot send a message to yourself")
                continue
            if msg.to not in seats:
                errors.append(f"Message to {msg.to} rejected: not a seat in this game")
                continue
            if not game.is_alive(msg.to):
                errors.append(f"Message to {msg.to} rejected: that seat is eliminated")
                continue
            if msg.to in taken:
                errors.append(f"Message to {msg.to} rejected: one message per recipient per turn")
                continue
            recipients = (msg.to,)
            broadcast = False
        accepted = Message(sender, recipients, broadcast, text, game.turn)
        game.message_log.append(accepted)
        sent_now.append(accepted)
        taken.update(recipients)
        has_broadcast = has_broadcast or broadcast
    return errors


def messages_delivered(game: Game, seat: str) -> list[Message]:
    """Messages delivered to ``seat`` at the start of the current turn.

    Those with ``turn_sent == game.turn - 1`` and ``seat in recipients``, in log
    order. Empty for an eliminated seat.
    """
    if not game.is_alive(seat):
        return []
    return [m for m in game.message_log if m.turn_sent == game.turn - 1 and seat in m.recipients]


def messages_sent_last_turn(game: Game, seat: str) -> list[Message]:
    """Messages ``seat`` sent last turn (``turn_sent == game.turn - 1``), in log order."""
    return [m for m in game.message_log if m.turn_sent == game.turn - 1 and m.sender == seat]


def message_to_dict(message: Message) -> dict[str, Any]:
    """JSON form used in saves, observations dicts and trajectory logs.

    Exactly the keys ``sender`` (str), ``recipients`` (list[str]), ``broadcast``
    (bool), ``text`` (str), ``turn_sent`` (int).
    """
    return {
        "sender": message.sender,
        "recipients": list(message.recipients),
        "broadcast": message.broadcast,
        "text": message.text,
        "turn_sent": message.turn_sent,
    }


def message_from_dict(data: dict[str, Any]) -> Message:
    """Inverse of ``message_to_dict``."""
    return Message(
        sender=data["sender"],
        recipients=tuple(data["recipients"]),
        broadcast=bool(data["broadcast"]),
        text=data["text"],
        turn_sent=int(data["turn_sent"]),
    )
