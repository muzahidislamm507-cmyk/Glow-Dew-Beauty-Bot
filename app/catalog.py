"""One Excel file (store.xlsx) holds products, offers, shipping and store information."""
from __future__ import annotations

import csv
import io
import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "store.xlsx"
COLUMNS = ["id", "name", "category", "price", "offer_price", "offer_until", "size", "best_for",
           "ingredients", "how_to_use", "caution", "shades", "available"]
SETTINGS = ["shipping_fee", "free_shipping_min", "express_fee", "announcement"]


def current_path() -> Path:
    """The client's uploaded file if there is one, else the file from the repository."""
    saved = Path(os.getenv("DATA_DIR", str(DEFAULT_PATH.parent.parent / ".runtime_data")))
    if not saved.is_absolute():
        saved = DEFAULT_PATH.parent.parent / saved
    saved = saved / "store.xlsx"
    return saved if saved.exists() else DEFAULT_PATH


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _money(value: str, label: str) -> float:
    try:
        number = float(value.lstrip("$"))
    except ValueError:
        raise ValueError(f"{label} must be a number") from None
    if not 0 <= number < 100000:
        raise ValueError(f"{label} is out of range")
    return number


def load_store(source=None) -> dict:
    """Read and check the workbook. Raises ValueError with a message the client can act on."""
    try:
        book = load_workbook(source or current_path(), data_only=True)
        sheets = {n: [[_text(c) for c in row] for row in book[n].iter_rows(values_only=True)]
                  for n in ("Products", "Settings", "Info")}
    except Exception as exc:
        raise ValueError("The file must be .xlsx with the sheets Products, Settings and Info.") from exc

    header = sheets["Products"][0] if sheets["Products"] else []
    if not set(COLUMNS) <= set(header):
        raise ValueError("Do not rename or delete the column titles in the Products sheet.")
    products, ids = [], set()
    today = datetime.now(ZoneInfo("America/New_York")).date()
    for line, cells in enumerate(sheets["Products"][1:], start=2):
        if not any(cells):
            continue
        row = dict(zip(header, cells))
        try:
            number, regular = int(row["id"]), _money(row["price"], "price")
            offer = _money(row["offer_price"], "offer_price") if row["offer_price"] else None
            until = row["offer_until"]
            end = datetime.strptime(until, "%Y-%m-%d").date() if until else None
            if not row["name"] or number in ids:
                raise ValueError("name is empty or id is used twice")
            if regular <= 0 or (offer is not None and not 0 < offer < regular):
                raise ValueError("price must be above 0, and offer_price must be lower than price")
        except ValueError as exc:
            raise ValueError(f"Products row {line}: {exc}") from None
        ids.add(number)
        active = offer is not None and (end is None or end >= today)
        products.append({
            **row, "id": number, "price": offer if active else regular, "regular_price": regular,
            "offer_price": offer, "on_offer": active,
            "shades": [s.strip() for s in row["shades"].split(";") if s.strip()],
            "available": row["available"].lower() != "no",
        })
    if not products:
        raise ValueError("The Products sheet has no products.")

    raw = {r[0]: r[1] for r in sheets["Settings"] if len(r) > 1}
    settings = {k: _money(raw.get(k, ""), k) for k in SETTINGS[:3]}
    settings["announcement"] = raw.get("announcement", "")
    info = [(r[0], r[1]) for r in sheets["Info"][1:] if len(r) > 1 and r[0] and r[1]]
    return {"products": products, "settings": settings, "info": info}


def load_products() -> list[dict]:
    return load_store()["products"]


def catalog_text() -> str:
    store = load_store()
    s = store["settings"]
    blocks = [
        f"Shipping (USA): standard shipping costs ${s['shipping_fee']:g}, free on orders of "
        f"${s['free_shipping_min']:g} or more. Express shipping costs ${s['express_fee']:g}."
    ]
    if s["announcement"]:
        blocks.append(f"Current announcement: {s['announcement']}")
    blocks += [f"{topic}: {details}" for topic, details in store["info"]]
    for p in store["products"]:
        price = f"${p['price']:g}"
        if p["on_offer"]:
            price += f" (offer, regular ${p['regular_price']:g}"
            price += f", ends {p['offer_until']})" if p["offer_until"] else ")"
        fields = [("Category", p["category"]), ("Price", price), ("Size", p["size"]),
                  ("Best for", p["best_for"]), ("Key ingredients", p["ingredients"]),
                  ("How to use", p["how_to_use"]), ("Caution", p["caution"]),
                  ("Shades", ", ".join(p["shades"])),
                  ("Available", "yes" if p["available"] else "no, not available now")]
        blocks.append(f"Product: {p['name']}\n" + "\n".join(f"{k}: {v}" for k, v in fields if v))
    return "[Current store information]\n" + "\n\n".join(blocks)
