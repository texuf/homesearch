"""SQLite database for persistence."""

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import aiosqlite

from homesearch.models import Amenity, AmenityType, Property, PropertyQualification

logger = logging.getLogger(__name__)

SCHEMA = """
-- Track all properties we've seen to avoid duplicate notifications
CREATE TABLE IF NOT EXISTS properties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id TEXT UNIQUE NOT NULL,
    address TEXT NOT NULL,
    city TEXT NOT NULL,
    state TEXT NOT NULL,
    zip_code TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    price INTEGER NOT NULL,
    bedrooms INTEGER NOT NULL,
    bathrooms REAL,
    sqft INTEGER,
    has_pool BOOLEAN DEFAULT FALSE,
    listing_url TEXT,
    photo_url TEXT,
    first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- Sale tracking fields
    original_list_price INTEGER,
    current_list_price INTEGER,
    status TEXT DEFAULT 'active',  -- active, pending, sold, off_market
    sale_price INTEGER,
    sale_date TIMESTAMP,
    sale_notified BOOLEAN DEFAULT FALSE,
    notified BOOLEAN DEFAULT FALSE,
    -- Qualification tracking
    amenities_found INTEGER,
    amenities_required INTEGER,
    amenity_percentage REAL,
    amenity_details_json TEXT,
    -- Track whether property has been fully checked (to avoid re-checking)
    amenity_checked BOOLEAN DEFAULT FALSE,
    amenity_check_date TIMESTAMP,
    -- Track when property status was last checked (for sale detection)
    last_status_check TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_properties_listing_id ON properties(listing_id);
CREATE INDEX IF NOT EXISTS idx_properties_location ON properties(state, city);
CREATE INDEX IF NOT EXISTS idx_properties_status ON properties(status);
CREATE INDEX IF NOT EXISTS idx_properties_sale_notified ON properties(sale_notified);

-- Track price history for properties
CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    price INTEGER NOT NULL,
    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    change_type TEXT  -- initial, increase, decrease
);

CREATE INDEX IF NOT EXISTS idx_price_history_property ON price_history(property_id);
CREATE INDEX IF NOT EXISTS idx_price_history_date ON price_history(recorded_at);

-- Track which properties qualified and when we notified
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    notified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    notified_date TEXT NOT NULL,  -- YYYY-MM-DD format for unique constraint
    amenities_found INTEGER NOT NULL,
    amenities_required INTEGER NOT NULL,
    amenity_percentage REAL NOT NULL,
    email_sent_to TEXT NOT NULL,
    UNIQUE(property_id, notified_date)
);

CREATE INDEX IF NOT EXISTS idx_notifications_property ON notifications(property_id);
CREATE INDEX IF NOT EXISTS idx_notifications_date ON notifications(notified_at);

-- Cache amenity search results (TTL managed in code)
CREATE TABLE IF NOT EXISTS amenity_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key TEXT UNIQUE NOT NULL,
    amenity_type TEXT NOT NULL,
    results_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_amenity_cache_key ON amenity_cache(cache_key);
CREATE INDEX IF NOT EXISTS idx_amenity_cache_expires ON amenity_cache(expires_at);

-- Track search progress for resumability
CREATE TABLE IF NOT EXISTS search_progress (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    search_date DATE NOT NULL,
    metro_name TEXT NOT NULL,
    last_page INTEGER DEFAULT 0,
    total_found INTEGER DEFAULT 0,
    completed BOOLEAN DEFAULT FALSE,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP,
    UNIQUE(search_date, metro_name)
);

-- Track Google API usage for cost monitoring
CREATE TABLE IF NOT EXISTS google_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usage_date DATE NOT NULL UNIQUE,
    request_count INTEGER DEFAULT 0
);

-- Track user favorites
CREATE TABLE IF NOT EXISTS favorites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(property_id)
);

CREATE INDEX IF NOT EXISTS idx_favorites_property ON favorites(property_id);
"""


class Database:
    """Async SQLite database wrapper."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._connection: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        """Connect to the database and run migrations."""
        self._connection = await aiosqlite.connect(self.db_path)
        self._connection.row_factory = aiosqlite.Row
        await self._connection.executescript(SCHEMA)
        await self._connection.commit()

        # Run migrations for existing databases
        await self._run_migrations()

        logger.info(f"Connected to database: {self.db_path}")

    async def _run_migrations(self) -> None:
        """Run schema migrations for existing databases."""
        # Add amenity_checked and amenity_check_date columns if they don't exist
        try:
            await self._connection.execute(
                "ALTER TABLE properties ADD COLUMN amenity_checked BOOLEAN DEFAULT FALSE"
            )
            await self._connection.commit()
            logger.info("Added amenity_checked column to properties table")
        except Exception:
            pass  # Column already exists

        try:
            await self._connection.execute(
                "ALTER TABLE properties ADD COLUMN amenity_check_date TIMESTAMP"
            )
            await self._connection.commit()
            logger.info("Added amenity_check_date column to properties table")
        except Exception:
            pass  # Column already exists

        try:
            await self._connection.execute(
                "ALTER TABLE properties ADD COLUMN last_status_check TIMESTAMP"
            )
            await self._connection.commit()
            logger.info("Added last_status_check column to properties table")
        except Exception:
            pass  # Column already exists

    async def close(self) -> None:
        """Close the database connection."""
        if self._connection:
            await self._connection.close()
            self._connection = None

    @property
    def conn(self) -> aiosqlite.Connection:
        """Get the database connection."""
        if self._connection is None:
            raise RuntimeError("Database not connected. Call connect() first.")
        return self._connection

    # General query methods
    async def fetch_all(self, query: str, params: tuple = ()) -> list[aiosqlite.Row]:
        """Execute a query and return all rows."""
        async with self.conn.execute(query, params) as cursor:
            return await cursor.fetchall()

    async def fetch_one(self, query: str, params: tuple = ()) -> Optional[aiosqlite.Row]:
        """Execute a query and return a single row."""
        async with self.conn.execute(query, params) as cursor:
            return await cursor.fetchone()

    # Property methods
    async def get_property_by_listing_id(self, listing_id: str) -> Optional[Property]:
        """Get a property by its listing ID."""
        async with self.conn.execute(
            "SELECT * FROM properties WHERE listing_id = ?", (listing_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return self._row_to_property(row)
        return None

    async def upsert_property(self, prop: Property) -> int:
        """Insert or update a property, returning its database ID."""
        await self.conn.execute(
            """
            INSERT INTO properties (
                listing_id, address, city, state, zip_code, latitude, longitude,
                price, bedrooms, bathrooms, sqft, has_pool, listing_url, photo_url,
                first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(listing_id) DO UPDATE SET
                price = excluded.price,
                last_seen_at = excluded.last_seen_at
            """,
            (
                prop.listing_id,
                prop.address,
                prop.city,
                prop.state,
                prop.zip_code,
                prop.latitude,
                prop.longitude,
                prop.price,
                prop.bedrooms,
                prop.bathrooms,
                prop.sqft,
                prop.has_pool,
                prop.listing_url,
                prop.photo_url,
                prop.first_seen_at.isoformat(),
                datetime.now().isoformat(),
            ),
        )
        await self.conn.commit()

        async with self.conn.execute(
            "SELECT id FROM properties WHERE listing_id = ?", (prop.listing_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row["id"]

    def _row_to_property(self, row: aiosqlite.Row) -> Property:
        """Convert a database row to a Property object."""
        return Property(
            listing_id=row["listing_id"],
            address=row["address"],
            city=row["city"],
            state=row["state"],
            zip_code=row["zip_code"],
            latitude=row["latitude"],
            longitude=row["longitude"],
            price=row["price"],
            bedrooms=row["bedrooms"],
            bathrooms=row["bathrooms"],
            sqft=row["sqft"],
            has_pool=bool(row["has_pool"]),
            listing_url=row["listing_url"],
            photo_url=row["photo_url"],
            first_seen_at=datetime.fromisoformat(row["first_seen_at"]),
        )

    # Notification methods
    async def was_notified_today(self, property_id: int) -> bool:
        """Check if we already sent a notification for this property today."""
        today = date.today().isoformat()
        async with self.conn.execute(
            """
            SELECT 1 FROM notifications
            WHERE property_id = ? AND notified_date = ?
            """,
            (property_id, today),
        ) as cursor:
            return await cursor.fetchone() is not None

    async def record_notification(
        self,
        property_id: int,
        amenities_found: int,
        amenities_required: int,
        percentage: float,
        recipients: str,
    ) -> None:
        """Record that a notification was sent."""
        today = date.today().isoformat()
        await self.conn.execute(
            """
            INSERT INTO notifications (
                property_id, notified_date, amenities_found, amenities_required,
                amenity_percentage, email_sent_to
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (property_id, today, amenities_found, amenities_required, percentage, recipients),
        )
        # Mark property as notified
        await self.conn.execute(
            "UPDATE properties SET notified = TRUE WHERE id = ?",
            (property_id,),
        )
        await self.conn.commit()

    # Amenity cache methods
    async def get_cached_amenities(
        self, lat: float, lon: float, amenity_type: AmenityType, radius_miles: float
    ) -> Optional[list[Amenity]]:
        """Get cached amenities for a location and type."""
        cache_key = f"{lat:.4f}:{lon:.4f}:{amenity_type.value}:{radius_miles}"
        now = datetime.now().isoformat()

        async with self.conn.execute(
            """
            SELECT results_json FROM amenity_cache
            WHERE cache_key = ? AND expires_at > ?
            """,
            (cache_key, now),
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                data = json.loads(row["results_json"])
                return [
                    Amenity(
                        amenity_type=AmenityType(a["amenity_type"]),
                        name=a["name"],
                        latitude=a["latitude"],
                        longitude=a["longitude"],
                        address=a.get("address"),
                        source=a.get("source", "cache"),
                        distance_miles=a.get("distance_miles"),
                        rating=a.get("rating"),
                        rating_source=a.get("rating_source"),
                    )
                    for a in data
                ]
        return None

    async def cache_amenities(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_miles: float,
        amenities: list[Amenity],
        ttl_days: int = 365,
    ) -> None:
        """Cache amenities for a location and type (default 1 year)."""
        cache_key = f"{lat:.4f}:{lon:.4f}:{amenity_type.value}:{radius_miles}"
        expires_at = (datetime.now() + timedelta(days=ttl_days)).isoformat()
        results_json = json.dumps(
            [
                {
                    "amenity_type": a.amenity_type.value,
                    "name": a.name,
                    "latitude": a.latitude,
                    "longitude": a.longitude,
                    "address": a.address,
                    "source": a.source,
                    "distance_miles": a.distance_miles,
                    "rating": a.rating,
                    "rating_source": a.rating_source,
                }
                for a in amenities
            ]
        )

        await self.conn.execute(
            """
            INSERT INTO amenity_cache (cache_key, amenity_type, results_json, expires_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                results_json = excluded.results_json,
                expires_at = excluded.expires_at
            """,
            (cache_key, amenity_type.value, results_json, expires_at),
        )
        await self.conn.commit()

    async def cleanup_expired_cache(self) -> int:
        """Remove expired cache entries. Returns count of deleted rows."""
        now = datetime.now().isoformat()
        cursor = await self.conn.execute(
            "DELETE FROM amenity_cache WHERE expires_at < ?", (now,)
        )
        await self.conn.commit()
        return cursor.rowcount

    # Search progress methods
    async def get_search_progress(
        self, search_date: date, metro_name: str
    ) -> Optional[dict]:
        """Get search progress for a metro area."""
        async with self.conn.execute(
            """
            SELECT last_page, total_found, completed
            FROM search_progress
            WHERE search_date = ? AND metro_name = ?
            """,
            (search_date.isoformat(), metro_name),
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "last_page": row["last_page"],
                    "total_found": row["total_found"],
                    "completed": bool(row["completed"]),
                }
        return None

    async def update_search_progress(
        self,
        search_date: date,
        metro_name: str,
        last_page: int,
        total_found: int,
        completed: bool = False,
    ) -> None:
        """Update search progress for a metro area."""
        await self.conn.execute(
            """
            INSERT INTO search_progress (search_date, metro_name, last_page, total_found, completed, completed_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(search_date, metro_name) DO UPDATE SET
                last_page = excluded.last_page,
                total_found = excluded.total_found,
                completed = excluded.completed,
                completed_at = excluded.completed_at
            """,
            (
                search_date.isoformat(),
                metro_name,
                last_page,
                total_found,
                completed,
                datetime.now().isoformat() if completed else None,
            ),
        )
        await self.conn.commit()

    # Google usage tracking
    async def increment_google_usage(self) -> int:
        """Increment and return today's Google API usage count."""
        today = date.today().isoformat()
        await self.conn.execute(
            """
            INSERT INTO google_usage (usage_date, request_count)
            VALUES (?, 1)
            ON CONFLICT(usage_date) DO UPDATE SET
                request_count = request_count + 1
            """,
            (today,),
        )
        await self.conn.commit()

        async with self.conn.execute(
            "SELECT request_count FROM google_usage WHERE usage_date = ?", (today,)
        ) as cursor:
            row = await cursor.fetchone()
            return row["request_count"]

    async def get_google_usage(self, usage_date: date) -> int:
        """Get Google API usage for a specific date."""
        async with self.conn.execute(
            "SELECT request_count FROM google_usage WHERE usage_date = ?",
            (usage_date.isoformat(),),
        ) as cursor:
            row = await cursor.fetchone()
            return row["request_count"] if row else 0

    # Sale tracking methods
    async def save_qualified_property(self, qualification: PropertyQualification) -> int:
        """Save a qualified property with its amenity details for tracking."""
        prop = qualification.property

        # Build amenity details dict from qualification results
        amenity_details = {}
        for amenity_type, result in qualification.amenity_results.items():
            amenity_details[amenity_type.value] = {
                "found": result.found,
                "distance": result.distance_miles,
                "name": result.nearest.name if result.nearest else None,
                "address": result.nearest.address if result.nearest else None,
                "latitude": result.nearest.latitude if result.nearest else None,
                "longitude": result.nearest.longitude if result.nearest else None,
                "rating": result.nearest.rating if result.nearest else None,
                "rating_source": result.nearest.rating_source if result.nearest else None,
            }

        amenity_json = json.dumps(amenity_details)

        await self.conn.execute(
            """
            INSERT INTO properties (
                listing_id, address, city, state, zip_code, latitude, longitude,
                price, bedrooms, bathrooms, sqft, has_pool, listing_url, photo_url,
                first_seen_at, last_seen_at, original_list_price, current_list_price,
                status, amenities_found, amenities_required, amenity_percentage,
                amenity_details_json, notified
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(listing_id) DO UPDATE SET
                price = excluded.price,
                current_list_price = excluded.price,
                last_seen_at = excluded.last_seen_at,
                amenities_found = excluded.amenities_found,
                amenities_required = excluded.amenities_required,
                amenity_percentage = excluded.amenity_percentage,
                amenity_details_json = excluded.amenity_details_json,
                notified = excluded.notified
            """,
            (
                prop.listing_id,
                prop.address,
                prop.city,
                prop.state,
                prop.zip_code,
                prop.latitude,
                prop.longitude,
                prop.price,
                prop.bedrooms,
                prop.bathrooms,
                prop.sqft,
                prop.has_pool,
                prop.listing_url,
                prop.photo_url,
                prop.first_seen_at.isoformat(),
                datetime.now().isoformat(),
                prop.price,  # original_list_price
                prop.price,  # current_list_price
                "active",
                qualification.amenities_found,
                qualification.amenities_required,
                qualification.percentage,
                amenity_json,
                True,  # notified
            ),
        )
        await self.conn.commit()

        # Record initial price in history
        async with self.conn.execute(
            "SELECT id FROM properties WHERE listing_id = ?", (prop.listing_id,)
        ) as cursor:
            row = await cursor.fetchone()
            property_id = row["id"]

        # Check if we already have an initial price record
        async with self.conn.execute(
            "SELECT 1 FROM price_history WHERE property_id = ? AND change_type = 'initial'",
            (property_id,)
        ) as cursor:
            if not await cursor.fetchone():
                await self.conn.execute(
                    "INSERT INTO price_history (property_id, price, change_type) VALUES (?, ?, 'initial')",
                    (property_id, prop.price),
                )
                await self.conn.commit()

        return property_id

    async def record_price_change(
        self, property_id: int, new_price: int, change_type: str = "update"
    ) -> None:
        """Record a price change for a property."""
        # Get current price
        async with self.conn.execute(
            "SELECT current_list_price FROM properties WHERE id = ?", (property_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                old_price = row["current_list_price"]
                if old_price and old_price != new_price:
                    if new_price > old_price:
                        change_type = "increase"
                    else:
                        change_type = "decrease"

        # Record in price history
        await self.conn.execute(
            """
            INSERT INTO price_history (property_id, price, change_type)
            VALUES (?, ?, ?)
            """,
            (property_id, new_price, change_type),
        )

        # Update current price
        await self.conn.execute(
            "UPDATE properties SET current_list_price = ?, last_seen_at = ? WHERE id = ?",
            (new_price, datetime.now().isoformat(), property_id),
        )
        await self.conn.commit()

    async def get_price_history(self, property_id: int) -> list[dict]:
        """Get price history for a property."""
        async with self.conn.execute(
            """
            SELECT price, recorded_at, change_type
            FROM price_history
            WHERE property_id = ?
            ORDER BY recorded_at ASC
            """,
            (property_id,),
        ) as cursor:
            rows = await cursor.fetchall()
            return [
                {
                    "price": row["price"],
                    "recorded_at": datetime.fromisoformat(row["recorded_at"]),
                    "change_type": row["change_type"],
                }
                for row in rows
            ]

    async def update_property_status(
        self,
        property_id: int,
        status: str,
        sale_price: Optional[int] = None,
        sale_date: Optional[datetime] = None,
    ) -> None:
        """Update property status (active, pending, sold, off_market)."""
        if status == "sold" and sale_price:
            await self.conn.execute(
                """
                UPDATE properties
                SET status = ?, sale_price = ?, sale_date = ?
                WHERE id = ?
                """,
                (status, sale_price, sale_date.isoformat() if sale_date else datetime.now().isoformat(), property_id),
            )
        else:
            await self.conn.execute(
                "UPDATE properties SET status = ? WHERE id = ?",
                (status, property_id),
            )
        await self.conn.commit()

    async def get_tracked_properties(self) -> list[dict]:
        """Get all properties we're tracking that need status checks.

        Returns properties that:
        - Haven't been notified as sold yet
        - Are not already marked as sold (those are handled by get_sold_properties_to_notify)
        - Are not off-market
        - Haven't been checked today (at most once per day)
        - Are at least 24 hours old (don't check brand new listings)
        """
        async with self.conn.execute(
            """
            SELECT id, listing_id, address, city, state, zip_code, latitude, longitude,
                   price, bedrooms, bathrooms, sqft, has_pool, listing_url, photo_url,
                   first_seen_at, original_list_price, current_list_price, status,
                   amenities_found, amenities_required, amenity_percentage, amenity_details_json
            FROM properties
            WHERE sale_notified = FALSE
            AND status NOT IN ('sold', 'off_market')
            AND (last_status_check IS NULL OR date(last_status_check) < date('now'))
            AND first_seen_at < datetime('now', '-24 hours')
            ORDER BY first_seen_at DESC
            """
        ) as cursor:
            rows = await cursor.fetchall()
            return [
                {
                    "id": row["id"],
                    "listing_id": row["listing_id"],
                    "address": row["address"],
                    "city": row["city"],
                    "state": row["state"],
                    "zip_code": row["zip_code"],
                    "latitude": row["latitude"],
                    "longitude": row["longitude"],
                    "price": row["price"],
                    "bedrooms": row["bedrooms"],
                    "bathrooms": row["bathrooms"],
                    "sqft": row["sqft"],
                    "has_pool": bool(row["has_pool"]),
                    "listing_url": row["listing_url"],
                    "photo_url": row["photo_url"],
                    "first_seen_at": datetime.fromisoformat(row["first_seen_at"]),
                    "original_list_price": row["original_list_price"],
                    "current_list_price": row["current_list_price"],
                    "status": row["status"],
                    "amenities_found": row["amenities_found"],
                    "amenities_required": row["amenities_required"],
                    "amenity_percentage": row["amenity_percentage"],
                    "amenity_details_json": row["amenity_details_json"],
                }
                for row in rows
            ]

    async def get_sold_properties_to_notify(self) -> list[dict]:
        """Get sold properties that haven't been notified yet."""
        async with self.conn.execute(
            """
            SELECT id, listing_id, address, city, state, zip_code,
                   price, bedrooms, bathrooms, sqft, has_pool, listing_url,
                   first_seen_at, original_list_price, current_list_price,
                   sale_price, sale_date, amenities_found, amenities_required,
                   amenity_percentage, amenity_details_json
            FROM properties
            WHERE status = 'sold'
            AND sale_notified = FALSE
            AND sale_price IS NOT NULL
            """
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]

    async def mark_sale_notified(self, property_id: int) -> None:
        """Mark a sold property as notified."""
        await self.conn.execute(
            "UPDATE properties SET sale_notified = TRUE WHERE id = ?",
            (property_id,),
        )
        await self.conn.commit()

    async def update_status_check(self, property_id: int) -> None:
        """Record that we checked the status of a property."""
        await self.conn.execute(
            "UPDATE properties SET last_status_check = ? WHERE id = ?",
            (datetime.now().isoformat(), property_id),
        )
        await self.conn.commit()

    async def is_property_checked(self, listing_id: str) -> bool:
        """Check if a property has already been fully checked for amenities."""
        async with self.conn.execute(
            "SELECT amenity_checked FROM properties WHERE listing_id = ?",
            (listing_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return row is not None and bool(row["amenity_checked"])

    async def save_checked_property(
        self,
        prop: Property,
        qualification: PropertyQualification,
    ) -> int:
        """
        Save a property that has been fully checked for amenities.

        This saves both qualifying and non-qualifying properties so we don't
        re-check them in future runs.
        """
        # Build amenity details dict from qualification results
        amenity_details = {}
        for amenity_type, result in qualification.amenity_results.items():
            amenity_details[amenity_type.value] = {
                "found": result.found,
                "distance": result.distance_miles,
                "name": result.nearest.name if result.nearest else None,
                "address": result.nearest.address if result.nearest else None,
                "latitude": result.nearest.latitude if result.nearest else None,
                "longitude": result.nearest.longitude if result.nearest else None,
                "rating": result.nearest.rating if result.nearest else None,
                "rating_source": result.nearest.rating_source if result.nearest else None,
            }

        amenity_json = json.dumps(amenity_details)
        now = datetime.now().isoformat()

        await self.conn.execute(
            """
            INSERT INTO properties (
                listing_id, address, city, state, zip_code, latitude, longitude,
                price, bedrooms, bathrooms, sqft, has_pool, listing_url, photo_url,
                first_seen_at, last_seen_at, original_list_price, current_list_price,
                status, amenities_found, amenities_required, amenity_percentage,
                amenity_details_json, notified, amenity_checked, amenity_check_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(listing_id) DO UPDATE SET
                price = excluded.price,
                current_list_price = excluded.price,
                last_seen_at = excluded.last_seen_at,
                amenities_found = excluded.amenities_found,
                amenities_required = excluded.amenities_required,
                amenity_percentage = excluded.amenity_percentage,
                amenity_details_json = excluded.amenity_details_json,
                notified = CASE WHEN excluded.notified = 1 THEN 1 ELSE notified END,
                amenity_checked = excluded.amenity_checked,
                amenity_check_date = excluded.amenity_check_date
            """,
            (
                prop.listing_id,
                prop.address,
                prop.city,
                prop.state,
                prop.zip_code,
                prop.latitude,
                prop.longitude,
                prop.price,
                prop.bedrooms,
                prop.bathrooms,
                prop.sqft,
                prop.has_pool,
                prop.listing_url,
                prop.photo_url,
                prop.first_seen_at.isoformat(),
                now,
                prop.price,  # original_list_price
                prop.price,  # current_list_price
                "active",
                qualification.amenities_found,
                qualification.amenities_required,
                qualification.percentage,
                amenity_json,
                qualification.qualifies,  # notified only if qualifies
                True,  # amenity_checked
                now,  # amenity_check_date
            ),
        )
        await self.conn.commit()

        async with self.conn.execute(
            "SELECT id FROM properties WHERE listing_id = ?", (prop.listing_id,)
        ) as cursor:
            row = await cursor.fetchone()
            return row["id"]

    # Favorites methods
    async def add_favorite(self, property_id: int) -> bool:
        """Add a property to favorites. Returns True if added, False if already exists."""
        try:
            await self.conn.execute(
                "INSERT INTO favorites (property_id) VALUES (?)",
                (property_id,),
            )
            await self.conn.commit()
            return True
        except Exception:
            return False

    async def remove_favorite(self, property_id: int) -> bool:
        """Remove a property from favorites. Returns True if removed."""
        cursor = await self.conn.execute(
            "DELETE FROM favorites WHERE property_id = ?",
            (property_id,),
        )
        await self.conn.commit()
        return cursor.rowcount > 0

    async def is_favorited(self, property_id: int) -> bool:
        """Check if a property is favorited."""
        async with self.conn.execute(
            "SELECT 1 FROM favorites WHERE property_id = ?",
            (property_id,),
        ) as cursor:
            return await cursor.fetchone() is not None

    async def get_favorite_ids(self) -> set[int]:
        """Get all favorited property IDs."""
        async with self.conn.execute("SELECT property_id FROM favorites") as cursor:
            rows = await cursor.fetchall()
            return {row["property_id"] for row in rows}
