"""The demo traffic script goes through the real pipeline and only touches demo accounts."""

import json
import uuid
from dataclasses import replace

import pytest

from app.core.config import Settings
from app.db.models import QuoteStatus
from app.db.session import SessionMaker
from app.jobs.handlers import build_handlers
from app.jobs.worker import process_batch
from app.llm.embedder import FakeEmbedder
from app.llm.fake import FakeLLM
from app.repositories.quotes import QuoteRepository
from seeds.data import PRINTING
from seeds.demo_traffic import play
from seeds.load import load_business
from tests.conftest import PASSWORD, unique_email
from tests.helpers import quote_router


async def test_a_simulated_customer_gets_a_quotation_the_owner_has_accepted(
    sessionmaker: SessionMaker, settings: Settings
) -> None:
    quick = settings.model_copy(update={"debounce_seconds": 0})
    email = unique_email()
    ctx = await load_business(sessionmaker, replace(PRINTING, owner_email=email), PASSWORD, quick)
    assert ctx is not None
    llm = FakeLLM(
        [
            quote_router(),
            json.dumps(
                {
                    "category": "printing",
                    "filled": {"item_type": "visiting card", "quantity": 500},
                    "questions": [],
                    "unknown_slots": [],
                }
            ),
            json.dumps(
                {
                    "lines": [{"sku": "VC-STD", "description": "Visiting card", "quantity": 500}],
                    "unmapped": [],
                }
            ),
        ]
    )
    handlers = build_handlers(FakeEmbedder(), quick, llm)

    async def answer(_: uuid.UUID) -> bool:
        while await process_batch(sessionmaker, handlers, limit=100):  # the database is shared
            pass
        return True

    await answer(uuid.uuid4())  # index the catalogue first
    done = await play(sessionmaker, quick, email, [("Ramesh", ["500 visiting cards"])], answer)

    assert (done["conversations"], done["messages"], done["quotations"]) == (1, 1, 1)
    assert done["accept"] == 1
    async with sessionmaker() as session:
        (quote,) = await QuoteRepository(session, ctx).browse()
    assert (
        quote.status == QuoteStatus.ACCEPTED and quote.total_paise == 138700
    )  # with the 500+ tier rate, plus GST


async def test_it_refuses_a_real_business_and_an_unknown_demo_account(
    sessionmaker: SessionMaker, settings: Settings
) -> None:
    with pytest.raises(ValueError, match="only for demo accounts"):
        await play(sessionmaker, settings, "owner@gmail.com", [])
    with pytest.raises(ValueError, match="seeds.load"):
        await play(sessionmaker, settings, "nobody@example.com", [])
