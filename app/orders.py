"""Demo order system: place and track orders. No payment is taken."""
from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field

from app.catalog import load_products, load_store

class OrderRequest(BaseModel):
    product: int
    quantity: int = Field(..., ge=1, le=10)
    shade: str | None = None
    name: str = Field(..., min_length=2, max_length=100)
    address: str = Field(..., min_length=8, max_length=300)
    email: EmailStr
    confirmed: bool


class TrackRequest(BaseModel):
    order_id: str = Field(..., max_length=20)
    email: EmailStr


class StatusUpdate(BaseModel):
    status: Literal["Confirmed", "Processing", "Shipped", "Delivered", "Cancelled"]


def build_router(path: Path, check_rate_limit, require_admin) -> APIRouter:
    router = APIRouter(prefix="/orders")
    lock = threading.Lock()

    def load() -> dict:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def save(orders: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(orders, indent=2), encoding="utf-8")

    def limit(request: Request) -> None:
        check_rate_limit(f"orders:{request.client.host if request.client else 'unknown'}")

    @router.get("/products")
    def products() -> list[dict]:
        return [p for p in load_products() if p["available"]]

    @router.get("/settings")
    def settings_view() -> dict:
        return load_store()["settings"]

    @router.post("")
    def place(req: OrderRequest, request: Request) -> dict:
        limit(request)
        if not req.confirmed:
            raise HTTPException(status_code=400, detail="The order was not confirmed.")
        item = next((p for p in load_products() if p["id"] == req.product and p["available"]), None)
        if not item:
            raise HTTPException(status_code=400, detail="This product is not available right now.")
        name, price = item["name"], round(item["price"] * 100)
        if item["shades"]:
            if req.shade not in item["shades"]:
                raise HTTPException(status_code=400, detail="Please choose a shade.")
            name = f"{name} ({req.shade})"
        subtotal = price * req.quantity
        settings = load_store()["settings"]
        shipping = 0 if subtotal >= round(settings["free_shipping_min"] * 100) else round(settings["shipping_fee"] * 100)
        order_id = "GD-" + secrets.token_hex(4).upper()
        order = {
            "order_id": order_id, "item": name, "quantity": req.quantity,
            "total": f"${(subtotal + shipping) / 100:.2f}", "name": req.name,
            "address": req.address, "email": req.email.lower(), "status": "Confirmed",
            "created": datetime.now(timezone.utc).isoformat(),
        }
        with lock:
            orders = load()
            orders[order_id] = order
            save(orders)
        return {"order_id": order_id, "total": order["total"], "status": order["status"]}

    @router.post("/track")
    def track(req: TrackRequest, request: Request) -> dict:
        limit(request)
        order = load().get(req.order_id.strip().upper())
        # Same answer for a wrong ID and a wrong email, so orders cannot be probed.
        if not order or order["email"] != req.email.lower():
            raise HTTPException(status_code=404, detail="No order matches that order ID and email.")
        return {k: order[k] for k in ("order_id", "item", "quantity", "total", "status")}

    @router.post("/{order_id}/status")
    def set_status(order_id: str, req: StatusUpdate, x_admin_key: str | None = Header(default=None)) -> dict:
        require_admin(x_admin_key)
        with lock:
            orders = load()
            if order_id not in orders:
                raise HTTPException(status_code=404, detail="Order not found.")
            orders[order_id]["status"] = req.status
            save(orders)
        return {"order_id": order_id, "status": req.status}

    return router
