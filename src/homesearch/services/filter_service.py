"""Property filtering and qualification service."""

import logging
from typing import Optional

from homesearch.config import Settings
from homesearch.models import AmenityType, Property, PropertyQualification
from homesearch.services.amenity_service import AmenityService

logger = logging.getLogger(__name__)

# Total number of required amenities
TOTAL_AMENITIES = len(AmenityType)  # 9


class FilterService:
    """
    Service for qualifying properties based on amenity proximity.

    Rules:
    - Property must be under max price
    - Property must have at least min bedrooms
    - Properties with a pool need 50% (5/9) amenities
    - Properties without a pool need 85% (8/9) amenities
    """

    def __init__(self, amenity_service: AmenityService, settings: Settings):
        self.amenity_service = amenity_service
        self.settings = settings

    async def qualify_property(self, prop: Property) -> PropertyQualification:
        """
        Determine if a property meets the qualification criteria.

        Args:
            prop: Property to evaluate

        Returns:
            PropertyQualification with result and details
        """
        # Check basic filters (price and bedrooms)
        disqualification = self._check_basic_filters(prop)
        if disqualification:
            return disqualification

        # Check amenity proximity
        amenity_results = await self.amenity_service.find_all_amenities(
            prop.latitude,
            prop.longitude,
            self.settings.amenity_radius_miles,
        )

        # Count found amenities
        amenities_found = sum(1 for r in amenity_results.values() if r.found)

        # Determine required count based on pool status
        if prop.has_pool:
            # Pool properties need 50% (5 of 9)
            amenities_required = int(TOTAL_AMENITIES * self.settings.pool_amenity_threshold)
        else:
            # Non-pool properties need 85% (8 of 9)
            amenities_required = int(TOTAL_AMENITIES * self.settings.no_pool_amenity_threshold)

        # Calculate percentage (always out of total 9)
        percentage = (amenities_found / TOTAL_AMENITIES) * 100

        # Determine qualification
        qualifies = amenities_found >= amenities_required

        # Build disqualification reason if needed
        disqualification_reason: Optional[str] = None
        if not qualifies:
            missing = [
                amenity_type.display_name
                for amenity_type, result in amenity_results.items()
                if not result.found
            ]
            disqualification_reason = (
                f"Only {amenities_found}/{amenities_required} amenities found. "
                f"Missing: {', '.join(missing[:3])}"
                + (f" and {len(missing) - 3} more" if len(missing) > 3 else "")
            )

        return PropertyQualification(
            property=prop,
            qualifies=qualifies,
            amenities_found=amenities_found,
            amenities_required=amenities_required,
            percentage=percentage,
            has_pool=prop.has_pool,
            amenity_results=amenity_results,
            disqualification_reason=disqualification_reason,
        )

    def _check_basic_filters(self, prop: Property) -> Optional[PropertyQualification]:
        """Check basic price and bedroom filters."""
        # Check price
        if prop.price > self.settings.max_price:
            return PropertyQualification(
                property=prop,
                qualifies=False,
                amenities_found=0,
                amenities_required=TOTAL_AMENITIES,
                percentage=0.0,
                has_pool=prop.has_pool,
                amenity_results={},
                disqualification_reason=(
                    f"Price ${prop.price:,} exceeds max ${self.settings.max_price:,}"
                ),
            )

        # Check bedrooms
        if prop.bedrooms < self.settings.min_bedrooms:
            return PropertyQualification(
                property=prop,
                qualifies=False,
                amenities_found=0,
                amenities_required=TOTAL_AMENITIES,
                percentage=0.0,
                has_pool=prop.has_pool,
                amenity_results={},
                disqualification_reason=(
                    f"{prop.bedrooms} bedrooms is less than {self.settings.min_bedrooms} required"
                ),
            )

        return None

    def passes_basic_filters(self, prop: Property) -> bool:
        """Quick check if property passes basic price/bedroom filters."""
        return (
            prop.price <= self.settings.max_price
            and prop.bedrooms >= self.settings.min_bedrooms
        )
