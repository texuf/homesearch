"""Unit tests for distance calculations."""

import pytest

from homesearch.services.distance_service import haversine, miles_to_meters, meters_to_miles


class TestHaversine:
    """Tests for the haversine distance function."""

    def test_same_point_returns_zero(self):
        """Distance between same point should be zero."""
        distance = haversine(40.7128, -74.0060, 40.7128, -74.0060)
        assert distance == 0.0

    def test_known_distance_nyc_to_la(self):
        """Test with known distance: NYC to LA is ~2,450 miles."""
        # NYC coordinates
        nyc_lat, nyc_lon = 40.7128, -74.0060
        # LA coordinates
        la_lat, la_lon = 34.0522, -118.2437

        distance = haversine(nyc_lat, nyc_lon, la_lat, la_lon)
        # Should be approximately 2,450 miles
        assert 2400 < distance < 2500

    def test_short_distance(self):
        """Test short distance within a city (Times Square to Central Park ~1.5 mi)."""
        times_sq = (40.7580, -73.9855)
        central_park = (40.7812, -73.9665)

        distance = haversine(*times_sq, *central_park)
        # Should be approximately 1.5-2 miles
        assert 1.0 < distance < 2.5

    def test_two_mile_boundary(self):
        """Test distance calculation at approximately 2 miles."""
        # 2 miles north is approximately 0.029 degrees latitude
        lat1, lon1 = 40.0, -74.0
        lat2, lon2 = 40.029, -74.0

        distance = haversine(lat1, lon1, lat2, lon2)
        # Should be approximately 2 miles
        assert 1.9 < distance < 2.1

    def test_symmetry(self):
        """Distance A to B should equal distance B to A."""
        lat1, lon1 = 40.7128, -74.0060
        lat2, lon2 = 34.0522, -118.2437

        distance_ab = haversine(lat1, lon1, lat2, lon2)
        distance_ba = haversine(lat2, lon2, lat1, lon1)

        assert distance_ab == pytest.approx(distance_ba, rel=1e-9)


class TestConversions:
    """Tests for unit conversion functions."""

    def test_miles_to_meters(self):
        """1 mile = 1609.344 meters."""
        assert miles_to_meters(1) == pytest.approx(1609.344, rel=1e-6)
        assert miles_to_meters(2) == pytest.approx(3218.688, rel=1e-6)

    def test_meters_to_miles(self):
        """Test reverse conversion."""
        assert meters_to_miles(1609.344) == pytest.approx(1.0, rel=1e-6)
        assert meters_to_miles(3218.688) == pytest.approx(2.0, rel=1e-6)

    def test_round_trip(self):
        """Converting back and forth should return original value."""
        original = 2.5
        converted = meters_to_miles(miles_to_meters(original))
        assert converted == pytest.approx(original, rel=1e-9)
