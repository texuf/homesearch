"""Configuration management using pydantic-settings."""

from pathlib import Path
from typing import Optional

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # API Keys
    yelp_api_key: SecretStr = Field(..., description="Yelp Fusion API key (required)")
    google_places_api_key: Optional[SecretStr] = Field(
        default=None, description="Google Places API key (optional backup)"
    )
    schooldigger_app_id: Optional[str] = Field(
        default=None, description="SchoolDigger API app ID (for school ratings)"
    )
    schooldigger_app_key: Optional[SecretStr] = Field(
        default=None, description="SchoolDigger API app key (for school ratings)"
    )

    # Gmail Settings
    gmail_sender_email: str = Field(..., description="Gmail address to send from")
    gmail_app_password: SecretStr = Field(..., description="Gmail app password")
    notification_recipients: str = Field(
        ..., description="Comma-separated list of email recipients"
    )

    # Search Parameters
    max_price: int = Field(default=5_000_000, description="Maximum home price")
    min_bedrooms: int = Field(default=3, description="Minimum number of bedrooms")
    amenity_radius_miles: float = Field(
        default=2.0, description="Radius in miles for amenity search"
    )
    pool_amenity_threshold: float = Field(
        default=0.5, description="Fraction of amenities required if pool present (50%)"
    )
    no_pool_amenity_threshold: float = Field(
        default=0.89, description="Fraction of amenities required if no pool (89% = 8/9)"
    )
    amenity_cache_days: int = Field(
        default=365, description="Days to cache amenity search results (1 year)"
    )

    # Rate Limiting
    redfin_requests_per_second: float = Field(
        default=0.5, description="Redfin requests per second"
    )
    overpass_requests_per_minute: int = Field(
        default=10, description="OpenStreetMap Overpass requests per minute"
    )
    yelp_requests_per_second: float = Field(
        default=5.0, description="Yelp API requests per second"
    )
    google_requests_per_second: float = Field(
        default=10.0, description="Google Places requests per second"
    )

    # Database
    database_path: Path = Field(
        default=Path("homesearch.db"), description="SQLite database path"
    )

    # Scheduler
    daily_run_hour: int = Field(default=6, description="Hour to run daily job (0-23)")
    daily_run_minute: int = Field(
        default=0, description="Minute to run daily job (0-59)"
    )
    timezone: str = Field(default="America/New_York", description="Timezone for scheduler")

    @property
    def recipients_list(self) -> list[str]:
        """Parse comma-separated recipients into a list."""
        return [r.strip() for r in self.notification_recipients.split(",") if r.strip()]


# Global settings instance (lazily loaded)
_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Get the global settings instance."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
