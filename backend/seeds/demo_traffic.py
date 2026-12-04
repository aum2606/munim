"""Simulated customers for a demo business, so a presentation has something to show.

Each message goes through the same pipeline as a real one (Playground channel, the real model,
real quotations), so inbox, leads, quotes and metrics fill up the way they would in use. The
customers are invented: say so when you show it. Only demo accounts (@example.com) are accepted,
so invented customers can never be mixed into a real business.

    docker compose -f docker-compose.prod.yml exec api python -m seeds.load
    docker compose -f docker-compose.prod.yml exec api python -m seeds.demo_traffic \\
        demo-printing@example.com

It takes a few minutes and uses about 50 model calls. Running it again adds more.
"""

import asyncio
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime

from app.core.config import Settings, get_settings
from app.core.context import Role, TenantContext
from app.core.errors import ConflictError
from app.db.models import Channel, Direction, QuoteStatus
from app.db.session import SessionMaker, make_engine, make_sessionmaker
from app.repositories.auth import AuthRepository
from app.repositories.chat import ChatRepository
from app.repositories.quotes import QuoteRepository
from app.services.playground import PlaygroundService
from app.services.quotes import QuoteService

Customer = tuple[str, Sequence[str]]  # name, what they write, in order

CUSTOMERS: list[Customer] = [
    (
        "Ramesh Patel",
        ["what is the price of visiting cards?", "I need a quotation for 500 visiting cards"],
    ),
    (
        "Priya Shah",
        [
            "flex banner ka rate kya hai?",
            "mujhe 10x4 feet ka flex banner chahiye, 2 pieces, quotation bhejiye",
        ],
    ),
    ("Mehul Desai", ["સ્ટીકરનો ભાવ શું છે?", "મને 1000 રાઉન્ડ સ્ટીકર માટે ક્વોટેશન જોઈએ છે"]),
    ("Anita Joshi", ["Do you deliver outside the city?", "How long do brochures take to print?"]),
    ("Farhan Shaikh", ["I need a quotation for 2000 A4 brochures"]),
    ("Kavita Mehta", ["what are your working hours?", "do you charge for design?"]),
    (
        "Sanjay Trivedi",
        ["bill book banate ho? 50 set wale ka bhav batao", "20 bill book ka quotation chahiye"],
    ),
    ("Neha Agarwal", ["I want 100 printed mugs for a company event, please send a quotation"]),
    ("Vikram Rana", ["visiting card ka rate bahut zyada hai, kuch discount milega?"]),
    ("Pooja Bhatt", ["do you do embroidery on caps?"]),
    ("Imran Qureshi", ["I need 300 letterheads, quotation please"]),
    ("Jignesh Solanki", ["નમસ્તે", "તમારી દુકાન ક્યારે ખુલ્લી હોય છે?"]),
]

# What the owner does with the quotations, oldest first. The rest wait, to be approved live.
OWNER_ACTIONS = ("accept", "accept", "send", "accept", "send", "reject")

Answer = Callable[[uuid.UUID], Awaitable[bool]]  # given the message id: was it answered?


def _waiter(
    sessionmaker: SessionMaker, ctx: TenantContext, conversations: dict[uuid.UUID, uuid.UUID]
) -> Answer:
    async def answered(message_id: uuid.UUID) -> bool:
        for _ in range(90):
            await asyncio.sleep(1)
            async with sessionmaker() as session:
                messages = await ChatRepository(session, ctx).messages(conversations[message_id])
            if any(m.direction == Direction.OUT and m.reply_to_id == message_id for m in messages):
                return True
        return False

    return answered


async def play(
    sessionmaker: SessionMaker,
    settings: Settings,
    email: str,
    customers: Sequence[Customer] = CUSTOMERS,
    answer: Answer | None = None,
) -> dict[str, int]:
    """Send every customer's messages, then act on the quotations. Returns what happened."""
    if not email.endswith("@example.com"):
        raise ValueError("Simulated customers are only for demo accounts (@example.com)")
    async with sessionmaker() as session:
        owner = await AuthRepository(session).get_user_by_email(email)
    if owner is None:
        raise ValueError(f"No account {email}: run `python -m seeds.load` first")
    ctx = TenantContext(tenant_id=owner.tenant_id, user_id=owner.id, role=Role.OWNER)
    sent_in: dict[uuid.UUID, uuid.UUID] = {}  # message -> conversation
    answer = answer or _waiter(sessionmaker, ctx, sent_in)
    started = datetime.now(UTC)
    done = {"conversations": 0, "messages": 0, "unanswered": 0}

    for name, messages in customers:
        async with sessionmaker() as session:
            chat = ChatRepository(session, ctx)
            conversation = await chat.start_conversation(Channel.PLAYGROUND, name)
            await session.commit()
        done["conversations"] += 1
        for text in messages:
            async with sessionmaker() as session:
                sent = await PlaygroundService(session, ctx, settings).send(conversation.id, text)
                await session.commit()
            sent_in[sent.message_id] = sent.conversation_id
            done["messages"] += 1
            replied = await answer(sent.message_id)
            print(f"{name}: {text[:50]}  ->  {'answered' if replied else 'no reply'}")
            if not replied:  # a person has taken the chat over, or the model is unreachable
                done["unanswered"] += 1
                break

    async with sessionmaker() as session:
        quotes = [
            q for q in await QuoteRepository(session, ctx).browse() if q.created_at >= started
        ]
    quotes.sort(key=lambda q: q.quote_number)
    done |= {"quotations": len(quotes), "accept": 0, "send": 0, "reject": 0}
    for quote, action in zip(quotes, OWNER_ACTIONS, strict=False):
        if quote.status != QuoteStatus.PENDING_APPROVAL:
            continue
        async with sessionmaker() as session:
            service = QuoteService(session, ctx, settings)
            try:
                if action == "reject":
                    await service.reject(quote.id)
                else:
                    await service.approve(quote.id)
                    if action == "accept":
                        await service.mark_accepted(quote.id)
            except ConflictError:  # a line needs the owner's price: leave it for them
                continue
            await session.commit()
        done[action] += 1
    return done


async def main(email: str) -> None:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        done = await play(make_sessionmaker(engine), settings, email)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    finally:
        await engine.dispose()
    print(", ".join(f"{name}: {count}" for name, count in done.items()))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m seeds.demo_traffic demo-printing@example.com")
    asyncio.run(main(sys.argv[1]))
