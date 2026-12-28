"""Password-protected page where the client changes prices and offers or uploads the Excel file."""
from __future__ import annotations

import hmac
import io
import os
import threading
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse
from openpyxl import load_workbook
from pydantic import BaseModel

from app.catalog import current_path, load_store

PAGE = Path(__file__).resolve().parent.parent / "static" / "admin.html"
EDITABLE = ["price", "offer_price", "offer_until", "available"]


class Change(BaseModel):
    id: int
    price: str
    offer_price: str = ""
    offer_until: str = ""
    available: str = "yes"


def build_admin_router(data_dir: Path, check_rate_limit) -> APIRouter:
    router = APIRouter(prefix="/admin")
    lock = threading.Lock()

    def check(request: Request, password: str | None) -> None:
        check_rate_limit(f"admin:{request.client.host if request.client else 'unknown'}")
        expected = os.getenv("ADMIN_PASSWORD", "")
        if len(expected) < 12:
            raise HTTPException(503, "Set ADMIN_PASSWORD (12 or more characters) on the server.")
        if not password or not hmac.compare_digest(password.encode(), expected.encode()):
            raise HTTPException(401, "Wrong password.")

    def save(content: bytes) -> None:
        try:
            load_store(io.BytesIO(content))  # a bad file never replaces the good one
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        data_dir.mkdir(parents=True, exist_ok=True)
        temporary = data_dir / "store.tmp"
        temporary.write_bytes(content)
        temporary.replace(data_dir / "store.xlsx")

    @router.get("")
    def page() -> FileResponse:
        return FileResponse(PAGE)

    @router.get("/products")
    def products(request: Request, x_password: str | None = Header(default=None)) -> list[dict]:
        check(request, x_password)
        return load_store()["products"]

    @router.get("/excel")
    def download(request: Request, x_password: str | None = Header(default=None)) -> FileResponse:
        check(request, x_password)
        return FileResponse(current_path(), filename="store.xlsx")

    @router.post("/excel")
    async def upload(request: Request, x_password: str | None = Header(default=None)) -> dict:
        check(request, x_password)
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > 1_000_000:
                raise HTTPException(413, "The file is larger than 1 MB.")
        with lock:
            save(bytes(content))
        return {"message": "Saved. The new information is live."}

    @router.post("/prices")
    def prices(changes: list[Change], request: Request, x_password: str | None = Header(default=None)) -> dict:
        check(request, x_password)
        with lock:
            book = load_workbook(current_path())
            sheet = book["Products"]
            column = {c.value: c.column for c in sheet[1]}
            wanted = {c.id: c for c in changes}
            for row in range(2, sheet.max_row + 1):
                number = sheet.cell(row, column["id"]).value
                if number is not None and int(number) in wanted:
                    for key in EDITABLE:
                        value = getattr(wanted[int(number)], key).strip()
                        sheet.cell(row, column[key]).value = value or None
            out = io.BytesIO()
            book.save(out)
            save(out.getvalue())
        return {"message": "Saved. The new prices are live."}

    return router
