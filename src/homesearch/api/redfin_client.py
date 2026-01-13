"""Redfin web scraping client for real estate data."""

import logging
import re
from typing import Any, Optional

import httpx

from homesearch.api.base_client import TokenBucketRateLimiter
from homesearch.models import Property

logger = logging.getLogger(__name__)


class RedfinClient:
    """
    Client for fetching real estate data from Redfin.

    Uses Redfin's internal stingray API which returns JSON data.
    No API key required - uses browser-like headers.
    """

    BASE_URL = "https://www.redfin.com"
    STINGRAY_URL = "https://www.redfin.com/stingray/api/gis"

    # Browser-like headers to avoid blocking
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
    }

    def __init__(self, rate_limiter: TokenBucketRateLimiter):
        self.rate_limiter = rate_limiter
        self.client = httpx.AsyncClient(timeout=30.0, headers=self.HEADERS)

    async def close(self) -> None:
        """Close the HTTP client."""
        await self.client.aclose()

    async def search_region(
        self,
        min_lat: float,
        max_lat: float,
        min_lng: float,
        max_lng: float,
        min_price: int = 0,
        max_price: int = 5_000_000,
        min_beds: int = 3,
        num_homes: int = 350,
    ) -> list[Property]:
        """
        Search for properties within a geographic bounding box.

        Args:
            min_lat: Minimum latitude
            max_lat: Maximum latitude
            min_lng: Minimum longitude
            max_lng: Maximum longitude
            min_price: Minimum price filter
            max_price: Maximum price filter
            min_beds: Minimum bedrooms filter
            num_homes: Maximum number of results

        Returns:
            List of Property objects
        """
        await self.rate_limiter.acquire()

        # Build the region string (bounding box)
        region = f"{min_lat},{min_lng},{max_lat},{max_lng}"

        params = {
            "al": 1,  # Active listings
            "include_nearby_homes": "true",
            "market": "socal",  # Gets overridden by region
            "num_homes": num_homes,
            "ord": "redfin-recommended-asc",
            "page_number": 1,
            "poly": region,
            "sf": "1,2,3,5,6,7",  # Status filters
            "status": 9,  # For sale
            "uipt": "1,2,3,4,5,6,7,8",  # Property types
            "v": 8,
            "min_price": min_price,
            "max_price": max_price,
            "num_beds": min_beds,
        }

        try:
            response = await self.client.get(self.STINGRAY_URL, params=params)

            # Redfin returns data with a prefix that needs to be stripped
            text = response.text
            if text.startswith("{}&&"):
                text = text[4:]

            data = self._parse_json(text)
            return self._extract_properties(data)

        except httpx.HTTPStatusError as e:
            logger.error(f"Redfin API error: {e}")
            return []
        except Exception as e:
            logger.error(f"Redfin request failed: {e}")
            return []

    async def search_by_region_id(
        self,
        region_id: int,
        min_price: int = 0,
        max_price: int = 5_000_000,
        min_beds: int = 3,
    ) -> list[Property]:
        """
        Search for properties using a known Redfin region ID.

        This is the most reliable method as it doesn't require scraping.
        """
        await self.rate_limiter.acquire()

        params = {
            "al": 1,
            "region_id": region_id,
            "region_type": 6,  # City
            "num_homes": 350,
            "ord": "redfin-recommended-asc",
            "page_number": 1,
            "sf": "1,2,3,5,6,7",
            "status": 9,
            "uipt": "1,2,3,4,5,6,7,8",
            "v": 8,
            "min_price": min_price,
            "max_price": max_price,
            "num_beds": min_beds,
        }

        try:
            response = await self.client.get(self.STINGRAY_URL, params=params)

            text = response.text
            if text.startswith("{}&&"):
                text = text[4:]

            data = self._parse_json(text)
            return self._extract_properties(data)

        except Exception as e:
            logger.error(f"Redfin region search failed for region {region_id}: {e}")
            return []

    async def search_city(
        self,
        city: str,
        state: str,
        min_price: int = 0,
        max_price: int = 5_000_000,
        min_beds: int = 3,
        region_id: Optional[int] = None,
    ) -> list[Property]:
        """
        Search for properties in a city.

        If region_id is provided, uses it directly.
        Otherwise, attempts to scrape the city page to find it.
        """
        # If we have a region_id, use it directly
        if region_id:
            return await self.search_by_region_id(
                region_id, min_price, max_price, min_beds
            )

        # Otherwise try to scrape the region ID (may be rate limited)
        await self.rate_limiter.acquire()

        city_slug = f"{city.lower().replace(' ', '-')}-{state.lower()}"
        search_url = f"{self.BASE_URL}/city/{city_slug}"

        try:
            response = await self.client.get(search_url)
            # Extract region ID from the page
            match = re.search(r'"region_id":(\d+)', response.text)
            if not match:
                logger.warning(f"Could not find region ID for {city}, {state}")
                return []

            scraped_region_id = int(match.group(1))
            return await self.search_by_region_id(
                scraped_region_id, min_price, max_price, min_beds
            )

        except Exception as e:
            logger.error(f"Redfin city search failed for {city}, {state}: {e}")
            return []

    def _parse_json(self, text: str) -> dict:
        """Parse Redfin's JSON response, handling their prefix."""
        import json

        # Remove the {}&&  prefix if present
        if text.startswith("{}&&"):
            text = text[4:]

        return json.loads(text)

    def _extract_properties(self, data: dict) -> list[Property]:
        """Extract Property objects from Redfin response data."""
        properties = []

        # Navigate the response structure
        payload = data.get("payload", {})
        homes = payload.get("homes", [])

        for home in homes:
            try:
                prop = self._parse_home(home)
                if prop:
                    properties.append(prop)
            except Exception as e:
                logger.warning(f"Failed to parse home: {e}")
                continue

        logger.info(f"Extracted {len(properties)} properties from Redfin")
        return properties

    def _parse_home(self, home: dict) -> Optional[Property]:
        """Parse a single home from Redfin data."""
        # Get coordinates - nested under latLong.value
        lat_long = home.get("latLong", {})
        if isinstance(lat_long, dict) and "value" in lat_long:
            lat_long = lat_long.get("value", {})
        lat = lat_long.get("latitude")
        lng = lat_long.get("longitude")

        if lat is None or lng is None:
            return None

        # Get address info
        address = home.get("streetLine", {}).get("value", "")
        city = home.get("city", "")
        state = home.get("state", "")
        zip_code = home.get("zip", "")

        # Get property details
        price = home.get("price", {}).get("value", 0)
        beds = home.get("beds", 0)
        baths = home.get("baths", 0)
        sqft = home.get("sqFt", {}).get("value")

        # Get listing URL
        url_path = home.get("url", "")
        listing_url = f"{self.BASE_URL}{url_path}" if url_path else None

        # Get photo
        photo_url = home.get("listingPhoto", {}).get("photoUrl")

        # Check for pool - look in remarks/amenities
        # Redfin doesn't always have pool data in the list view
        # We might need to fetch individual listings for this
        has_pool = self._check_for_pool(home)

        # Generate a listing ID
        mls_id = home.get("mlsId", {}).get("value") or home.get("listingId") or str(
            home.get("propertyId", "")
        )

        if not mls_id or not address:
            return None

        return Property(
            listing_id=str(mls_id),
            address=address,
            city=city,
            state=state,
            zip_code=str(zip_code),
            latitude=lat,
            longitude=lng,
            price=int(price) if price else 0,
            bedrooms=int(beds) if beds else 0,
            bathrooms=float(baths) if baths else None,
            sqft=int(sqft) if sqft else None,
            has_pool=has_pool,
            listing_url=listing_url,
            photo_url=photo_url,
        )

    def _check_for_pool(self, home: dict) -> bool:
        """Check if the property has a pool based on available data."""
        # Check various fields where pool info might be
        remarks = str(home.get("listingRemarks", "")).lower()
        if "pool" in remarks:
            return True

        # Check amenities if available
        amenities = home.get("amenities", [])
        if isinstance(amenities, list):
            for amenity in amenities:
                if isinstance(amenity, str) and "pool" in amenity.lower():
                    return True

        return False

    async def get_property_details(self, property_id: str) -> Optional[dict]:
        """
        Get detailed information about a specific property.

        Useful for getting pool information if not in list view.
        """
        await self.rate_limiter.acquire()

        url = f"{self.BASE_URL}/stingray/api/home/details/aboveTheFold"
        params = {"propertyId": property_id}

        try:
            response = await self.client.get(url, params=params)
            text = response.text
            if text.startswith("{}&&"):
                text = text[4:]
            return self._parse_json(text)
        except Exception as e:
            logger.error(f"Failed to get property details for {property_id}: {e}")
            return None

    async def check_property_status(self, listing_url: str) -> Optional[dict]:
        """
        Check the current status of a property (active, pending, sold).

        Args:
            listing_url: The Redfin listing URL

        Returns:
            Dict with status, sale_price (if sold), and sale_date (if sold)
        """
        await self.rate_limiter.acquire()

        try:
            # Fetch the listing page
            response = await self.client.get(listing_url)
            html = response.text

            result = {
                "status": "active",
                "sale_price": None,
                "sale_date": None,
                "current_price": None,
            }

            # Check for sold status
            if '"listingStatus":"Sold"' in html or 'data-rf-test-id="status-sold"' in html:
                result["status"] = "sold"

                # Try to extract sale price from JSON in page
                import re

                # Look for sold price pattern
                sale_price_match = re.search(r'"soldPrice":\s*(\d+)', html)
                if sale_price_match:
                    result["sale_price"] = int(sale_price_match.group(1))

                # Look for sale date
                sale_date_match = re.search(r'"soldDate":\s*"([^"]+)"', html)
                if sale_date_match:
                    result["sale_date"] = sale_date_match.group(1)

            elif '"listingStatus":"Pending"' in html or 'data-rf-test-id="status-pending"' in html:
                result["status"] = "pending"

            elif '"listingStatus":"Off Market"' in html:
                result["status"] = "off_market"

            # Get current list price
            price_match = re.search(r'"listPrice":\s*(\d+)', html)
            if price_match:
                result["current_price"] = int(price_match.group(1))

            return result

        except Exception as e:
            logger.error(f"Failed to check property status for {listing_url}: {e}")
            return None

    async def get_sold_data(self, address: str, city: str, state: str) -> Optional[dict]:
        """
        Search for sold data for a specific property by address.

        This is useful when the listing URL is no longer valid.

        Args:
            address: Street address
            city: City name
            state: State code

        Returns:
            Dict with sale info or None if not found
        """
        await self.rate_limiter.acquire()

        # Search for the address in sold listings
        search_url = f"{self.BASE_URL}/stingray/do/location-autocomplete"
        params = {
            "location": f"{address}, {city}, {state}",
            "v": 2,
        }

        try:
            response = await self.client.get(search_url, params=params)
            text = response.text
            if text.startswith("{}&&"):
                text = text[4:]

            data = self._parse_json(text)
            payload = data.get("payload", {})
            sections = payload.get("sections", [])

            for section in sections:
                rows = section.get("rows", [])
                for row in rows:
                    if row.get("type") == "1":  # Address match
                        url = row.get("url", "")
                        if url:
                            # Check if this property is sold
                            status = await self.check_property_status(f"{self.BASE_URL}{url}")
                            if status and status.get("status") == "sold":
                                return status

            return None

        except Exception as e:
            logger.error(f"Failed to search for sold data: {e}")
            return None
