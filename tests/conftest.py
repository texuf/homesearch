"""Pytest fixtures for homesearch tests."""

import pytest
from datetime import datetime

from homesearch.models import (
    Amenity,
    AmenityResult,
    AmenityType,
    Property,
)


@pytest.fixture
def sample_property():
    """A sample property for testing."""
    return Property(
        listing_id="TEST123",
        address="123 Test Street",
        city="San Francisco",
        state="CA",
        zip_code="94102",
        latitude=37.7749,
        longitude=-122.4194,
        price=1_500_000,
        bedrooms=4,
        bathrooms=2.5,
        sqft=2000,
        has_pool=False,
        listing_url="https://redfin.com/test",
        first_seen_at=datetime.now(),
    )


@pytest.fixture
def sample_property_with_pool(sample_property):
    """A sample property with a pool."""
    return Property(
        listing_id="TEST456",
        address="456 Pool Lane",
        city="Los Angeles",
        state="CA",
        zip_code="90001",
        latitude=34.0522,
        longitude=-118.2437,
        price=2_500_000,
        bedrooms=5,
        bathrooms=3.5,
        sqft=3500,
        has_pool=True,
        listing_url="https://redfin.com/pool-test",
        first_seen_at=datetime.now(),
    )


@pytest.fixture
def sample_amenity():
    """A sample amenity for testing."""
    return Amenity(
        amenity_type=AmenityType.YOGA_STUDIO,
        name="Zen Yoga Studio",
        latitude=37.7751,
        longitude=-122.4190,
        address="100 Yoga Way",
        source="yelp",
        distance_miles=0.5,
    )


@pytest.fixture
def all_amenities_found():
    """Amenity results with all 9 amenities found."""
    results = {}
    for amenity_type in AmenityType:
        results[amenity_type] = AmenityResult(
            amenity_type=amenity_type,
            found=True,
            nearest=Amenity(
                amenity_type=amenity_type,
                name=f"Test {amenity_type.display_name}",
                latitude=37.7749,
                longitude=-122.4194,
                source="test",
            ),
            distance_miles=1.0,
        )
    return results


@pytest.fixture
def partial_amenities_found():
    """Amenity results with 5 of 9 amenities found."""
    results = {}
    found_types = list(AmenityType)[:5]  # First 5 types

    for amenity_type in AmenityType:
        if amenity_type in found_types:
            results[amenity_type] = AmenityResult(
                amenity_type=amenity_type,
                found=True,
                nearest=Amenity(
                    amenity_type=amenity_type,
                    name=f"Test {amenity_type.display_name}",
                    latitude=37.7749,
                    longitude=-122.4194,
                    source="test",
                ),
                distance_miles=1.5,
            )
        else:
            results[amenity_type] = AmenityResult(
                amenity_type=amenity_type,
                found=False,
                nearest=None,
                distance_miles=None,
            )
    return results
