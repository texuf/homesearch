"""Data models for properties and amenities."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class AmenityType(Enum):
    """Types of amenities to search for."""

    YOGA_STUDIO = "yoga_studio"
    POST_OFFICE = "post_office"
    GRADE_SCHOOL = "grade_school"
    HIGH_SCHOOL = "high_school"
    BUTCHER = "butcher"
    BAKERY = "bakery"
    PUB = "pub"
    PARK = "park"
    LIBRARY = "library"

    @property
    def display_name(self) -> str:
        """Human-readable name for the amenity type."""
        return self.value.replace("_", " ").title()

    @property
    def is_school(self) -> bool:
        """Check if this amenity type is a school."""
        return self in (AmenityType.GRADE_SCHOOL, AmenityType.HIGH_SCHOOL)


# Mapping of amenity types to search parameters for each API
AMENITY_SEARCH_CONFIG = {
    AmenityType.YOGA_STUDIO: {
        "osm_tags": [
            ("leisure", "fitness_centre"),
            ("sport", "yoga"),
        ],
        "osm_name_filter": ["yoga"],
        "yelp_categories": "yoga",
        "google_type": "gym",
        "google_keyword": "yoga studio",
    },
    AmenityType.POST_OFFICE: {
        "osm_tags": [("amenity", "post_office")],
        "osm_name_filter": None,
        "yelp_categories": "postoffices",
        "google_type": "post_office",
        "google_keyword": None,
    },
    AmenityType.GRADE_SCHOOL: {
        "osm_tags": [("amenity", "school")],
        "osm_name_filter": ["elementary", "primary", "grade"],
        "yelp_categories": "elementaryschools",
        "google_type": "primary_school",
        "google_keyword": "elementary school",
    },
    AmenityType.HIGH_SCHOOL: {
        "osm_tags": [("amenity", "school")],
        "osm_name_filter": ["high school", "secondary"],
        "yelp_categories": "highschools",
        "google_type": "secondary_school",
        "google_keyword": "high school",
    },
    AmenityType.BUTCHER: {
        "osm_tags": [("shop", "butcher")],
        "osm_name_filter": None,
        "yelp_categories": "butcher",
        "google_type": "store",
        "google_keyword": "butcher",
    },
    AmenityType.BAKERY: {
        "osm_tags": [("shop", "bakery")],
        "osm_name_filter": None,
        "yelp_categories": "bakeries",
        "google_type": "bakery",
        "google_keyword": None,
    },
    AmenityType.PUB: {
        "osm_tags": [("amenity", "pub"), ("amenity", "bar")],
        "osm_name_filter": None,
        "yelp_categories": "pubs,sportsbars,irishpub,bars",
        "google_type": "bar",
        "google_keyword": "pub",
    },
    AmenityType.PARK: {
        "osm_tags": [("leisure", "park")],
        "osm_name_filter": None,
        "yelp_categories": "parks",
        "google_type": "park",
        "google_keyword": None,
    },
    AmenityType.LIBRARY: {
        "osm_tags": [("amenity", "library")],
        "osm_name_filter": None,
        "yelp_categories": "libraries",
        "google_type": "library",
        "google_keyword": None,
    },
}


@dataclass
class Property:
    """A real estate property listing."""

    listing_id: str
    address: str
    city: str
    state: str
    zip_code: str
    latitude: float
    longitude: float
    price: int
    bedrooms: int
    bathrooms: Optional[float] = None
    sqft: Optional[int] = None
    has_pool: bool = False
    listing_url: Optional[str] = None
    photo_url: Optional[str] = None
    first_seen_at: datetime = field(default_factory=datetime.now)

    @property
    def full_address(self) -> str:
        """Full formatted address."""
        return f"{self.address}, {self.city}, {self.state} {self.zip_code}"


@dataclass
class Amenity:
    """An amenity location (yoga studio, post office, etc.)."""

    amenity_type: AmenityType
    name: str
    latitude: float
    longitude: float
    address: Optional[str] = None
    source: str = "unknown"  # osm, yelp, google, or schooldigger
    distance_miles: Optional[float] = None
    rating: Optional[float] = None  # School rating (1-10 scale) or Yelp rating (1-5)
    rating_source: Optional[str] = None  # e.g., "GreatSchools", "SchoolDigger", "Yelp"

    @property
    def has_rating(self) -> bool:
        """Check if this amenity has a rating."""
        return self.rating is not None

    @property
    def rating_display(self) -> str:
        """Format rating for display."""
        if self.rating is None:
            return "N/A"
        if self.rating_source == "SchoolDigger":
            # SchoolDigger uses 1-5 stars
            return f"{self.rating:.1f}/5"
        # Default to 10-point scale for schools
        return f"{self.rating:.1f}/10"


@dataclass
class AmenityResult:
    """Result of searching for a single amenity type near a property."""

    amenity_type: AmenityType
    found: bool
    nearest: Optional[Amenity] = None
    distance_miles: Optional[float] = None


@dataclass
class PropertyQualification:
    """Result of qualifying a property against amenity requirements."""

    property: Property
    qualifies: bool
    amenities_found: int
    amenities_required: int
    percentage: float
    has_pool: bool
    amenity_results: dict[AmenityType, AmenityResult] = field(default_factory=dict)
    disqualification_reason: Optional[str] = None

    @property
    def missing_amenities(self) -> list[AmenityType]:
        """List of amenity types not found within range."""
        return [
            amenity_type
            for amenity_type, result in self.amenity_results.items()
            if not result.found
        ]

    @property
    def found_amenities(self) -> list[AmenityResult]:
        """List of amenity results that were found."""
        return [result for result in self.amenity_results.values() if result.found]


@dataclass
class MetroArea:
    """A metropolitan area to search for properties."""

    name: str
    state_code: str
    min_lat: float
    max_lat: float
    min_lng: float
    max_lng: float
    priority: int = 100  # Lower = higher priority

    @property
    def center_lat(self) -> float:
        """Center latitude of the bounding box."""
        return (self.min_lat + self.max_lat) / 2

    @property
    def center_lng(self) -> float:
        """Center longitude of the bounding box."""
        return (self.min_lng + self.max_lng) / 2
