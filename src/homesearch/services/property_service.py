"""Property search orchestration service."""

import logging
from datetime import date
from typing import AsyncGenerator

from homesearch.api.redfin_client import RedfinClient
from homesearch.config import Settings
from homesearch.database import Database
from homesearch.models import MetroArea, Property

logger = logging.getLogger(__name__)

# Redfin region IDs for major cities (to avoid scraping city pages)
# These can be found by inspecting Redfin network requests
REDFIN_REGION_IDS = {
    "New York": 30749,
    "Los Angeles": 11203,
    "Chicago": 17426,
    "Dallas": 30794,
    "Houston": 13158,
    "Washington": 12839,
    "Philadelphia": 40468,
    "Miami": 11458,
    "Atlanta": 10313,
    "Boston": 1826,
    "Phoenix": 14240,
    "San Francisco": 17151,
    "Riverside": 15022,
    "Detroit": 17762,
    "Seattle": 16163,
    "Minneapolis": 11591,
    "San Diego": 13654,
    "Tampa": 24113,
    "Denver": 5155,
    "Saint Louis": 805,
    "Baltimore": 2868,
    "Orlando": 15818,
    "Charlotte": 3105,
    "San Antonio": 17986,
    "Portland": 14734,
    "Sacramento": 7499,
    "Pittsburgh": 14753,
    "Austin": 30818,
    "Las Vegas": 10201,
    "Cincinnati": 4286,
    "Kansas City": 9545,
    "Columbus": 17700,
    "Indianapolis": 8834,
    "Cleveland": 17657,
    "San Jose": 17420,
    "Nashville": 26508,
    "Virginia Beach": 18315,
    "Providence": 6910,
    "Milwaukee": 11544,
    "Jacksonville": 6846,
    "Memphis": 24358,
    "Oklahoma City": 15050,
    "Louisville": 16228,
    "Richmond": 15098,
    "New Orleans": 12247,
    "Hartford": 8098,
    "Salt Lake City": 15376,
    "Birmingham": 1655,
    "Buffalo": 2270,
    "Raleigh": 21597,
}

# Top US metro areas with bounding boxes
# Format: (name, state, min_lat, max_lat, min_lng, max_lng, priority)
# Priority: lower = searched first
TOP_METROS = [
    MetroArea("New York", "NY", 40.4774, 41.0293, -74.2591, -73.7002, 1),
    MetroArea("Los Angeles", "CA", 33.7037, 34.3373, -118.6682, -117.6462, 2),
    MetroArea("Chicago", "IL", 41.6445, 42.0230, -88.2631, -87.5245, 3),
    MetroArea("Dallas", "TX", 32.5452, 33.2167, -97.5039, -96.4636, 4),
    MetroArea("Houston", "TX", 29.5233, 30.1107, -95.7897, -94.9896, 5),
    MetroArea("Washington", "DC", 38.7916, 39.1247, -77.2995, -76.9094, 6),
    MetroArea("Philadelphia", "PA", 39.8670, 40.1379, -75.2802, -74.9558, 7),
    MetroArea("Miami", "FL", 25.5584, 26.0107, -80.4872, -80.1186, 8),
    MetroArea("Atlanta", "GA", 33.6479, 33.9869, -84.5512, -84.2893, 9),
    MetroArea("Boston", "MA", 42.2279, 42.3969, -71.1912, -70.9235, 10),
    MetroArea("Phoenix", "AZ", 33.2902, 33.7490, -112.3240, -111.7891, 11),
    MetroArea("San Francisco", "CA", 37.6398, 37.8324, -122.5275, -122.3512, 12),
    MetroArea("Riverside", "CA", 33.8365, 34.1178, -117.5714, -117.1561, 13),
    MetroArea("Detroit", "MI", 42.2551, 42.4506, -83.2878, -82.9105, 14),
    MetroArea("Seattle", "WA", 47.4919, 47.7341, -122.4597, -122.2244, 15),
    MetroArea("Minneapolis", "MN", 44.8902, 45.0512, -93.3829, -93.1937, 16),
    MetroArea("San Diego", "CA", 32.5343, 33.1140, -117.2822, -116.9081, 17),
    MetroArea("Tampa", "FL", 27.8214, 28.1713, -82.7378, -82.3454, 18),
    MetroArea("Denver", "CO", 39.6144, 39.9142, -105.1098, -104.7092, 19),
    MetroArea("Saint Louis", "MO", 38.5349, 38.7747, -90.4428, -90.1666, 20),
    MetroArea("Baltimore", "MD", 39.2018, 39.3718, -76.7114, -76.5294, 21),
    MetroArea("Orlando", "FL", 28.3535, 28.6155, -81.5085, -81.2235, 22),
    MetroArea("Charlotte", "NC", 35.0923, 35.3273, -80.9431, -80.7131, 23),
    MetroArea("San Antonio", "TX", 29.2795, 29.5755, -98.6528, -98.3528, 24),
    MetroArea("Portland", "OR", 45.4315, 45.6095, -122.8365, -122.4765, 25),
    MetroArea("Sacramento", "CA", 38.4375, 38.6855, -121.5594, -121.3594, 26),
    MetroArea("Pittsburgh", "PA", 40.3616, 40.5016, -80.0945, -79.8745, 27),
    MetroArea("Austin", "TX", 30.1135, 30.5135, -97.9384, -97.5384, 28),
    MetroArea("Las Vegas", "NV", 35.9279, 36.3279, -115.3151, -114.9151, 29),
    MetroArea("Cincinnati", "OH", 39.0539, 39.2039, -84.6201, -84.3701, 30),
    MetroArea("Kansas City", "MO", 38.8964, 39.1964, -94.7213, -94.4213, 31),
    MetroArea("Columbus", "OH", 39.8628, 40.1128, -83.1022, -82.8022, 32),
    MetroArea("Indianapolis", "IN", 39.6328, 39.8828, -86.2980, -86.0480, 33),
    MetroArea("Cleveland", "OH", 41.3653, 41.5653, -81.8049, -81.5549, 34),
    MetroArea("San Jose", "CA", 37.1835, 37.4335, -122.0457, -121.7457, 35),
    MetroArea("Nashville", "TN", 35.9787, 36.2787, -86.9081, -86.6081, 36),
    MetroArea("Virginia Beach", "VA", 36.7328, 36.9328, -76.1185, -75.9185, 37),
    MetroArea("Providence", "RI", 41.7732, 41.8732, -71.4685, -71.3685, 38),
    MetroArea("Milwaukee", "WI", 42.9220, 43.1220, -88.0623, -87.8623, 39),
    MetroArea("Jacksonville", "FL", 30.1945, 30.4445, -81.7887, -81.5387, 40),
    MetroArea("Memphis", "TN", 35.0174, 35.2674, -90.1487, -89.8987, 41),
    MetroArea("Oklahoma City", "OK", 35.3731, 35.6231, -97.6562, -97.4062, 42),
    MetroArea("Louisville", "KY", 38.1281, 38.3281, -85.8518, -85.6018, 43),
    MetroArea("Richmond", "VA", 37.4604, 37.6104, -77.5536, -77.3536, 44),
    MetroArea("New Orleans", "LA", 29.8614, 30.0614, -90.1401, -89.9401, 45),
    MetroArea("Hartford", "CT", 41.7132, 41.8632, -72.7572, -72.6072, 46),
    MetroArea("Salt Lake City", "UT", 40.6993, 40.8493, -112.0011, -111.8011, 47),
    MetroArea("Birmingham", "AL", 33.4207, 33.6207, -86.9081, -86.7081, 48),
    MetroArea("Buffalo", "NY", 42.8364, 42.9864, -78.9267, -78.7767, 49),
    MetroArea("Raleigh", "NC", 35.7096, 35.9096, -78.7496, -78.5496, 50),
]


class PropertyService:
    """
    Service for orchestrating nationwide property searches.

    Uses a rotation strategy to cover all metros:
    - Top 10 metros: searched daily (highest activity)
    - Metros 11-30: rotated, ~10 per day
    - Metros 31-50: rotated, ~10 per day

    This ensures all 50 metros are covered within a week.
    """

    def __init__(
        self,
        redfin_client: RedfinClient,
        database: Database,
        settings: Settings,
    ):
        self.redfin = redfin_client
        self.db = database
        self.settings = settings

    async def search_daily(self) -> AsyncGenerator[Property, None]:
        """
        Run the daily search across metros.

        Yields properties as they are found to allow processing in a stream.
        """
        today = date.today()
        day_of_week = today.weekday()  # 0 = Monday, 6 = Sunday

        # Phase 1: Always search top 10 metros
        for metro in TOP_METROS[:10]:
            async for prop in self._search_metro(metro, today):
                yield prop

        # Phase 2: Rotate through metros 11-30
        # ~3 per day to cover all 20 in a week
        start_idx = 10 + (day_of_week * 3)
        end_idx = min(start_idx + 3, 30)
        for metro in TOP_METROS[start_idx:end_idx]:
            async for prop in self._search_metro(metro, today):
                yield prop

        # Phase 3: Rotate through metros 31-50
        # ~3 per day to cover all 20 in a week
        start_idx = 30 + (day_of_week * 3)
        end_idx = min(start_idx + 3, 50)
        for metro in TOP_METROS[start_idx:end_idx]:
            async for prop in self._search_metro(metro, today):
                yield prop

    async def _search_metro(
        self, metro: MetroArea, search_date: date
    ) -> AsyncGenerator[Property, None]:
        """
        Search a single metro area for properties.

        Handles pagination and progress tracking.
        """
        # Check if already completed today
        progress = await self.db.get_search_progress(search_date, metro.name)
        if progress and progress["completed"]:
            logger.debug(f"Skipping {metro.name} - already completed today")
            return

        logger.info(f"Searching {metro.name}, {metro.state_code}")

        try:
            # Get pre-configured region ID if available
            region_id = REDFIN_REGION_IDS.get(metro.name)

            # Use city search with region ID (avoids scraping city pages)
            properties = await self.redfin.search_city(
                city=metro.name,
                state=metro.state_code,
                min_price=0,
                max_price=self.settings.max_price,
                min_beds=self.settings.min_bedrooms,
                region_id=region_id,
            )

            total_found = len(properties)
            logger.info(f"Found {total_found} properties in {metro.name}")

            for prop in properties:
                # Check if we've seen this property before
                existing = await self.db.get_property_by_listing_id(prop.listing_id)
                if existing:
                    # Update last seen time
                    await self.db.upsert_property(prop)
                    continue

                # New property - save and yield
                await self.db.upsert_property(prop)
                yield prop

            # Mark search as completed
            await self.db.update_search_progress(
                search_date, metro.name, 0, total_found, completed=True
            )

        except Exception as e:
            logger.error(f"Error searching {metro.name}: {e}")
            # Still mark progress to avoid infinite retries
            await self.db.update_search_progress(
                search_date, metro.name, 0, 0, completed=False
            )

    async def search_single_metro(self, metro_name: str) -> list[Property]:
        """
        Search a single metro by name (for testing).

        Args:
            metro_name: Name of the metro to search (e.g., "New York")

        Returns:
            List of properties found
        """
        metro = next((m for m in TOP_METROS if m.name == metro_name), None)
        if not metro:
            logger.error(f"Metro not found: {metro_name}")
            return []

        properties = []
        async for prop in self._search_metro(metro, date.today()):
            properties.append(prop)
        return properties
