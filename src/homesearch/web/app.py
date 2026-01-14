"""FastAPI web application for viewing tracked properties."""

import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from homesearch.config import get_settings
from homesearch.database import Database

logger = logging.getLogger(__name__)

# Global database instance
db: Optional[Database] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifecycle."""
    global db
    settings = get_settings()
    db = Database(settings.database_path)
    await db.connect()
    logger.info("Web server started, database connected")
    yield
    if db:
        await db.close()
    logger.info("Web server shutting down")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="Home Search",
        description="View tracked properties and their status",
        version="1.0.0",
        lifespan=lifespan,
    )

    # Set up templates
    template_dir = Path(__file__).parent / "templates"
    templates = Jinja2Templates(directory=str(template_dir))

    # Custom template filters
    def format_currency(value):
        if value is None:
            return "N/A"
        return f"${value:,.0f}"

    def format_date(value):
        if value is None:
            return "N/A"
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return value
        return value.strftime("%b %d, %Y")

    def format_percentage(value):
        if value is None:
            return "N/A"
        return f"{value:.0f}%"

    templates.env.filters["currency"] = format_currency
    templates.env.filters["date"] = format_date
    templates.env.filters["percentage"] = format_percentage

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        """Main dashboard showing all tracked properties."""
        properties = await get_all_properties()
        stats = calculate_stats(properties)

        # Get favorite IDs
        favorite_ids = await db.get_favorite_ids() if db else set()

        # Get unique regions (cities/metros) with counts, sorted by count descending
        region_counts = {}
        for p in properties:
            city = p.get("city", "")
            if city:
                region_counts[city] = region_counts.get(city, 0) + 1

        # Sort alphabetically
        regions = sorted(region_counts.items(), key=lambda x: x[0])

        return templates.TemplateResponse(
            "index.html",
            {
                "request": request,
                "properties": properties,
                "stats": stats,
                "regions": regions,  # List of (city, count) tuples
                "favorite_ids": favorite_ids,
            },
        )

    @app.get("/property/{property_id}", response_class=HTMLResponse)
    async def property_detail(request: Request, property_id: int):
        """Detailed view of a single property."""
        prop = await get_property_detail(property_id)
        if not prop:
            return templates.TemplateResponse(
                "error.html",
                {"request": request, "message": "Property not found"},
                status_code=404,
            )

        # Check if favorited
        is_favorited = await db.is_favorited(property_id) if db else False

        return templates.TemplateResponse(
            "property_detail.html",
            {
                "request": request,
                "property": prop,
                "is_favorited": is_favorited,
            },
        )

    @app.post("/api/favorites/{property_id}")
    async def add_favorite(property_id: int):
        """Add a property to favorites."""
        if not db:
            return JSONResponse({"error": "Database not connected"}, status_code=500)
        success = await db.add_favorite(property_id)
        return {"success": success, "favorited": True}

    @app.delete("/api/favorites/{property_id}")
    async def remove_favorite(property_id: int):
        """Remove a property from favorites."""
        if not db:
            return JSONResponse({"error": "Database not connected"}, status_code=500)
        success = await db.remove_favorite(property_id)
        return {"success": success, "favorited": False}

    @app.get("/api/properties")
    async def api_properties():
        """API endpoint returning all properties as JSON."""
        properties = await get_all_properties()
        return {"properties": properties, "count": len(properties)}

    @app.get("/api/properties/{property_id}")
    async def api_property_detail(property_id: int):
        """API endpoint returning a single property as JSON."""
        prop = await get_property_detail(property_id)
        if not prop:
            return {"error": "Property not found"}
        return prop

    return app


async def get_all_properties() -> list[dict]:
    """Fetch all tracked properties with their details (qualifying and non-qualifying)."""
    if not db:
        return []

    query = """
        SELECT
            p.id,
            p.listing_id,
            p.address,
            p.city,
            p.state,
            p.zip_code,
            p.latitude,
            p.longitude,
            p.price,
            p.bedrooms,
            p.bathrooms,
            p.sqft,
            p.has_pool,
            p.listing_url,
            p.photo_url,
            p.original_list_price,
            p.current_list_price,
            p.status,
            p.sale_price,
            p.sale_date,
            p.amenities_found,
            p.amenities_required,
            p.amenity_percentage,
            p.amenity_details_json,
            p.first_seen_at,
            p.last_seen_at,
            p.notified
        FROM properties p
        -- Show all properties (those with amenity data first, then unchecked ones)
        ORDER BY
            CASE WHEN p.amenity_percentage IS NOT NULL THEN 0 ELSE 1 END,
            p.amenity_percentage DESC,
            p.first_seen_at DESC
    """

    rows = await db.fetch_all(query)
    properties = []

    for row in rows:
        prop = dict(row)

        # Determine if property qualifies (None = not checked yet)
        amenities_found = prop.get("amenities_found")
        amenities_required = prop.get("amenities_required")
        if amenities_found is not None and amenities_required is not None:
            prop["qualifies"] = amenities_found >= amenities_required
            prop["checked"] = True
        else:
            prop["qualifies"] = None  # Unknown - not checked
            prop["checked"] = False

        # Parse amenity details
        if prop.get("amenity_details_json"):
            try:
                prop["amenity_details"] = json.loads(prop["amenity_details_json"])
            except json.JSONDecodeError:
                prop["amenity_details"] = {}
        else:
            prop["amenity_details"] = {}

        # Calculate days on market
        first_seen = prop.get("first_seen_at")
        if first_seen:
            if isinstance(first_seen, str):
                first_seen = datetime.fromisoformat(first_seen)

            if prop.get("status") == "sold" and prop.get("sale_date"):
                sale_date = prop["sale_date"]
                if isinstance(sale_date, str):
                    sale_date = datetime.fromisoformat(sale_date)
                prop["days_on_market"] = (sale_date - first_seen).days
            else:
                prop["days_on_market"] = (datetime.now() - first_seen).days
        else:
            prop["days_on_market"] = 0

        # Get price history
        prop["price_history"] = await get_price_history(prop["id"])

        # Extract school ratings from amenity details
        prop["school_ratings"] = extract_school_ratings(prop.get("amenity_details", {}))

        properties.append(prop)

    return properties


async def get_property_detail(property_id: int) -> Optional[dict]:
    """Fetch detailed information about a single property."""
    if not db:
        return None

    query = """
        SELECT
            p.*
        FROM properties p
        WHERE p.id = ?
    """

    row = await db.fetch_one(query, (property_id,))
    if not row:
        return None

    prop = dict(row)

    # Parse amenity details
    if prop.get("amenity_details_json"):
        try:
            prop["amenity_details"] = json.loads(prop["amenity_details_json"])
        except json.JSONDecodeError:
            prop["amenity_details"] = {}
    else:
        prop["amenity_details"] = {}

    # Calculate days on market
    first_seen = prop.get("first_seen_at")
    if first_seen:
        if isinstance(first_seen, str):
            first_seen = datetime.fromisoformat(first_seen)

        if prop.get("status") == "sold" and prop.get("sale_date"):
            sale_date = prop["sale_date"]
            if isinstance(sale_date, str):
                sale_date = datetime.fromisoformat(sale_date)
            prop["days_on_market"] = (sale_date - first_seen).days
        else:
            prop["days_on_market"] = (datetime.now() - first_seen).days
    else:
        prop["days_on_market"] = 0

    # Get price history
    prop["price_history"] = await get_price_history(property_id)

    # Extract school ratings
    prop["school_ratings"] = extract_school_ratings(prop.get("amenity_details", {}))

    return prop


async def get_price_history(property_id: int) -> list[dict]:
    """Fetch price history for a property."""
    if not db:
        return []

    query = """
        SELECT price, recorded_at, change_type
        FROM price_history
        WHERE property_id = ?
        ORDER BY recorded_at ASC
    """

    rows = await db.fetch_all(query, (property_id,))
    return [dict(row) for row in rows]


def extract_school_ratings(amenity_details: dict) -> dict:
    """Extract school ratings from amenity details."""
    ratings = {}
    for amenity_name, details in amenity_details.items():
        if "school" in amenity_name.lower() and details.get("rating"):
            display_name = amenity_name.replace("_", " ").title()
            ratings[display_name] = {
                "rating": details["rating"],
                "name": details.get("name", "Unknown"),
                "distance": details.get("distance"),
                "latitude": details.get("latitude"),
                "longitude": details.get("longitude"),
                "address": details.get("address"),
            }
    return ratings


def calculate_stats(properties: list[dict]) -> dict:
    """Calculate summary statistics for the properties."""
    if not properties:
        return {
            "total": 0,
            "checked": 0,
            "not_checked": 0,
            "qualified": 0,
            "not_qualified": 0,
            "active": 0,
            "pending": 0,
            "sold": 0,
            "with_pool": 0,
            "avg_amenity_percentage": 0,
        }

    total = len(properties)
    checked = sum(1 for p in properties if p.get("checked"))
    not_checked = sum(1 for p in properties if not p.get("checked"))
    qualified = sum(1 for p in properties if p.get("qualifies") is True)
    not_qualified = sum(1 for p in properties if p.get("qualifies") is False)
    active = sum(1 for p in properties if p.get("status") == "active")
    pending = sum(1 for p in properties if p.get("status") == "pending")
    sold = sum(1 for p in properties if p.get("status") == "sold")
    with_pool = sum(1 for p in properties if p.get("has_pool"))

    # Only count properties with amenity data
    checked_props = [p for p in properties if p.get("checked")]
    amenity_pcts = [p.get("amenity_percentage", 0) or 0 for p in checked_props]
    avg_amenity = sum(amenity_pcts) / len(checked_props) if checked_props else 0

    return {
        "total": total,
        "checked": checked,
        "not_checked": not_checked,
        "qualified": qualified,
        "not_qualified": not_qualified,
        "active": active,
        "pending": pending,
        "sold": sold,
        "with_pool": with_pool,
        "avg_amenity_percentage": round(avg_amenity, 1),
    }


# Create app instance for uvicorn
app = create_app()
