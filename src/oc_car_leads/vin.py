"""Fill in drivetrain, body, fuel and engine from the free NHTSA vPIC VIN decoder (no key).

https://vpic.nhtsa.dot.gov/api/ : batches of up to 50 VINs per request. Only VINs the listing
sites already show are sent; nothing else leaves the app.
"""

from __future__ import annotations

import re
from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import AppConfig
from .db import ListingRow, utcnow
from .log import get_logger

log = get_logger(__name__)

URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVINValuesBatch/"
BATCH = 50
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")

DRIVE = {
    "AWD/All-Wheel Drive": "AWD",
    "4WD/4-Wheel Drive/4x4": "4WD",
    "4x2": "2WD",
    "FWD/Front-Wheel Drive": "FWD",
    "RWD/Rear-Wheel Drive": "RWD",
}


def _clean(value: object) -> str | None:
    text = str(value or "").strip()
    return text if text and text.lower() not in ("not applicable", "0") else None


def details_from_result(result: dict[str, object]) -> dict[str, str | None]:
    drive = _clean(result.get("DriveType"))
    fuel = _clean(result.get("FuelTypePrimary"))
    if _clean(result.get("ElectrificationLevel")) and "HEV" in str(
        result.get("ElectrificationLevel")
    ):
        fuel = (
            "Hybrid" if "PHEV" not in str(result.get("ElectrificationLevel")) else "Plug-in hybrid"
        )
    litres = _clean(result.get("DisplacementL"))
    cylinders = _clean(result.get("EngineCylinders"))
    engine = None
    if litres:
        try:
            engine = f"{float(litres):.1f}L" + (f" {cylinders} cyl" if cylinders else "")
        except ValueError:
            engine = None
    return {
        "drive_type": DRIVE.get(drive or "", drive),
        "body_class": (_clean(result.get("BodyClass")) or "").split("/")[0].split(" [")[0] or None,
        "fuel_type": fuel,
        "engine": engine,
        # "L/LE/XLE" means the VIN alone does not say which; keep the site's trim then.
        "trim": trim if (trim := _clean(result.get("Trim"))) and "/" not in trim else None,
    }


def decode_batch(client: httpx.Client, vins: list[str]) -> dict[str, dict[str, str | None]]:
    response = client.post(URL, data={"format": "json", "data": ";".join(vins)})
    response.raise_for_status()
    decoded = {}
    for result in response.json().get("Results", []):
        vin = str(result.get("VIN") or "").upper()
        if vin:
            decoded[vin] = details_from_result(result)
    return decoded


def enrich_vins(
    session: Session,
    cfg: AppConfig,
    client: httpx.Client | None = None,
    limit: int = 200,
    now: datetime | None = None,
) -> int:
    """Decode VINs not decoded yet. Returns how many listings were updated."""
    rows = session.scalars(
        select(ListingRow)
        .where(ListingRow.vin.is_not(None), ListingRow.vin_decoded_at.is_(None))
        .order_by(ListingRow.lead_score.desc())
        .limit(limit)
    ).all()
    rows = [r for r in rows if r.vin and VIN_RE.match(r.vin.upper())]
    if not rows:
        return 0
    own = client is None
    client = client or httpx.Client(timeout=30, headers={"User-Agent": cfg.file.fetch.user_agent})
    now = now or utcnow()
    updated = 0
    try:
        for start in range(0, len(rows), BATCH):
            chunk = rows[start : start + BATCH]
            try:
                decoded = decode_batch(client, [r.vin.upper() for r in chunk if r.vin])
            except httpx.HTTPError as exc:
                log.warning("vin.decode_failed", error=str(exc))
                break
            for row in chunk:
                details = decoded.get((row.vin or "").upper())
                row.vin_decoded_at = now
                if not details:
                    continue
                row.drive_type = details["drive_type"]
                row.body_class = details["body_class"]
                row.fuel_type = details["fuel_type"]
                row.engine = details["engine"]
                if not row.trim and details["trim"]:
                    row.trim = details["trim"]
                updated += 1
    finally:
        if own:
            client.close()
    log.info("vin.done", updated=updated)
    return updated
