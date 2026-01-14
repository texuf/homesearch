"""OpenStreetMap Overpass API client for amenity data."""

import logging
from typing import Optional

from homesearch.api.base_client import BaseAPIClient, CircuitBreaker, TokenBucketRateLimiter
from homesearch.models import Amenity, AmenityType, AMENITY_SEARCH_CONFIG

logger = logging.getLogger(__name__)


class OverpassClient(BaseAPIClient):
    """
    Client for the OpenStreetMap Overpass API.

    Overpass allows querying OSM data using the Overpass QL language.
    It's free to use but has rate limits - be respectful.

    Uses a circuit breaker to handle timeouts gracefully.
    """

    # Public Overpass API endpoint
    BASE_URL = "https://overpass-api.de/api"

    def __init__(self, rate_limiter: TokenBucketRateLimiter):
        super().__init__(self.BASE_URL, rate_limiter, timeout=60.0)
        # Circuit breaker: after 3 failures (timeouts), wait 5 minutes
        self.circuit_breaker = CircuitBreaker(
            name="Overpass",
            failure_threshold=3,
            recovery_timeout=300.0,  # 5 minutes
        )

    async def search_amenities(
        self,
        lat: float,
        lon: float,
        amenity_type: AmenityType,
        radius_meters: float = 3218.69,  # 2 miles in meters
    ) -> list[Amenity]:
        """
        Search for amenities within a radius of a point.

        Args:
            lat: Center latitude
            lon: Center longitude
            amenity_type: Type of amenity to search for
            radius_meters: Search radius in meters (default 2 miles)

        Returns:
            List of Amenity objects
        """
        # Check circuit breaker first
        if not await self.circuit_breaker.can_execute():
            logger.debug(f"Overpass circuit breaker is open, skipping {amenity_type}")
            return []

        config = AMENITY_SEARCH_CONFIG.get(amenity_type, {})
        osm_tags = config.get("osm_tags", [])
        name_filter = config.get("osm_name_filter")

        if not osm_tags:
            logger.warning(f"No OSM tags configured for {amenity_type}")
            return []

        # Build Overpass QL query
        query = self._build_query(lat, lon, radius_meters, osm_tags, name_filter)

        try:
            # Overpass uses POST with the query in the body
            result = await self.post("interpreter", data=query)

            if isinstance(result, str):
                import json

                result = json.loads(result)

            amenities = self._parse_results(result, amenity_type)
            await self.circuit_breaker.record_success()

            # Log summary of what Overpass found
            if amenities:
                logger.info(f"Overpass found {len(amenities)} {amenity_type.value}")
            else:
                elements_count = len(result.get("elements", []))
                if elements_count > 0:
                    logger.debug(f"Overpass returned {elements_count} elements for {amenity_type}, but none matched filters")
                else:
                    logger.debug(f"Overpass returned no results for {amenity_type}")

            return amenities

        except Exception as e:
            await self.circuit_breaker.record_failure()
            logger.error(f"Overpass query failed for {amenity_type}: {e}")
            return []

    def _build_query(
        self,
        lat: float,
        lon: float,
        radius_meters: float,
        osm_tags: list[tuple[str, str]],
        name_filter: Optional[list[str]] = None,
    ) -> str:
        """Build an Overpass QL query string."""
        # Build tag filters
        tag_queries = []
        for key, value in osm_tags:
            tag_queries.append(f'node["{key}"="{value}"](around:{radius_meters},{lat},{lon});')
            tag_queries.append(f'way["{key}"="{value}"](around:{radius_meters},{lat},{lon});')

        tag_union = "\n  ".join(tag_queries)

        # Add name filter if specified (case insensitive regex)
        name_regex = ""
        if name_filter:
            patterns = "|".join(name_filter)
            name_regex = f'["name"~"{patterns}",i]'

        query = f"""
[out:json][timeout:25];
(
  {tag_union}
);
out center;
"""
        return query

    def _parse_results(self, data: dict, amenity_type: AmenityType) -> list[Amenity]:
        """Parse Overpass API response into Amenity objects."""
        amenities = []
        elements = data.get("elements", [])

        config = AMENITY_SEARCH_CONFIG.get(amenity_type, {})
        name_filter = config.get("osm_name_filter")

        for element in elements:
            # Get coordinates
            if element.get("type") == "node":
                lat = element.get("lat")
                lon = element.get("lon")
            else:
                # For ways, use the center point
                center = element.get("center", {})
                lat = center.get("lat")
                lon = center.get("lon")

            if lat is None or lon is None:
                continue

            tags = element.get("tags", {})
            name = tags.get("name", "Unnamed")

            # Apply name filter if specified
            if name_filter:
                name_lower = name.lower()
                if not any(f.lower() in name_lower for f in name_filter):
                    # Skip if name doesn't match filter
                    continue

            # Build address from available tags
            address_parts = []
            if tags.get("addr:housenumber"):
                address_parts.append(tags["addr:housenumber"])
            if tags.get("addr:street"):
                address_parts.append(tags["addr:street"])
            if tags.get("addr:city"):
                address_parts.append(tags["addr:city"])
            if tags.get("addr:state"):
                address_parts.append(tags["addr:state"])

            address = ", ".join(address_parts) if address_parts else None

            amenities.append(
                Amenity(
                    amenity_type=amenity_type,
                    name=name,
                    latitude=lat,
                    longitude=lon,
                    address=address,
                    source="osm",
                )
            )

        logger.debug(f"OSM found {len(amenities)} {amenity_type.value} amenities")
        return amenities

    async def search_all_amenity_types(
        self, lat: float, lon: float, radius_meters: float = 3218.69
    ) -> dict[AmenityType, list[Amenity]]:
        """
        Search for all amenity types in a single efficient query.

        This combines all searches into one API call for efficiency.
        """
        # Check circuit breaker first
        if not await self.circuit_breaker.can_execute():
            logger.debug("Overpass circuit breaker is open, skipping combined query")
            return {}

        # Build a combined query for all amenity types
        all_queries = []

        for amenity_type, config in AMENITY_SEARCH_CONFIG.items():
            osm_tags = config.get("osm_tags", [])
            for key, value in osm_tags:
                all_queries.append(
                    f'node["{key}"="{value}"](around:{radius_meters},{lat},{lon});'
                )
                all_queries.append(
                    f'way["{key}"="{value}"](around:{radius_meters},{lat},{lon});'
                )

        query = f"""
[out:json][timeout:60];
(
  {chr(10).join(all_queries)}
);
out center;
"""

        try:
            result = await self.post("interpreter", data=query)

            if isinstance(result, str):
                import json

                result = json.loads(result)

            results = self._categorize_results(result)
            await self.circuit_breaker.record_success()

            # Log summary
            total_found = sum(len(v) for v in results.values())
            logger.info(f"Overpass combined query found {total_found} total amenities")

            return results

        except Exception as e:
            await self.circuit_breaker.record_failure()
            logger.error(f"Overpass combined query failed: {e}")
            return {}

    def _categorize_results(self, data: dict) -> dict[AmenityType, list[Amenity]]:
        """Categorize combined query results by amenity type."""
        results: dict[AmenityType, list[Amenity]] = {t: [] for t in AmenityType}
        elements = data.get("elements", [])

        for element in elements:
            tags = element.get("tags", {})

            # Determine amenity type from tags
            amenity_type = self._determine_amenity_type(tags)
            if amenity_type is None:
                continue

            # Apply name filter
            config = AMENITY_SEARCH_CONFIG.get(amenity_type, {})
            name_filter = config.get("osm_name_filter")
            name = tags.get("name", "Unnamed")

            if name_filter:
                name_lower = name.lower()
                if not any(f.lower() in name_lower for f in name_filter):
                    continue

            # Get coordinates
            if element.get("type") == "node":
                lat = element.get("lat")
                lon = element.get("lon")
            else:
                center = element.get("center", {})
                lat = center.get("lat")
                lon = center.get("lon")

            if lat is None or lon is None:
                continue

            # Build address
            address_parts = []
            for key in ["addr:housenumber", "addr:street", "addr:city", "addr:state"]:
                if tags.get(key):
                    address_parts.append(tags[key])
            address = ", ".join(address_parts) if address_parts else None

            results[amenity_type].append(
                Amenity(
                    amenity_type=amenity_type,
                    name=name,
                    latitude=lat,
                    longitude=lon,
                    address=address,
                    source="osm",
                )
            )

        return results

    def _determine_amenity_type(self, tags: dict) -> Optional[AmenityType]:
        """Determine the amenity type from OSM tags."""
        # Check each amenity type's tags
        amenity = tags.get("amenity", "")
        leisure = tags.get("leisure", "")
        shop = tags.get("shop", "")
        sport = tags.get("sport", "")

        if amenity == "post_office":
            return AmenityType.POST_OFFICE
        elif amenity == "library":
            return AmenityType.LIBRARY
        elif amenity in ("pub", "bar"):
            return AmenityType.PUB
        elif amenity == "school":
            name = tags.get("name", "").lower()
            if any(x in name for x in ["high school", "secondary"]):
                return AmenityType.HIGH_SCHOOL
            elif any(x in name for x in ["elementary", "primary", "grade"]):
                return AmenityType.GRADE_SCHOOL
            # If we can't determine, return None to avoid miscategorization
            return None
        elif leisure == "fitness_centre" or sport == "yoga":
            return AmenityType.YOGA_STUDIO
        elif leisure == "park":
            return AmenityType.PARK
        elif shop == "butcher":
            return AmenityType.BUTCHER
        elif shop == "bakery":
            return AmenityType.BAKERY

        return None
