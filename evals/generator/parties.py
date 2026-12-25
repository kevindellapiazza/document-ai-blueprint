"""Fictional suppliers and customers: clearly fake names, invented streets and
generated VAT IDs that follow the national format but belong to no one on purpose."""

import random
from dataclasses import dataclass

SUPPLIERS = {
    "IT": ("Esempio S.r.l.", "Prova Forniture S.r.l.", "Fittizia Servizi S.p.A."),
    "DE": ("Beispiel GmbH", "Muster Handel GmbH", "Testfirma Beispiel KG"),
    "FR": ("Exemple SARL", "Fictif Services SAS", "Exemple Conseil SARL"),
    "ES": ("Ejemplo S.L.", "Ficticia Suministros S.A.", "Ejemplo Servicios S.L."),
    "CH": ("Muster AG", "Esempio Ticino SA", "Beispiel Schweiz GmbH"),
    "BE": ("Voorbeeld BV", "Exemple Belgique SRL", "Voorbeeld Diensten BV"),
    "AT": ("Beispiel Wien GmbH", "Muster Alpen GmbH"),
    "NL": ("Voorbeeld Nederland BV",),
    "PT": ("Exemplo Lda.",),
}
CUSTOMERS = (
    "Example Ltd",
    "Cliente Esempio S.p.A.",
    "Sample Trading Ltd",
    "Acquirente Prova S.r.l.",
    "Example Buyer Ltd",
)
STREETS = {
    "IT": ("Via dell'Esempio", "Via Fittizia", "Corso Prova"),
    "DE": ("Musterstrasse", "Beispielweg"),
    "FR": ("Rue de l'Exemple", "Avenue Fictive"),
    "ES": ("Calle Ejemplo", "Avenida Ficticia"),
    "CH": ("Musterstrasse", "Via Esempio"),
    "BE": ("Voorbeeldstraat", "Rue de l'Exemple"),
    "AT": ("Beispielgasse",),
    "NL": ("Voorbeeldstraat",),
    "PT": ("Rua do Exemplo",),
}
CITIES = {
    "IT": ("Milano", "Torino", "Bologna"),
    "DE": ("Berlin", "Hamburg", "Leipzig"),
    "FR": ("Lyon", "Lille", "Nantes"),
    "ES": ("Madrid", "Valencia", "Sevilla"),
    "CH": ("Lugano", "Bern", "Basel"),
    "BE": ("Gent", "Namur", "Brugge"),
    "AT": ("Wien", "Graz"),
    "NL": ("Utrecht",),
    "PT": ("Porto",),
}


@dataclass(frozen=True)
class Party:
    name: str
    street: str
    postcode: str
    city: str
    country: str  # ISO code
    vat_id: str | None = None  # as printed; None = not printed


def digits(rng: random.Random, count: int) -> str:
    return "".join(rng.choice("0123456789") for _ in range(count))


def postcode(country: str, rng: random.Random) -> str:
    if country in ("CH", "BE", "AT"):
        return str(rng.randint(1000, 9999))
    if country == "NL":
        return f"{rng.randint(1000, 9999)} {rng.choice('ABCDEFGHJK')}{rng.choice('LMNPRSTVWX')}"
    if country == "PT":
        return f"{rng.randint(1000, 9999)}-{digits(rng, 3)}"
    return digits(rng, 5)


def _swiss_suffix(language: str) -> str:
    return "IVA" if language == "it" else "MWST"


def valid_vat_id(country: str, language: str, rng: random.Random) -> str:
    """A VAT ID in the national format, as it is printed on the invoice."""
    makers = {
        "IT": lambda: "IT" + digits(rng, 11),
        "DE": lambda: "DE" + digits(rng, 9),
        "FR": lambda: "FR" + digits(rng, 11),
        "ES": lambda: "ESB" + digits(rng, 8),
        "CH": lambda: (
            f"CHE-{digits(rng, 3)}.{digits(rng, 3)}.{digits(rng, 3)} {_swiss_suffix(language)}"
        ),
        "BE": lambda: f"BE 0{digits(rng, 3)}.{digits(rng, 3)}.{digits(rng, 3)}",
        "AT": lambda: "ATU" + digits(rng, 8),
        "NL": lambda: "NL" + digits(rng, 9) + "B01",
        "PT": lambda: "PT" + digits(rng, 9),
    }
    return makers[country]()


def invalid_vat_id(country: str, language: str, rng: random.Random) -> str:
    """A VAT ID with one digit missing: it does not match the national format."""
    makers = {
        "DE": lambda: "DE" + digits(rng, 8),
        "FR": lambda: "FR" + digits(rng, 10),
        "CH": lambda: f"CHE-{digits(rng, 2)}.{digits(rng, 3)}.{digits(rng, 3)} MWST",
        "IT": lambda: "IT" + digits(rng, 10),
    }
    return makers[country]()


def compact_vat_id(printed: str) -> str:
    """The VAT ID as a reader extracts it: no spaces, dots or dashes, and no
    Swiss language suffix (CHE-123.456.789 MWST -> CHE123456789)."""
    text = printed.replace(" ", "").replace(".", "").replace("-", "").upper()
    if text.startswith("CHE"):
        for suffix in ("MWST", "TVA", "IVA"):
            text = text.removesuffix(suffix)
    return text


def supplier(country: str, vat_id: str | None, rng: random.Random) -> Party:
    return Party(
        name=rng.choice(SUPPLIERS[country]),
        street=f"{rng.choice(STREETS[country])} {rng.randint(1, 120)}",
        postcode=postcode(country, rng),
        city=rng.choice(CITIES[country]),
        country=country,
        vat_id=vat_id,
    )


def customer(country: str, rng: random.Random) -> Party:
    """A domestic customer (same country as the supplier), without a VAT ID, so
    the only VAT ID and country on the invoice belong to the supplier."""
    return Party(
        name=rng.choice(CUSTOMERS),
        street=f"{rng.choice(STREETS[country])} {rng.randint(1, 120)}",
        postcode=postcode(country, rng),
        city=rng.choice(CITIES[country]),
        country=country,
    )
