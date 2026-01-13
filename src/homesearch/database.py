"""SQLite database for persistence."""

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import aiosqlite

from homesearch.models import Amenity, AmenityType, Property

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
    last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_properties_listing_id ON properties(listing_id);
CREATE INDEX IF NOT EXISTS idx_properties_location ON properties(state, city);

-- Track which properties qualified and when we notified
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL REFERENCES properties(id),
    notified_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    amenities_found INTEGER NOT NULL,
    amenities_required INTEGER NOT NULL,
    amenity_percentage REAL NOT NULL,
    email_sent_to TEXT NOT NULL,
    UNIQUE(property_id, DATE(notified_at))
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
        logger.info(f"Connected to database: {self.db_path}")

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
            WHERE property_id = ? AND DATE(notified_at) = ?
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
        await self.conn.execute(
            """
            INSERT INTO notifications (
                property_id, amenities_found, amenities_required,
                amenity_percentage, email_sent_to
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (property_id, amenities_found, amenities_required, percentage, recipients),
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
        ttl_hours: int = 24,
    ) -> None:
        """Cache amenities for a location and type."""
        cache_key = f"{lat:.4f}:{lon:.4f}:{amenity_type.value}:{radius_miles}"
        expires_at = (datetime.now() + timedelta(hours=ttl_hours)).isoformat()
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
