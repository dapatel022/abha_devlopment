"""Public look-ups the web pages need without a sign-in (plan WEB task B5).

★ ``GET /api/v1/public/pincodes/{pincode}`` — the point a LAB's location is set from (WD-8: never typed coordinates, no
  map pin). The SAME centroid the lab list uses for a patient's pincode (``geo.pincode_location``). A pincode known only
  approximately (its offices share a placeholder point) is refused for a lab location. PUBLIC: the hosting proxy must
  rate-limit it (README "Public endpoints and the proxy").
"""

from __future__ import annotations

from fastapi import APIRouter, Path
from pydantic import BaseModel

from app.catalogue import geo
from app.db import DbSession
from app.errors import ApiError

router = APIRouter(prefix="/api/v1/public", tags=["public"])


class PincodePoint(BaseModel):
    pincode: str
    latitude: float
    longitude: float


@router.get("/pincodes/{pincode}", response_model=PincodePoint)
async def pincode_point(db: DbSession, pincode: str = Path(pattern=r"^[1-9][0-9]{5}$")):
    """The centre of an Indian pincode (India Post's offices), for a lab's location. 422 ``PINCODE_UNKNOWN`` when the
    network has no location for it (or it was withdrawn); 422 ``PINCODE_APPROXIMATE`` when its location is only
    approximate — a lab must use the pincode of its street."""
    located = await geo.pincode_location(db, pincode)
    if located is None:
        raise ApiError(422, "PINCODE_UNKNOWN", "This pincode has no location on the network yet", "pincode")
    latitude, longitude, approximate = located
    if approximate:
        raise ApiError(422, "PINCODE_APPROXIMATE", "This pincode's location is only approximate; use the pincode of "
                       "the lab's street or ask the network", "pincode")
    return PincodePoint(pincode=pincode, latitude=latitude, longitude=longitude)
