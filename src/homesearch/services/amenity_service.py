"""Amenity aggregation service combining OSM, Yelp, and Google Places."""

import asyncio
import logging
from typing import Optional

from homesearch.api.google_places_client import GooglePlacesClient
from homesearch.api.overpass_client import OverpassClient
from homesearch.api.yelp_client import YelpClient
from homesearch.database import Database
from homesearch.models import Amenity, AmenityResult, AmenityType
from homesearch.services.distance_service import haversine, miles_to_meters

logger = logging.getLogger(__name__)


class AmenityService:
    """
    Service for finding amenities near a location.

    Uses a tiered approach:
    1. Search OpenStreetMap (free, unlimited)
    2. Search Yelp (free, 5000/day)
    3. If both empty, search Google Places (paid backup)

    Results are cached for 24 hours.
    """

    def __init__(
        self,
        osm_client: OverpassClient,
        yelp_client: YelpClient,
        google_client: Optional[GooglePlacesClient],
        database: Database,
    ):
        self.osm = osm_client
        self.yelp = yelp_client
        self.google = google_client
        self.db = database

    async def find_amenity(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_miles: float = 2.0,
    ) -> AmenityResult:
        """
        Find the nearest amenity of a given type within the radius.

        Args:
            lat: Center latitude
            lon: Center longitude
            amenity_type: Type of amenity to find
            radius_miles: Search radius in miles

        Returns:
            AmenityResult with found status and nearest amenity
        """
        # Check cache first
        cached = await self.db.get_cached_amenities(lat, lon, amenity_type, radius_miles)
        if cached is not None:
            # Filter to those within radius and find nearest
            return self._find_nearest(lat, lon, amenity_type, cached, radius_miles)

        # Search using tiered approach
        amenities = await self._tiered_search(lat, lon, amenity_type, radius_miles)

        # Cache results
        await self.db.cache_amenities(lat, lon, amenity_type, radius_miles, amenities)

        return self._find_nearest(lat, lon, amenity_type, amenities, radius_miles)

    async def _tiered_search(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_miles: float,
    ) -> list[Amenity]:
        """
        Search for amenities using tiered approach.

        1. OSM + Yelp in parallel (both free)
        2. If both return empty, try Google (paid)
        """
        radius_meters = int(miles_to_meters(radius_miles))

        # Search OSM and Yelp in parallel
        osm_task = self.osm.search_amenities(lat, lon, amenity_type, radius_meters)
        yelp_task = self.yelp.search_amenities(lat, lon, amenity_type, radius_meters)

        results = await asyncio.gather(osm_task, yelp_task, return_exceptions=True)

        all_amenities: list[Amenity] = []

        for i, result in enumerate(results):
            source = "OSM" if i == 0 else "Yelp"
            if isinstance(result, Exception):
                logger.warning(f"{source} search failed for {amenity_type}: {result}")
            elif isinstance(result, list):
                all_amenities.extend(result)

        # Deduplicate by proximity
        all_amenities = self._deduplicate(all_amenities)

        # If we found results, return them
        if all_amenities:
            logger.debug(
                f"Found {len(all_amenities)} {amenity_type.value} from OSM/Yelp"
            )
            return all_amenities

        # Fallback to Google if available
        if self.google:
            logger.info(
                f"No {amenity_type.value} found in OSM/Yelp, falling back to Google"
            )
            try:
                # Track Google usage
                usage = await self.db.increment_google_usage()
                logger.info(f"Google API usage today: {usage}")

                google_results = await self.google.search_amenities(
                    lat, lon, amenity_type, radius_meters
                )
                if google_results:
                    logger.debug(
                        f"Found {len(google_results)} {amenity_type.value} from Google"
                    )
                    return google_results
            except Exception as e:
                logger.error(f"Google fallback failed for {amenity_type}: {e}")

        return []

    def _deduplicate(self, amenities: list[Amenity]) -> list[Amenity]:
        """
        Deduplicate amenities by geographic proximity.

        Two amenities within 50 meters are considered the same place.
        """
        if not amenities:
            return []

        unique: list[Amenity] = []
        threshold_miles = 0.031  # ~50 meters

        for amenity in amenities:
            is_duplicate = False
            for existing in unique:
                distance = haversine(
                    amenity.latitude,
                    amenity.longitude,
                    existing.latitude,
                    existing.longitude,
                )
                if distance < threshold_miles:
                    is_duplicate = True
                    break
            if not is_duplicate:
                unique.append(amenity)

        return unique

    def _find_nearest(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        amenities: list[Amenity],
        radius_miles: float,
    ) -> AmenityResult:
        """Find the nearest amenity within the radius."""
        if not amenities:
            return AmenityResult(
                amenity_type=amenity_type,
                found=False,
                nearest=None,
                distance_miles=None,
            )

        # Calculate distances and filter to within radius
        candidates = []
        for amenity in amenities:
            distance = haversine(lat, lon, amenity.latitude, amenity.longitude)
            if distance <= radius_miles:
                amenity.distance_miles = distance
                candidates.append((distance, amenity))

        if not candidates:
            return AmenityResult(
                amenity_type=amenity_type,
                found=False,
                nearest=None,
                distance_miles=None,
            )

        # Sort by distance and get nearest
        candidates.sort(key=lambda x: x[0])
        distance, nearest = candidates[0]

        return AmenityResult(
            amenity_type=amenity_type,
            found=True,
            nearest=nearest,
            distance_miles=distance,
        )

    async def find_all_amenities(
        self,
        lat: float,
        lon: float,
        radius_miles: float = 2.0,
    ) -> dict[AmenityType, AmenityResult]:
        """
        Find all 9 amenity types near a location.

        Args:
            lat: Center latitude
            lon: Center longitude
            radius_miles: Search radius in miles

        Returns:
            Dict mapping amenity type to search result
        """
        # Search for all amenity types in parallel
        tasks = [
            self.find_amenity(lat, lon, amenity_type, radius_miles)
            for amenity_type in AmenityType
        ]

        results = await asyncio.gather(*tasks)

        return {
            amenity_type: result
            for amenity_type, result in zip(AmenityType, results)
        }
