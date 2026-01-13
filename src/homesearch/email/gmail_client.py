"""Gmail SMTP client for sending notifications."""

import logging
import smtplib
import ssl
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from homesearch.config import Settings
from homesearch.models import PropertyQualification
from homesearch.services.sold_property_service import SoldPropertyInfo

logger = logging.getLogger(__name__)


class GmailClient:
    """
    Gmail SMTP client for sending email notifications.

    Requires a Gmail account with an App Password (not regular password).
    Set up: https://support.google.com/accounts/answer/185833
    """

    SMTP_SERVER = "smtp.gmail.com"
    SMTP_PORT = 465  # SSL

    def __init__(self, settings: Settings):
        self.sender_email = settings.gmail_sender_email
        self.app_password = settings.gmail_app_password.get_secret_value()
        self.recipients = settings.recipients_list

        # Load Jinja2 templates
        template_dir = Path(__file__).parent / "templates"
        self.jinja_env = Environment(
            loader=FileSystemLoader(template_dir),
            autoescape=True,
        )

    async def send_property_alerts(
        self, qualifications: list[PropertyQualification]
    ) -> bool:
        """
        Send email alert for qualifying properties.

        Args:
            qualifications: List of qualified properties with details

        Returns:
            True if email sent successfully, False otherwise
        """
        if not qualifications:
            logger.info("No properties to notify about")
            return True

        if not self.recipients:
            logger.error("No recipients configured")
            return False

        try:
            # Render HTML template
            template = self.jinja_env.get_template("property_alert.html")
            html_content = template.render(
                properties=qualifications,
                generated_at=datetime.now().strftime("%B %d, %Y at %I:%M %p"),
                total_count=len(qualifications),
            )

            # Generate plain text version
            text_content = self._generate_plain_text(qualifications)

            # Build email message
            message = MIMEMultipart("alternative")
            message["Subject"] = f"Home Alert: {len(qualifications)} Properties Found!"
            message["From"] = self.sender_email
            message["To"] = ", ".join(self.recipients)

            # Attach both plain text and HTML versions
            message.attach(MIMEText(text_content, "plain"))
            message.attach(MIMEText(html_content, "html"))

            # Send via SSL
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(
                self.SMTP_SERVER, self.SMTP_PORT, context=context
            ) as server:
                server.login(self.sender_email, self.app_password)
                server.sendmail(
                    self.sender_email, self.recipients, message.as_string()
                )

            logger.info(
                f"Sent email with {len(qualifications)} properties to {len(self.recipients)} recipients"
            )
            return True

        except smtplib.SMTPAuthenticationError as e:
            logger.error(f"Gmail authentication failed: {e}")
            logger.error("Make sure you're using an App Password, not your regular password")
            return False
        except Exception as e:
            logger.error(f"Failed to send email: {e}")
            return False

    def _generate_plain_text(self, qualifications: list[PropertyQualification]) -> str:
        """Generate plain text version of the email."""
        lines = [
            f"Home Search Alert - {datetime.now().strftime('%B %d, %Y')}",
            f"Found {len(qualifications)} properties matching your criteria!",
            "",
            "=" * 60,
            "",
        ]

        for q in qualifications:
            prop = q.property
            lines.extend([
                f"${prop.price:,} - {prop.bedrooms} bed, {prop.bathrooms or 'N/A'} bath",
                f"{prop.full_address}",
                f"{'[HAS POOL] ' if q.has_pool else ''}Amenities: {q.amenities_found}/{q.amenities_required} ({q.percentage:.0f}%)",
                "",
                "Nearby amenities:",
            ])

            for amenity_type, result in q.amenity_results.items():
                status = "Found" if result.found else "NOT FOUND"
                distance = f" ({result.distance_miles:.1f} mi)" if result.distance_miles else ""
                rating = ""
                if result.found and result.nearest and result.nearest.has_rating:
                    rating = f" [Rating: {result.nearest.rating_display}]"
                lines.append(f"  - {amenity_type.display_name}: {status}{distance}{rating}")

            if prop.listing_url:
                lines.append(f"\nView listing: {prop.listing_url}")

            lines.extend(["", "-" * 60, ""])

        return "\n".join(lines)

    async def send_sold_property_alerts(
        self, sold_properties: list[SoldPropertyInfo]
    ) -> bool:
        """
        Send email alert for properties that have sold.

        Args:
            sold_properties: List of sold property info objects

        Returns:
            True if email sent successfully, False otherwise
        """
        if not sold_properties:
            logger.info("No sold properties to notify about")
            return True

        if not self.recipients:
            logger.error("No recipients configured")
            return False

        try:
            # Render HTML template
            template = self.jinja_env.get_template("sold_property_alert.html")
            html_content = template.render(
                properties=sold_properties,
                generated_at=datetime.now().strftime("%B %d, %Y at %I:%M %p"),
                total_count=len(sold_properties),
            )

            # Generate plain text version
            text_content = self._generate_sold_plain_text(sold_properties)

            # Build email message
            message = MIMEMultipart("alternative")
            message["Subject"] = f"Property Sold: {len(sold_properties)} Tracked {'Property Has' if len(sold_properties) == 1 else 'Properties Have'} Sold!"
            message["From"] = self.sender_email
            message["To"] = ", ".join(self.recipients)

            # Attach both plain text and HTML versions
            message.attach(MIMEText(text_content, "plain"))
            message.attach(MIMEText(html_content, "html"))

            # Send via SSL
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(
                self.SMTP_SERVER, self.SMTP_PORT, context=context
            ) as server:
                server.login(self.sender_email, self.app_password)
                server.sendmail(
                    self.sender_email, self.recipients, message.as_string()
                )

            logger.info(
                f"Sent sold property email with {len(sold_properties)} properties to {len(self.recipients)} recipients"
            )
            return True

        except smtplib.SMTPAuthenticationError as e:
            logger.error(f"Gmail authentication failed: {e}")
            logger.error("Make sure you're using an App Password, not your regular password")
            return False
        except Exception as e:
            logger.error(f"Failed to send sold property email: {e}")
            return False

    def _generate_sold_plain_text(self, sold_properties: list[SoldPropertyInfo]) -> str:
        """Generate plain text version of the sold property email."""
        lines = [
            f"Property Sold Alert - {datetime.now().strftime('%B %d, %Y')}",
            f"{len(sold_properties)} tracked {'property has' if len(sold_properties) == 1 else 'properties have'} sold!",
            "",
            "=" * 60,
            "",
        ]

        for prop in sold_properties:
            lines.extend([
                f"SOLD: {prop.address}",
                f"{prop.city}, {prop.state} {prop.zip_code}",
                f"{prop.bedrooms} bed, {prop.bathrooms or 'N/A'} bath" + (f", {prop.sqft:,} sqft" if prop.sqft else ""),
                f"{'[HAS POOL] ' if prop.has_pool else ''}",
                "",
                "PRICE SUMMARY:",
                f"  Original List: ${prop.original_list_price:,}",
                f"  Final List:    ${prop.final_list_price:,}",
                f"  Sale Price:    ${prop.sale_price:,}",
                "",
            ])

            # Price difference
            diff = prop.price_diff_from_original
            pct = prop.price_diff_percentage
            if diff > 0:
                lines.append(f"  Sold ${diff:,} ({pct:.1f}%) ABOVE original asking")
            elif diff < 0:
                lines.append(f"  Sold ${abs(diff):,} ({abs(pct):.1f}%) BELOW original asking")
            else:
                lines.append("  Sold AT original asking price")

            lines.extend([
                "",
                f"TIME ON MARKET: {prop.days_on_market} days",
            ])

            if prop.first_listed:
                lines.append(f"  Listed: {prop.first_listed.strftime('%b %d, %Y')}")
            lines.append(f"  Sold:   {prop.sale_date.strftime('%b %d, %Y')}")

            # Price history
            if prop.price_changes:
                lines.extend([
                    "",
                    f"PRICE HISTORY ({prop.num_price_changes} changes):",
                ])
                for change in prop.price_changes:
                    date_str = change["date"][:10] if change.get("date") else "N/A"
                    lines.append(f"  {date_str}: ${change['price']:,} ({change.get('change_type', 'unknown').upper()})")
                lines.append(f"  {prop.sale_date.strftime('%Y-%m-%d')}: ${prop.sale_price:,} (SOLD)")

            # Amenities
            lines.extend([
                "",
                f"AMENITY SCORE: {prop.amenities_found}/{prop.amenities_required} ({prop.amenity_percentage:.0f}%)",
            ])

            if prop.amenity_details:
                for amenity_name, details in prop.amenity_details.items():
                    status = "Found" if details.get("found") else "NOT FOUND"
                    distance = f" ({details['distance']:.1f} mi)" if details.get("distance") else ""
                    rating = ""
                    if details.get("found") and details.get("rating"):
                        rating = f" [Rating: {details['rating']:.1f}/5]"
                    display_name = amenity_name.replace("_", " ").title()
                    lines.append(f"  - {display_name}: {status}{distance}{rating}")

            if prop.listing_url:
                lines.append(f"\nView listing: {prop.listing_url}")

            lines.extend(["", "-" * 60, ""])

        return "\n".join(lines)
