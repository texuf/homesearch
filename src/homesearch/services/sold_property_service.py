"""Service for monitoring tracked properties for sales."""

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from homesearch.api.redfin_client import RedfinClient
from homesearch.database import Database

logger = logging.getLogger(__name__)


@dataclass
class SoldPropertyInfo:
    """Information about a sold property."""

    property_id: int
    listing_id: str
    address: str
    city: str
    state: str
    zip_code: str
    bedrooms: int
    bathrooms: Optional[float]
    sqft: Optional[int]
    has_pool: bool
    listing_url: Optional[str]

    # Pricing info
    original_list_price: int
    final_list_price: int  # Last list price before sale
    sale_price: int
    sale_date: datetime
    price_changes: list[dict]  # List of {price, date, change_type}

    # Time on market
    days_on_market: int
    first_listed: datetime

    # Qualification info
    amenities_found: int
    amenities_required: int
    amenity_percentage: float
    amenity_details: Optional[dict]

    @property
    def price_diff_from_original(self) -> int:
        """Difference between sale price and original list price."""
        return self.sale_price - self.original_list_price

    @property
    def price_diff_percentage(self) -> float:
        """Percentage difference from original list price."""
        if self.original_list_price == 0:
            return 0.0
        return ((self.sale_price - self.original_list_price) / self.original_list_price) * 100

    @property
    def sold_above_asking(self) -> bool:
        """Whether the property sold above the final asking price."""
        return self.sale_price > self.final_list_price

    @property
    def num_price_changes(self) -> int:
        """Number of price changes during listing."""
        return len([p for p in self.price_changes if p.get("change_type") in ("increase", "decrease")])


class SoldPropertyService:
    """
    Service for monitoring tracked properties and detecting sales.

    Periodically checks properties we've notified about to see if they've sold.
    When a sale is detected, collects all relevant data for notification.
    """

    def __init__(self, redfin_client: RedfinClient, database: Database):
        self.redfin = redfin_client
        self.db = database

    async def check_tracked_properties(self) -> list[SoldPropertyInfo]:
        """
        Check all tracked properties for status changes.

        Returns list of properties that have sold since last check.
        """
        tracked = await self.db.get_tracked_properties()
        sold_properties = []

        logger.info(f"Checking status of {len(tracked)} tracked properties")

        for prop in tracked:
            try:
                sold_info = await self._check_property(prop)
                if sold_info:
                    sold_properties.append(sold_info)
                # Record that we checked this property (regardless of result)
                await self.db.update_status_check(prop["id"])
            except Exception as e:
                logger.error(f"Error checking property {prop['listing_id']}: {e}")
                continue

        logger.info(f"Found {len(sold_properties)} newly sold properties")
        return sold_properties

    async def _check_property(self, prop: dict) -> Optional[SoldPropertyInfo]:
        """Check a single property for sale status."""
        listing_url = prop.get("listing_url")
        property_id = prop["id"]

        if not listing_url:
            # Try to find by address
            status = await self.redfin.get_sold_data(
                prop["address"], prop["city"], prop["state"]
            )
        else:
            status = await self.redfin.check_property_status(listing_url)

        if not status:
            return None

        current_status = status.get("status", "active")
        current_price = status.get("current_price")

        # Record price change if price changed
        if current_price and current_price != prop.get("current_list_price"):
            await self.db.record_price_change(property_id, current_price)

        # Update status in DB
        if current_status != prop.get("status"):
            if current_status == "sold":
                sale_price = status.get("sale_price")
                sale_date_str = status.get("sale_date")
                sale_date = None
                if sale_date_str:
                    try:
                        sale_date = datetime.fromisoformat(sale_date_str.replace("Z", "+00:00"))
                    except ValueError:
                        sale_date = datetime.now()

                await self.db.update_property_status(
                    property_id, "sold", sale_price, sale_date
                )

                # Build sold property info
                return await self._build_sold_info(prop, sale_price, sale_date)
            else:
                await self.db.update_property_status(property_id, current_status)

        return None

    async def _build_sold_info(
        self, prop: dict, sale_price: int, sale_date: Optional[datetime]
    ) -> SoldPropertyInfo:
        """Build a SoldPropertyInfo object with all relevant data."""
        property_id = prop["id"]

        # Get price history
        price_history = await self.db.get_price_history(property_id)

        # Parse dates
        first_listed = prop.get("first_seen_at")
        if isinstance(first_listed, str):
            first_listed = datetime.fromisoformat(first_listed)

        if sale_date is None:
            sale_date = datetime.now()

        # Calculate days on market
        days_on_market = (sale_date - first_listed).days if first_listed else 0

        # Parse amenity details
        amenity_details = None
        if prop.get("amenity_details_json"):
            try:
                amenity_details = json.loads(prop["amenity_details_json"])
            except json.JSONDecodeError:
                pass

        # Format price history for display
        price_changes = [
            {
                "price": p["price"],
                "date": p["recorded_at"].isoformat() if isinstance(p["recorded_at"], datetime) else p["recorded_at"],
                "change_type": p.get("change_type", "unknown"),
            }
            for p in price_history
        ]

        return SoldPropertyInfo(
            property_id=property_id,
            listing_id=prop["listing_id"],
            address=prop["address"],
            city=prop["city"],
            state=prop["state"],
            zip_code=prop["zip_code"],
            bedrooms=prop["bedrooms"],
            bathrooms=prop.get("bathrooms"),
            sqft=prop.get("sqft"),
            has_pool=prop.get("has_pool", False),
            listing_url=prop.get("listing_url"),
            original_list_price=prop.get("original_list_price") or prop["price"],
            final_list_price=prop.get("current_list_price") or prop["price"],
            sale_price=sale_price,
            sale_date=sale_date,
            price_changes=price_changes,
            days_on_market=days_on_market,
            first_listed=first_listed,
            amenities_found=prop.get("amenities_found", 0),
            amenities_required=prop.get("amenities_required", 9),
            amenity_percentage=prop.get("amenity_percentage", 0.0),
            amenity_details=amenity_details,
        )

    async def get_pending_sale_notifications(self) -> list[SoldPropertyInfo]:
        """Get sold properties that haven't been notified yet."""
        sold_rows = await self.db.get_sold_properties_to_notify()
        sold_properties = []

        for row in sold_rows:
            try:
                # Get price history
                price_history = await self.db.get_price_history(row["id"])

                # Parse dates
                first_listed = row.get("first_seen_at")
                if isinstance(first_listed, str):
                    first_listed = datetime.fromisoformat(first_listed)

                sale_date = row.get("sale_date")
                if isinstance(sale_date, str):
                    sale_date = datetime.fromisoformat(sale_date)
                elif sale_date is None:
                    sale_date = datetime.now()

                days_on_market = (sale_date - first_listed).days if first_listed else 0

                # Parse amenity details
                amenity_details = None
                if row.get("amenity_details_json"):
                    try:
                        amenity_details = json.loads(row["amenity_details_json"])
                    except json.JSONDecodeError:
                        pass

                price_changes = [
                    {
                        "price": p["price"],
                        "date": p["recorded_at"].isoformat() if isinstance(p["recorded_at"], datetime) else p["recorded_at"],
                        "change_type": p.get("change_type", "unknown"),
                    }
                    for p in price_history
                ]

                sold_properties.append(SoldPropertyInfo(
                    property_id=row["id"],
                    listing_id=row["listing_id"],
                    address=row["address"],
                    city=row["city"],
                    state=row["state"],
                    zip_code=row["zip_code"],
                    bedrooms=row["bedrooms"],
                    bathrooms=row.get("bathrooms"),
                    sqft=row.get("sqft"),
                    has_pool=row.get("has_pool", False),
                    listing_url=row.get("listing_url"),
                    original_list_price=row.get("original_list_price") or row["price"],
                    final_list_price=row.get("current_list_price") or row["price"],
                    sale_price=row["sale_price"],
                    sale_date=sale_date,
                    price_changes=price_changes,
                    days_on_market=days_on_market,
                    first_listed=first_listed,
                    amenities_found=row.get("amenities_found", 0),
                    amenities_required=row.get("amenities_required", 9),
                    amenity_percentage=row.get("amenity_percentage", 0.0),
                    amenity_details=amenity_details,
                ))
            except Exception as e:
                logger.error(f"Error building sold info for {row.get('listing_id')}: {e}")
                continue

        return sold_properties
