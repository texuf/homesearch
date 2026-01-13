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
