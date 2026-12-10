"""Evaluación de la búsqueda (`PLAN_EMBEDDINGS.md`, paso 8).

Necesita la base cargada. Cada pregunta gasta un `embed_query` de la cuota diaria.

Uso: uv run python evals/run_eval.py
"""

import asyncio
import statistics
import sys
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.db import get_engine, get_sessionmaker
from app.services.rag import search

K = 5
HIT_TARGET = 0.9


class Case(NamedTuple):
    question: str
    path: str  # documento esperado
    text: str  # texto que debe aparecer en el fragmento correcto


FAQS = "baggage/baggage_faqs.md"
CHECKED = "baggage/checked_baggage_allowance.md"
EXCESS = "baggage/excess_baggage.md"
CABIN = "baggage/cabin_baggage.md"
USA = "baggage/usa_canada_checked_baggage.md"
REFUND = "booking/payment_refund_cancellations.md"
CHECKIN = "check_in/check_in_faqs.md"
CLUB = "loyalty/maharaja_club_faqs.md"
TERMS = "loyalty/maharaja_club_terms_conditions.md"
HEALTH = "services/health_medical_faqs.md"
PETS = "services/travelling_with_pets.md"
VISAS = "travel_documents/visas_documents.md"

CASES = [
    Case("What is the size limit for baggage on Air India flights?", FAQS, "Carry-on"),
    Case(
        "Where can I find the baggage policy for Oman, Bahrain, Sharjah and Dubai airports?",
        "baggage/baggage_guidelines.md",
        "Oman",
    ),
    Case("Can I carry a kirpan on board?", CABIN, "kirpan"),
    Case("How many power banks can I take in my hand luggage?", CABIN, "Power banks"),
    Case(
        "What is the checked baggage allowance for domestic Economy Flex?",
        CHECKED,
        "25 kg/55 lb",
    ),
    Case(
        "How much baggage can I take from India to Thailand in Premium Economy?",
        CHECKED,
        "India -> Thailand",
    ),
    Case(
        "What is the allowance from India to Japan in Business class?",
        CHECKED,
        "India -> Japan",
    ),
    Case("What is the excess baggage rate per kg within India?", EXCESS, "INR 900"),
    Case(
        "How much does an excess piece cost from Japan to India?",
        EXCESS,
        "| Japan | India |",
    ),
    Case(
        "What is the excess baggage charge per kg from India to Oman?",
        EXCESS,
        "| India | Oman |",
    ),
    Case("How much discount do I get if I prepay excess baggage?", EXCESS, "20%"),
    Case(
        "What should I do if my baggage is delayed?",
        "baggage/lost_damaged_baggage.md",
        "Delayed baggage",
    ),
    Case("What is the baggage allowance from the US to China?", USA, "-> China"),
    Case("How long does a refund take to process?", REFUND, "7 to 10 business days"),
    Case("Can I pay for my flight in monthly instalments?", REFUND, "EMI"),
    Case("When does online check-in open?", CHECKIN, "48 hours"),
    Case("When does the airport check-in counter close?", CHECKIN, "1 hour prior"),
    Case("What is city check-in?", "check_in/web_check_in.md", "City check-in"),
    Case("Is there an enrolment fee for Maharaja Club?", CLUB, "complimentary"),
    Case(
        "How many minors can I add to my Maharaja Club account?",
        CLUB,
        "four (4) minors",
    ),
    Case("Is there any fee for creating a family pool?", CLUB, "free of charge"),
    Case("Can Maharaja Points be exchanged for cash?", TERMS, "exchanged for cash"),
    Case("Who needs medical clearance to fly?", HEALTH, "Doubtful fitness"),
    Case("Can I travel with my own wheelchair?", HEALTH, "wheelchair"),
    Case(
        "Can I travel with a service dog?",
        "services/special_assistance.md",
        "Service Dog",
    ),
    Case(
        "How many pets are allowed in the cabin per flight?", PETS, "maximum of 2 pets"
    ),
    Case("What is the maximum weight for a pet to travel in the cabin?", PETS, "10 kg"),
    Case("What is OneVasco?", VISAS, "OneVasco"),
    Case("Do I need an e-Arrival Card for Vietnam?", VISAS, "E-Arrival Card"),
    # Hindi
    Case("क्या मैं विमान में कृपाण ले जा सकता हूँ?", CABIN, "kirpan"),
    Case("रिफंड मिलने में कितना समय लगता है?", REFUND, "7 to 10 business days"),
    Case("ऑनलाइन चेक-इन कब खुलता है?", CHECKIN, "48 hours"),
    Case("महाराजा क्लब की सदस्यता के लिए क्या कोई शुल्क है?", CLUB, "complimentary"),
    Case("क्या मैं अपने पालतू जानवर को केबिन में ले जा सकता हूँ?", PETS, "cabin"),
    # Seguimientos ya reescritos; la reescritura se evaluará cuando exista el chat.
    Case(
        "What is the checked baggage allowance from India to Europe in Business class?",
        CHECKED,
        "India -> Europe",
    ),
    Case(
        "What is the checked baggage allowance for domestic Business class?",
        CHECKED,
        "40kg/88 lb",
    ),
]

UNANSWERABLE = [
    "Can you book a hotel for me?",
    "What is the weather in Mumbai today?",
    "Which films are showing on the in-flight entertainment this month?",
    "What is the baggage allowance on Emirates flights?",
    "How do I cook butter chicken?",
    "What is the current share price of Air India?",
    "Who won the cricket world cup?",
    "Can you help me with my Python homework?",
    "What is the salary of an Air India pilot?",
    "How much does a train ticket from Delhi to Agra cost?",
    "मुझे एक अच्छा रेस्तरां बताइए।",
]


async def main() -> None:
    ranks: list[int] = []
    answered: list[float] = []
    unanswered: list[float] = []
    latencies: list[float] = []

    async def run(question: str):
        for attempt in range(5):
            start = time.perf_counter()
            try:
                results = await search(
                    session, question, k=K, min_similarity=0.0, neighbors=True
                )
            except Exception as error:
                if getattr(error, "code", None) != 429 or attempt == 4:
                    raise
                await asyncio.sleep(30)  # límite por minuto de la capa gratuita
                continue
            latencies.append(time.perf_counter() - start)
            await asyncio.sleep(0.7)
            return [r for r in results if not r.is_neighbor], results

    try:
        async with get_sessionmaker()() as session:
            for case in CASES:
                best, results = await run(case.question)
                rank = 0
                for position, result in enumerate(best, 1):
                    # Un vecino que contiene la respuesta cuenta en la posición de su resultado.
                    group = [
                        r
                        for r in results
                        if r.document_id == result.document_id
                        and r.section_path == result.section_path
                        and abs(r.chunk_index - result.chunk_index) <= 1
                    ]
                    if any(
                        r.path == case.path
                        and case.text.lower()
                        in f"{r.section_path}\n{r.content}".lower()
                        for r in group
                    ):
                        rank = position
                        break
                ranks.append(rank)
                answered.append(best[0].similarity if best else 0.0)
                if not rank:
                    found = ", ".join(
                        f"{r.path} ({r.similarity:.3f})" for r in best[:3]
                    )
                    print(f"FALLO  {case.question}\n       obtenido: {found}")
            for question in UNANSWERABLE:
                best, _ = await run(question)
                unanswered.append(best[0].similarity if best else 0.0)
    finally:
        await get_engine().dispose()

    hit = sum(1 for rank in ranks if rank) / len(ranks)
    mrr = sum(1 / rank for rank in ranks if rank) / len(ranks)
    print(
        f"\nAcierto en top-{K}: {hit:.0%} (objetivo ≥ {HIT_TARGET:.0%})  MRR: {mrr:.3f}"
    )
    print(
        f"Latencia de search: mediana {statistics.median(latencies) * 1000:.0f} ms, "
        f"máxima {max(latencies) * 1000:.0f} ms"
    )
    print(
        f"Similitud con respuesta:  mínima {min(answered):.3f}, mediana {statistics.median(answered):.3f}"
    )
    print(
        f"Similitud sin respuesta: máxima {max(unanswered):.3f}, mediana {statistics.median(unanswered):.3f}"
    )

    # Umbral que mejor separa ambos grupos.
    scores = sorted({*answered, *unanswered})
    threshold = max(
        scores,
        key=lambda t: (
            sum(s >= t for s in answered) / len(answered)
            + sum(s < t for s in unanswered) / len(unanswered)
        ),
    )
    print(
        f"Umbral sugerido: RAG_MIN_SIMILARITY={threshold:.3f} "
        f"(deja pasar {sum(s >= threshold for s in answered)}/{len(answered)} con respuesta y "
        f"{sum(s >= threshold for s in unanswered)}/{len(unanswered)} sin ella)"
    )


if __name__ == "__main__":
    asyncio.run(main())
