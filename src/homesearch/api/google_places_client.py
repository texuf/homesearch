"""Google Places API client (backup for when OSM+Yelp fail)."""

import logging
from typing import Optional

from homesearch.api.base_client import BaseAPIClient, TokenBucketRateLimiter
from homesearch.models import Amenity, AmenityType, AMENITY_SEARCH_CONFIG

logger = logging.getLogger(__name__)


class GooglePlacesClient(BaseAPIClient):
    """
    Client for the Google Places API.

    This is used as a BACKUP when OSM and Yelp don't return results.
    Costs ~$0.032 per nearby search request.

    Requires API key from Google Cloud Console with Places API enabled.
    """

    BASE_URL = "https://maps.googleapis.com/maps/api/place"

    def __init__(self, api_key: str, rate_limiter: TokenBucketRateLimiter):
        super().__init__(self.BASE_URL, rate_limiter)
        self.api_key = api_key

    async def search_amenities(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_meters: int = 3218,  # ~2 miles
    ) -> list[Amenity]:
        """
        Search for amenities near a location using Google Places Nearby Search.

        Args:
            lat: Center latitude
            lon: Center longitude
            amenity_type: Type of amenity to search for
            radius_meters: Search radius in meters

        Returns:
            List of Amenity objects
        """
        config = AMENITY_SEARCH_CONFIG.get(amenity_type, {})
        place_type = config.get("google_type", "")
        keyword = config.get("google_keyword")

        if not place_type:
            logger.warning(f"No Google type configured for {amenity_type}")
            return []

        params = {
            "location": f"{lat},{lon}",
            "radius": radius_meters,
            "type": place_type,
            "key": self.api_key,
        }

        if keyword:
            params["keyword"] = keyword

        try:
            result = await self.get("nearbysearch/json", params=params)

            status = result.get("status")
            if status not in ("OK", "ZERO_RESULTS"):
                logger.error(f"Google Places error: {status} - {result.get('error_message', '')}")
                return []

            return self._parse_results(result, amenity_type)

        except Exception as e:
            logger.error(f"Google Places search failed for {amenity_type}: {e}")
            return []

    def _parse_results(self, data: dict, amenity_type: AmenityType) -> list[Amenity]:
        """Parse Google Places API response into Amenity objects."""
        amenities = []
        results = data.get("results", [])

        for place in results:
            geometry = place.get("geometry", {})
            location = geometry.get("location", {})
            lat = location.get("lat")
            lon = location.get("lng")

            if lat is None or lon is None:
                continue

            name = place.get("name", "Unnamed")
            address = place.get("vicinity")

            amenities.append(
                Amenity(
                    amenity_type=amenity_type,
                    name=name,
                    latitude=lat,
                    longitude=lon,
                    address=address,
                    source="google",
                )
            )

        logger.debug(f"Google found {len(amenities)} {amenity_type.value} amenities")
        return amenities

    async def text_search(
        self,
        query: str,
        lat: Optional[float] = None,
        lon: Optional[float] = None,
        radius_meters: Optional[int] = None,
    ) -> list[dict]:
        """
        Perform a text-based place search.

        More flexible than nearby search but may cost more.

        Args:
            query: Search query (e.g., "yoga studio near Central Park")
            lat: Optional center latitude for location bias
            lon: Optional center longitude for location bias
            radius_meters: Optional search radius

        Returns:
            Raw list of place results
        """
        params = {
            "query": query,
            "key": self.api_key,
        }

        if lat is not None and lon is not None:
            params["location"] = f"{lat},{lon}"
            if radius_meters:
                params["radius"] = radius_meters

        try:
            result = await self.get("textsearch/json", params=params)

            status = result.get("status")
            if status not in ("OK", "ZERO_RESULTS"):
                logger.error(f"Google Text Search error: {status}")
                return []

            return result.get("results", [])

        except Exception as e:
            logger.error(f"Google text search failed for '{query}': {e}")
            return []

    async def get_place_details(self, place_id: str) -> Optional[dict]:
        """
        Get details for a specific place.

        Args:
            place_id: Google Place ID

        Returns:
            Place details dict or None
        """
        params = {
            "place_id": place_id,
            "key": self.api_key,
            "fields": "name,formatted_address,geometry,types,opening_hours,rating",
        }

        try:
            result = await self.get("details/json", params=params)

            status = result.get("status")
            if status != "OK":
                logger.error(f"Google Place Details error: {status}")
                return None

            return result.get("result")

        except Exception as e:
            logger.error(f"Failed to get place details for {place_id}: {e}")
            return None
