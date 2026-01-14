"""Amenity aggregation service combining OSM, Yelp, Google Places, and SchoolDigger."""

import asyncio
import logging
from typing import Optional, TYPE_CHECKING

from homesearch.api.google_places_client import GooglePlacesClient
from homesearch.api.overpass_client import OverpassClient
from homesearch.api.yelp_client import YelpClient
from homesearch.database import Database
from homesearch.models import Amenity, AmenityResult, AmenityType
from homesearch.services.distance_service import haversine, miles_to_meters

if TYPE_CHECKING:
    from homesearch.api.schooldigger_client import SchoolDiggerClient

logger = logging.getLogger(__name__)


class AmenityService:
    """
    Service for finding amenities near a location.

    Uses a tiered approach:
    1. For schools: Try SchoolDigger first (includes ratings)
    2. Search OpenStreetMap (free, unlimited)
    3. Search Yelp (free, 5000/day)
    4. If all empty, search Google Places (paid backup)

    Results are cached for 1 year (businesses/schools don't change often).
    """

    def __init__(
        self,
        osm_client: OverpassClient,
        yelp_client: YelpClient,
        google_client: Optional[GooglePlacesClient],
        database: Database,
        schooldigger_client: Optional["SchoolDiggerClient"] = None,
        cache_ttl_days: int = 365,
    ):
        self.osm = osm_client
        self.yelp = yelp_client
        self.google = google_client
        self.db = database
        self.schooldigger = schooldigger_client
        self.cache_ttl_days = cache_ttl_days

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

        # Cache results for 1 year (configurable)
        await self.db.cache_amenities(
            lat, lon, amenity_type, radius_miles, amenities, ttl_days=self.cache_ttl_days
        )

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

        For schools:
        1. Try SchoolDigger first (includes ratings)
        2. Fall back to OSM + Yelp if no results

        For other amenities:
        1. OSM + Yelp in parallel (both free)
        2. If both return empty, try Google (paid)
        """
        radius_meters = int(miles_to_meters(radius_miles))

        # For schools, try SchoolDigger first to get ratings
        if amenity_type.is_school and self.schooldigger:
            try:
                schooldigger_results = await self.schooldigger.find_rated_schools(
                    lat, lon, amenity_type, radius_miles
                )
                if schooldigger_results:
                    logger.info(
                        f"Found {len(schooldigger_results)} {amenity_type.value} "
                        f"with ratings from SchoolDigger"
                    )
                    return schooldigger_results
            except Exception as e:
                logger.warning(f"SchoolDigger search failed for {amenity_type}: {e}")

        # Search OSM and Yelp in parallel
        osm_task = self.osm.search_amenities(lat, lon, amenity_type, radius_meters)
        yelp_task = self.yelp.search_amenities(lat, lon, amenity_type, radius_meters)

        results = await asyncio.gather(osm_task, yelp_task, return_exceptions=True)

        all_amenities: list[Amenity] = []
        source_counts = {"OSM": 0, "Yelp": 0}

        for i, result in enumerate(results):
            source = "OSM" if i == 0 else "Yelp"
            if isinstance(result, Exception):
                logger.warning(f"{source} search failed for {amenity_type}: {result}")
            elif isinstance(result, list):
                source_counts[source] = len(result)
                all_amenities.extend(result)

        # Log what each source returned
        if source_counts["OSM"] > 0 or source_counts["Yelp"] > 0:
            logger.debug(
                f"{amenity_type.value}: OSM={source_counts['OSM']}, Yelp={source_counts['Yelp']}"
            )

        # Deduplicate by proximity
        all_amenities = self._deduplicate(all_amenities)

        # If we found results, return them
        if all_amenities:
            logger.debug(
                f"Found {len(all_amenities)} {amenity_type.value} from OSM/Yelp (after dedup)"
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
        Prefer amenities with ratings when deduplicating.
        """
        if not amenities:
            return []

        unique: list[Amenity] = []
        threshold_miles = 0.031  # ~50 meters

        for amenity in amenities:
            is_duplicate = False
            for i, existing in enumerate(unique):
                distance = haversine(
                    amenity.latitude,
                    amenity.longitude,
                    existing.latitude,
                    existing.longitude,
                )
                if distance < threshold_miles:
                    is_duplicate = True
                    # Prefer the one with a rating
                    if amenity.has_rating and not existing.has_rating:
                        unique[i] = amenity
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
        # For schools, prefer rated schools that are still nearby
        if amenity_type.is_school:
            candidates = self._prefer_rated_schools(candidates)

        candidates.sort(key=lambda x: x[0])
        distance, nearest = candidates[0]

        return AmenityResult(
            amenity_type=amenity_type,
            found=True,
            nearest=nearest,
            distance_miles=distance,
        )

    def _prefer_rated_schools(
        self, candidates: list[tuple[float, Amenity]]
    ) -> list[tuple[float, Amenity]]:
        """
        For schools, prefer those with ratings if they're not much farther.

        If a rated school is within 0.5 miles of the nearest unrated school,
        prefer the rated one.
        """
        if not candidates:
            return candidates

        # Separate rated and unrated
        rated = [(d, a) for d, a in candidates if a.has_rating]
        unrated = [(d, a) for d, a in candidates if not a.has_rating]

        if not rated:
            return candidates

        # Get closest rated school
        rated.sort(key=lambda x: x[0])
        closest_rated_dist, closest_rated = rated[0]

        # Get closest overall
        candidates.sort(key=lambda x: x[0])
        closest_dist, _ = candidates[0]

        # If rated school is within 0.5 miles of the closest, prioritize it
        if closest_rated_dist <= closest_dist + 0.5:
            # Move rated schools to front, maintaining distance order
            return rated + unrated

        return candidates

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

        result_dict = {
            amenity_type: result
            for amenity_type, result in zip(AmenityType, results)
        }

        # Log summary
        found_count = sum(1 for r in result_dict.values() if r.found)
        sources = {}
        for r in result_dict.values():
            if r.found and r.nearest:
                source = r.nearest.source
                sources[source] = sources.get(source, 0) + 1

        source_summary = ", ".join(f"{k}={v}" for k, v in sorted(sources.items()))
        logger.info(
            f"Amenity search complete: {found_count}/9 found ({source_summary or 'none'})"
        )

        return result_dict
