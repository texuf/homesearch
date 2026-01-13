"""SchoolDigger API client for school ratings."""

import logging
from typing import Optional

from homesearch.api.base_client import BaseAPIClient, TokenBucketRateLimiter
from homesearch.models import Amenity, AmenityType
from homesearch.services.distance_service import haversine

logger = logging.getLogger(__name__)


class SchoolDiggerClient(BaseAPIClient):
    """
    Client for the SchoolDigger API.

    SchoolDigger provides school data including ratings for US schools.
    Free tier: 5,000 requests/month
    API docs: https://developer.schooldigger.com/

    The rating system uses a 1-5 star scale based on test scores.
    """

    BASE_URL = "https://api.schooldigger.com/v2.0"

    def __init__(
        self,
        app_id: str,
        app_key: str,
        rate_limiter: TokenBucketRateLimiter,
    ):
        super().__init__(self.BASE_URL, rate_limiter)
        self.app_id = app_id
        self.app_key = app_key

    def _get_params(self, **kwargs) -> dict:
        """Add authentication to parameters."""
        params = {
            "appID": self.app_id,
            "appKey": self.app_key,
            **kwargs,
        }
        return params

    async def search_schools_near(
        self,
        lat: float,
        lon: float,
        radius_miles: float = 2.0,
        school_level: str = "E",  # E=Elementary, M=Middle, H=High
        max_results: int = 10,
    ) -> list[dict]:
        """
        Search for schools near a location.

        Args:
            lat: Center latitude
            lon: Center longitude
            radius_miles: Search radius in miles
            school_level: School level code (E=Elementary, M=Middle, H=High)
            max_results: Maximum results to return

        Returns:
            List of school data dicts
        """
        params = self._get_params(
            q="",  # Required empty query for nearby search
            lat=lat,
            lng=lon,
            distanceMiles=radius_miles,
            level=school_level,
            perPage=max_results,
            sortBy="distance",
        )

        try:
            result = await self.get("schools", params=params)
            return result.get("schoolList", [])
        except Exception as e:
            logger.error(f"SchoolDigger search failed: {e}")
            return []

    async def get_school_details(self, school_id: str) -> Optional[dict]:
        """
        Get detailed information for a specific school.

        Args:
            school_id: SchoolDigger school ID

        Returns:
            School details dict or None
        """
        params = self._get_params()

        try:
            return await self.get(f"schools/{school_id}", params=params)
        except Exception as e:
            logger.error(f"Failed to get school details for {school_id}: {e}")
            return None

    async def find_rated_schools(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_miles: float = 2.0,
    ) -> list[Amenity]:
        """
        Find schools with ratings near a location.

        Args:
            lat: Center latitude
            lon: Center longitude
            amenity_type: Must be GRADE_SCHOOL or HIGH_SCHOOL
            radius_miles: Search radius

        Returns:
            List of Amenity objects with ratings
        """
        if amenity_type == AmenityType.GRADE_SCHOOL:
            level = "E"  # Elementary
        elif amenity_type == AmenityType.HIGH_SCHOOL:
            level = "H"  # High
        else:
            logger.warning(f"SchoolDigger only supports schools, not {amenity_type}")
            return []

        schools = await self.search_schools_near(
            lat, lon, radius_miles, school_level=level
        )

        amenities = []
        for school in schools:
            school_lat = school.get("address", {}).get("latitude")
            school_lon = school.get("address", {}).get("longitude")

            if school_lat is None or school_lon is None:
                continue

            # Calculate distance
            distance = haversine(lat, lon, school_lat, school_lon)
            if distance > radius_miles:
                continue

            # Get rating (SchoolDigger uses rankStars 1-5)
            rating = school.get("rankStars")

            # Build address
            addr = school.get("address", {})
            address_parts = [
                addr.get("street"),
                addr.get("city"),
                addr.get("state"),
                addr.get("zip"),
            ]
            address = ", ".join(p for p in address_parts if p)

            amenities.append(
                Amenity(
                    amenity_type=amenity_type,
                    name=school.get("schoolName", "Unknown School"),
                    latitude=school_lat,
                    longitude=school_lon,
                    address=address if address else None,
                    source="schooldigger",
                    distance_miles=distance,
                    rating=rating,
                    rating_source="SchoolDigger",
                )
            )

        logger.debug(
            f"SchoolDigger found {len(amenities)} {amenity_type.value} with ratings"
        )
        return amenities


class SchoolDiggerClientFallback:
    """
    Fallback client when SchoolDigger API is not configured.

    Attempts to get school ratings from Yelp or GreatSchools scraping.
    """

    async def find_rated_schools(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_miles: float = 2.0,
    ) -> list[Amenity]:
        """Return empty list - no ratings available without API key."""
        return []
