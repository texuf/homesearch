"""Yelp Fusion API client for business/amenity data."""

import logging
from typing import Optional

from homesearch.api.base_client import BaseAPIClient, TokenBucketRateLimiter
from homesearch.models import Amenity, AmenityType, AMENITY_SEARCH_CONFIG

logger = logging.getLogger(__name__)


class YelpClient(BaseAPIClient):
    """
    Client for the Yelp Fusion API.

    Free tier: 5,000 API calls per day.
    Requires API key from https://www.yelp.com/developers
    """

    BASE_URL = "https://api.yelp.com/v3"

    def __init__(self, api_key: str, rate_limiter: TokenBucketRateLimiter):
        super().__init__(self.BASE_URL, rate_limiter)
        self.api_key = api_key

    def _get_headers(self) -> dict:
        """Get headers with authorization."""
        return {"Authorization": f"Bearer {self.api_key}"}

    async def search_amenities(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_meters: int = 3218,  # ~2 miles, max is 40000
    ) -> list[Amenity]:
        """
        Search for amenities near a location.

        Args:
            lat: Center latitude
            lon: Center longitude
            amenity_type: Type of amenity to search for
            radius_meters: Search radius in meters (max 40000)

        Returns:
            List of Amenity objects
        """
        config = AMENITY_SEARCH_CONFIG.get(amenity_type, {})
        categories = config.get("yelp_categories", "")

        if not categories:
            logger.warning(f"No Yelp categories configured for {amenity_type}")
            return []

        params = {
            "latitude": lat,
            "longitude": lon,
            "radius": min(radius_meters, 40000),
            "categories": categories,
            "limit": 50,  # Max per request
            "sort_by": "distance",
        }

        try:
            result = await self.get(
                "businesses/search", params=params, headers=self._get_headers()
            )
            return self._parse_results(result, amenity_type)

        except Exception as e:
            logger.error(f"Yelp search failed for {amenity_type}: {e}")
            return []

    def _parse_results(self, data: dict, amenity_type: AmenityType) -> list[Amenity]:
        """Parse Yelp API response into Amenity objects."""
        amenities = []
        businesses = data.get("businesses", [])

        for biz in businesses:
            coords = biz.get("coordinates", {})
            lat = coords.get("latitude")
            lon = coords.get("longitude")

            if lat is None or lon is None:
                continue

            name = biz.get("name", "Unnamed")

            # Build address
            location = biz.get("location", {})
            address_parts = [
                location.get("address1", ""),
                location.get("city", ""),
                location.get("state", ""),
                location.get("zip_code", ""),
            ]
            address = ", ".join(p for p in address_parts if p)

            amenities.append(
                Amenity(
                    amenity_type=amenity_type,
                    name=name,
                    latitude=lat,
                    longitude=lon,
                    address=address if address else None,
                    source="yelp",
                )
            )

        logger.debug(f"Yelp found {len(amenities)} {amenity_type.value} amenities")
        return amenities

    async def search_by_term(
        self,
        lat: float,
        lon: float,
        term: str,
        radius_meters: int = 3218,
    ) -> list[dict]:
        """
        Search for businesses by a search term.

        Useful for more specific searches.

        Args:
            lat: Center latitude
            lon: Center longitude
            term: Search term (e.g., "yoga studio", "butcher shop")
            radius_meters: Search radius in meters

        Returns:
            Raw list of business dicts from Yelp
        """
        params = {
            "latitude": lat,
            "longitude": lon,
            "radius": min(radius_meters, 40000),
            "term": term,
            "limit": 50,
            "sort_by": "distance",
        }

        try:
            result = await self.get(
                "businesses/search", params=params, headers=self._get_headers()
            )
            return result.get("businesses", [])

        except Exception as e:
            logger.error(f"Yelp term search failed for '{term}': {e}")
            return []

    async def get_business(self, business_id: str) -> Optional[dict]:
        """
        Get details for a specific business.

        Args:
            business_id: Yelp business ID

        Returns:
            Business details dict or None
        """
        try:
            return await self.get(
                f"businesses/{business_id}", headers=self._get_headers()
            )
        except Exception as e:
            logger.error(f"Failed to get business {business_id}: {e}")
            return None
