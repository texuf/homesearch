"""Main entry point for the home search application."""

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from homesearch.api.base_client import TokenBucketRateLimiter
from homesearch.api.google_places_client import GooglePlacesClient
from homesearch.api.overpass_client import OverpassClient
from homesearch.api.redfin_client import RedfinClient
from homesearch.api.schooldigger_client import SchoolDiggerClient
from homesearch.api.yelp_client import YelpClient
from homesearch.config import Settings, get_settings
from homesearch.database import Database
from homesearch.email.gmail_client import GmailClient
from homesearch.models import PropertyQualification
from homesearch.services.amenity_service import AmenityService
from homesearch.services.filter_service import FilterService
from homesearch.services.property_service import PropertyService
from homesearch.services.sold_property_service import SoldPropertyService

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("homesearch.log"),
    ],
)
logger = logging.getLogger(__name__)


class HomeSearchApp:
    """Main application class that orchestrates all components."""

    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or get_settings()
        self.db: Optional[Database] = None
        self.redfin: Optional[RedfinClient] = None
        self.osm: Optional[OverpassClient] = None
        self.yelp: Optional[YelpClient] = None
        self.google: Optional[GooglePlacesClient] = None
        self.schooldigger: Optional[SchoolDiggerClient] = None
        self.amenity_service: Optional[AmenityService] = None
        self.filter_service: Optional[FilterService] = None
        self.property_service: Optional[PropertyService] = None
        self.sold_property_service: Optional[SoldPropertyService] = None
        self.gmail: Optional[GmailClient] = None

    async def setup(self) -> None:
        """Initialize all components."""
        logger.info("Setting up HomeSearch application...")

        # Initialize database
        self.db = Database(self.settings.database_path)
        await self.db.connect()

        # Initialize rate limiters
        redfin_limiter = TokenBucketRateLimiter(
            rate=self.settings.redfin_requests_per_second, capacity=3
        )
        osm_limiter = TokenBucketRateLimiter(
            rate=self.settings.overpass_requests_per_minute / 60, capacity=5
        )
        yelp_limiter = TokenBucketRateLimiter(
            rate=self.settings.yelp_requests_per_second, capacity=10
        )

        # Initialize API clients
        self.redfin = RedfinClient(redfin_limiter)
        self.osm = OverpassClient(osm_limiter)
        self.yelp = YelpClient(
            self.settings.yelp_api_key.get_secret_value(), yelp_limiter
        )

        # Google Places is optional (backup)
        if self.settings.google_places_api_key:
            google_limiter = TokenBucketRateLimiter(
                rate=self.settings.google_requests_per_second, capacity=10
            )
            self.google = GooglePlacesClient(
                self.settings.google_places_api_key.get_secret_value(), google_limiter
            )
            logger.info("Google Places API enabled as backup")
        else:
            logger.info("Google Places API not configured (optional)")

        # SchoolDigger is optional (for school ratings)
        if self.settings.schooldigger_app_id and self.settings.schooldigger_app_key:
            schooldigger_limiter = TokenBucketRateLimiter(rate=1.0, capacity=5)
            self.schooldigger = SchoolDiggerClient(
                self.settings.schooldigger_app_id,
                self.settings.schooldigger_app_key.get_secret_value(),
                schooldigger_limiter,
            )
            logger.info("SchoolDigger API enabled for school ratings")
        else:
            logger.info("SchoolDigger API not configured (school ratings disabled)")

        # Initialize services
        self.amenity_service = AmenityService(
            self.osm, self.yelp, self.google, self.db, self.schooldigger,
            cache_ttl_days=self.settings.amenity_cache_days,
        )
        self.filter_service = FilterService(self.amenity_service, self.settings)
        self.property_service = PropertyService(self.redfin, self.db, self.settings)
        self.sold_property_service = SoldPropertyService(self.redfin, self.db)

        # Initialize email client
        self.gmail = GmailClient(self.settings)

        logger.info("Setup complete!")

    async def cleanup(self) -> None:
        """Clean up resources."""
        logger.info("Cleaning up...")

        if self.redfin:
            await self.redfin.close()
        if self.osm:
            await self.osm.close()
        if self.yelp:
            await self.yelp.close()
        if self.google:
            await self.google.close()
        if self.schooldigger:
            await self.schooldigger.close()
        if self.db:
            await self.db.close()

        logger.info("Cleanup complete")

    async def check_sold_properties(self) -> None:
        """Check tracked properties for sales and send notifications."""
        logger.info("Checking tracked properties for sales...")

        try:
            # Check all tracked properties for status changes
            newly_sold = await self.sold_property_service.check_tracked_properties()

            if newly_sold:
                logger.info(f"Found {len(newly_sold)} newly sold properties")

                # Send sold property notifications
                success = await self.gmail.send_sold_property_alerts(newly_sold)
                if success:
                    # Mark as notified
                    for sold in newly_sold:
                        await self.db.mark_sale_notified(sold.property_id)
                    logger.info(f"Sent sold notifications for {len(newly_sold)} properties")
                else:
                    logger.error("Failed to send sold property notifications")
            else:
                logger.info("No newly sold properties found")

            # Also check for any pending sold notifications that may have failed before
            pending_notifications = await self.sold_property_service.get_pending_sale_notifications()
            if pending_notifications:
                logger.info(f"Found {len(pending_notifications)} pending sale notifications to retry")
                success = await self.gmail.send_sold_property_alerts(pending_notifications)
                if success:
                    for sold in pending_notifications:
                        await self.db.mark_sale_notified(sold.property_id)
                    logger.info(f"Sent pending notifications for {len(pending_notifications)} properties")

        except Exception as e:
            logger.exception(f"Failed to check sold properties: {e}")

    async def _search_single_metro_generator(self, metro_name: str):
        """Async generator wrapper for single metro search."""
        properties = await self.property_service.search_single_metro(metro_name)
        for prop in properties:
            yield prop

    async def run_daily_job(self, metro_name: Optional[str] = None) -> None:
        """Execute the daily search and notification job.

        Args:
            metro_name: If provided, only search this metro instead of all metros.
        """
        start_time = datetime.now()
        if metro_name:
            logger.info(f"Starting daily job for {metro_name} at {start_time}")
        else:
            logger.info(f"Starting daily job at {start_time}")

        try:
            # Clean up expired cache
            deleted = await self.db.cleanup_expired_cache()
            if deleted:
                logger.info(f"Cleaned up {deleted} expired cache entries")

            # Search for properties
            qualified: list[PropertyQualification] = []
            properties_seen = 0
            properties_checked = 0
            properties_skipped = 0

            # Use single metro or full daily search
            if metro_name:
                property_source = self._search_single_metro_generator(metro_name)
            else:
                property_source = self.property_service.search_daily()

            async for prop in property_source:
                properties_seen += 1

                # Quick filter check (price/bedrooms)
                if not self.filter_service.passes_basic_filters(prop):
                    continue

                # Skip properties that have already been fully checked
                if await self.db.is_property_checked(prop.listing_id):
                    properties_skipped += 1
                    continue

                # Full qualification check (amenities)
                properties_checked += 1
                qualification = await self.filter_service.qualify_property(prop)

                # Save ALL checked properties to avoid re-checking
                await self.db.save_checked_property(prop, qualification)

                if qualification.qualifies:
                    # Check if already notified today
                    prop_id = await self.db.upsert_property(prop)
                    if not await self.db.was_notified_today(prop_id):
                        qualified.append(qualification)
                        logger.info(
                            f"Found qualifying property: {prop.address} "
                            f"({qualification.amenities_found}/{qualification.amenities_required} amenities, "
                            f"pool={prop.has_pool})"
                        )
                else:
                    logger.info(
                        f"DOES NOT QUALIFY: {prop.address}, {prop.city} - ${prop.price:,} - "
                        f"{qualification.amenities_found}/{qualification.amenities_required} "
                        f"({qualification.percentage:.0f}%) - {qualification.disqualification_reason}"
                    )

            logger.info(
                f"Seen {properties_seen}, checked {properties_checked}, "
                f"skipped {properties_skipped} already-checked, {len(qualified)} qualify"
            )

            # Send notifications
            if qualified:
                success = await self.gmail.send_property_alerts(qualified)
                if success:
                    # Record notifications and save for tracking
                    recipients = ", ".join(self.settings.recipients_list)
                    for q in qualified:
                        # Save qualified property with amenity details for tracking
                        prop_id = await self.db.save_qualified_property(q)
                        await self.db.record_notification(
                            prop_id,
                            q.amenities_found,
                            q.amenities_required,
                            q.percentage,
                            recipients,
                        )
                    logger.info(f"Sent notifications for {len(qualified)} properties")
                else:
                    logger.error("Failed to send email notifications")
            else:
                logger.info("No new qualifying properties found today")

            # Check tracked properties for sales
            await self.check_sold_properties()

        except Exception as e:
            logger.exception(f"Daily job failed: {e}")

        elapsed = datetime.now() - start_time
        logger.info(f"Daily job completed in {elapsed}")

    async def run_test(self, metro_name: str = "San Francisco", save_results: bool = True) -> None:
        """Run a test search on a single metro for development."""
        logger.info(f"Running test search on {metro_name}...")

        properties = await self.property_service.search_single_metro(metro_name)
        logger.info(f"Found {len(properties)} properties in {metro_name}")

        qualified = []
        checked_count = 0
        skipped_count = 0

        for prop in properties[:10]:  # Test first 10
            if not self.filter_service.passes_basic_filters(prop):
                continue

            # Skip properties that have already been fully checked
            if await self.db.is_property_checked(prop.listing_id):
                logger.info(f"Skipping {prop.address} - already checked")
                skipped_count += 1
                continue

            logger.info(f"Checking amenities for {prop.address}...")
            qualification = await self.filter_service.qualify_property(prop)
            checked_count += 1

            status = "QUALIFIES" if qualification.qualifies else "DOES NOT QUALIFY"
            logger.info(
                f"  {status}: {prop.address}, {prop.city} - ${prop.price:,} - "
                f"{qualification.amenities_found}/{qualification.amenities_required} "
                f"({qualification.percentage:.0f}%) pool={prop.has_pool}"
            )
            if not qualification.qualifies and qualification.disqualification_reason:
                logger.info(f"    Reason: {qualification.disqualification_reason}")

            if save_results:
                # Save ALL checked properties (qualifying and non-qualifying)
                await self.db.save_checked_property(prop, qualification)

            if qualification.qualifies:
                qualified.append(qualification)

        logger.info(f"\nChecked {checked_count} properties, skipped {skipped_count} already-checked")

        if qualified:
            logger.info(f"Found {len(qualified)} qualifying properties!")

            if save_results:
                # Record notifications for qualifying properties
                for q in qualified:
                    prop_id = await self.db.save_checked_property(q.property, q)
                    await self.db.record_notification(
                        prop_id,
                        q.amenities_found,
                        q.amenities_required,
                        q.percentage,
                        "test-mode",
                    )
                logger.info(f"Recorded notifications for {len(qualified)} qualifying properties")

            # Optionally send test email
            # await self.gmail.send_property_alerts(qualified)
        else:
            logger.info("No qualifying properties found")


def main():
    """Entry point for the CLI."""
    parser = argparse.ArgumentParser(
        description="Home Search - Find homes near all your favorite amenities"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run once and exit (for cron jobs)",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run a test search on a single metro",
    )
    parser.add_argument(
        "--metro",
        type=str,
        default=None,
        help="Limit search to a single metro (works with --test or --once)",
    )
    parser.add_argument(
        "--check-sold",
        action="store_true",
        help="Only check tracked properties for sales (skip new property search)",
    )
    parser.add_argument(
        "--web",
        action="store_true",
        help="Start the web server to view tracked properties",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port for the web server (default: 8000)",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for web server (development mode)",
    )
    args = parser.parse_args()

    async def async_main():
        # Handle web server separately (doesn't need full app setup)
        if args.web:
            import uvicorn

            logger.info(f"Starting web server on http://0.0.0.0:{args.port}")
            if args.reload:
                logger.info("Auto-reload enabled (development mode)")

            # When reload is enabled, pass app as string import path
            app_target = "homesearch.web.app:app" if args.reload else None
            if not args.reload:
                from homesearch.web.app import app as web_app
                app_target = web_app

            config = uvicorn.Config(
                app_target,
                host="0.0.0.0",
                port=args.port,
                log_level="info",
                reload=args.reload,
                reload_dirs=["src/homesearch"] if args.reload else None,
            )
            server = uvicorn.Server(config)
            await server.serve()
            return

        app = HomeSearchApp()
        try:
            await app.setup()

            if args.test:
                await app.run_test(args.metro or "San Francisco")
            elif args.check_sold:
                await app.check_sold_properties()
            elif args.once:
                await app.run_daily_job(metro_name=args.metro)
            else:
                # Start scheduler for continuous operation
                scheduler = AsyncIOScheduler()
                scheduler.add_job(
                    app.run_daily_job,
                    CronTrigger(
                        hour=app.settings.daily_run_hour,
                        minute=app.settings.daily_run_minute,
                        timezone=app.settings.timezone,
                    ),
                    id="daily_job",
                    name="Daily Home Search",
                )
                scheduler.start()
                logger.info(
                    f"Scheduler started. Daily job will run at "
                    f"{app.settings.daily_run_hour:02d}:{app.settings.daily_run_minute:02d} "
                    f"{app.settings.timezone}"
                )

                # Also run immediately on startup
                logger.info("Running initial search...")
                await app.run_daily_job()

                # Keep running
                try:
                    while True:
                        await asyncio.sleep(3600)  # Sleep for an hour
                except KeyboardInterrupt:
                    logger.info("Shutting down...")
                    scheduler.shutdown()

        finally:
            await app.cleanup()

    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
        sys.exit(0)


if __name__ == "__main__":
    main()
