# Home Search

A Python application that monitors nationwide real estate listings and sends email notifications when properties match your criteria. It also tracks properties over time and notifies you when they sell, including sale price, time on market, and price history.

## Features

- **Nationwide property search** using Redfin data
- **Amenity proximity filtering** - finds homes within 2 miles of: yoga studio, post office, grade school, high school, butcher, bakery, pub, park, and library
- **Pool exception rule** - properties with pools only need 50% of amenities
- **School ratings** - includes school ratings in notifications (via SchoolDigger API)
- **Sale tracking** - monitors properties and notifies when they sell with full price history
- **Web dashboard** - view all tracked properties with filtering and sorting
- **Daily email notifications** via Gmail SMTP

## Requirements

- Python 3.10+
- API keys (see below)

## Installation

### 1. Clone and setup

```bash
cd homesearch

# Create virtual environment (recommended)
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install --upgrade pip
pip install -e .
```

Or install dependencies directly:

```bash
pip install httpx pydantic pydantic-settings tenacity apscheduler jinja2 aiosqlite python-dotenv fastapi uvicorn
```

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env` with your API keys and settings.

## API Keys Setup

### Required

#### Yelp Fusion API (Free)

1. Go to https://www.yelp.com/developers/v3/manage_app
2. Create a new app
3. Copy the API Key to `YELP_API_KEY` in `.env`

Free tier: 5,000 requests/day (more than enough)

#### Gmail App Password

1. Enable 2-factor authentication on your Google account
2. Go to https://myaccount.google.com/apppasswords
3. Generate a new app password for "Mail"
4. Copy the 16-character password to `GMAIL_APP_PASSWORD` in `.env`
5. Set `GMAIL_SENDER_EMAIL` to your Gmail address
6. Set `NOTIFICATION_RECIPIENTS` to comma-separated list of emails

### Optional

#### Google Places API (Backup)

Only used when OpenStreetMap + Yelp don't find an amenity. Adds ~$10-20/month in usage.

1. Go to https://console.cloud.google.com
2. Create a project and enable billing
3. Enable the "Places API"
4. Create credentials (API key)
5. Add to `GOOGLE_PLACES_API_KEY` in `.env`

#### SchoolDigger API (School Ratings)

Adds school ratings (1-5 stars) to notifications.

1. Sign up at https://developer.schooldigger.com/
2. Copy App ID to `SCHOOLDIGGER_APP_ID`
3. Copy App Key to `SCHOOLDIGGER_APP_KEY`

Free tier: 5,000 requests/month

## Configuration Options

All settings in `.env` (defaults shown):

```bash
# Search parameters
MAX_PRICE=5000000           # Maximum property price
MIN_BEDROOMS=3              # Minimum bedrooms
AMENITY_RADIUS_MILES=2.0    # Max distance to amenities
POOL_AMENITY_THRESHOLD=0.5  # % of amenities needed with pool (50%)

# Scheduler
DAILY_RUN_HOUR=6            # Hour to run daily search (24h format)
DAILY_RUN_MINUTE=0          # Minute to run daily search
TIMEZONE=America/New_York   # Timezone for scheduler

# Database
DATABASE_PATH=homesearch.db # SQLite database file
```

## Usage

### Run a test search

Test on a single metro area without sending emails:

```bash
PYTHONPATH=src python3 -m homesearch.main --test --metro "San Francisco"
```

### Run the daily job once

Search all metros and send notifications:

```bash
PYTHONPATH=src python3 -m homesearch.main --once
```

### Run with scheduler (continuous)

Runs the daily job on a schedule (default: 6:00 AM):

```bash
PYTHONPATH=src python3 -m homesearch.main
```

### Check for sold properties only

Check tracked properties for sales without searching for new properties:

```bash
PYTHONPATH=src python3 -m homesearch.main --check-sold
```

### Start the web dashboard

View all tracked properties in a web browser:

```bash
PYTHONPATH=src python3 -m homesearch.main --web
```

Then open http://localhost:8000 in your browser.

Custom port:

```bash
PYTHONPATH=src python3 -m homesearch.main --web --port 3169
```

reload

```bash
PYTHONPATH=src python3 -m homesearch.main --web --reload --port 3169
```

## Web Dashboard Features

- **Dashboard overview** with statistics (total, active, pending, sold, with pool)
- **Filter properties** by status (active/pending/sold) and pool
- **Sort** by date, price, amenity score, or days on market
- **Property cards** showing:
  - Status badges and pool indicator
  - Price (with sale price if sold)
  - Address and specs (beds, baths, sqft)
  - Amenity completion percentage
  - School ratings
  - Price history
  - Days on market
- **Detail view** for each property with full price history and amenity details

## Project Structure

```
homesearch/
├── src/homesearch/
│   ├── main.py                 # CLI entry point
│   ├── config.py               # Settings management
│   ├── models.py               # Data models
│   ├── database.py             # SQLite persistence
│   ├── api/
│   │   ├── redfin_client.py    # Real estate data (free)
│   │   ├── overpass_client.py  # OpenStreetMap amenities (free)
│   │   ├── yelp_client.py      # Yelp amenities (free)
│   │   ├── google_places_client.py  # Backup amenities (paid)
│   │   └── schooldigger_client.py   # School ratings (free tier)
│   ├── services/
│   │   ├── property_service.py     # Property search orchestration
│   │   ├── amenity_service.py      # Multi-source amenity search
│   │   ├── filter_service.py       # Qualification logic
│   │   ├── distance_service.py     # Haversine calculations
│   │   └── sold_property_service.py # Sale tracking
│   ├── email/
│   │   ├── gmail_client.py     # SMTP email sender
│   │   └── templates/          # Email HTML templates
│   └── web/
│       ├── app.py              # FastAPI web application
│       └── templates/          # Web HTML templates
├── tests/
├── pyproject.toml
├── .env.example
└── README.md
```

## Estimated Costs

| Service       | Usage                         | Cost            |
| ------------- | ----------------------------- | --------------- |
| Redfin        | Web scraping                  | $0              |
| OpenStreetMap | Unlimited                     | $0              |
| Yelp Fusion   | 5,000/day free                | $0              |
| SchoolDigger  | 5,000/month free              | $0              |
| Google Places | ~200-500 calls/month (backup) | $8-20           |
| Gmail SMTP    | Free                          | $0              |
| **Total**     |                               | **$0-20/month** |

## Running Tests

```bash
# Install dev dependencies
pip install pytest pytest-asyncio pytest-cov

# Run tests
PYTHONPATH=src pytest tests/

# Run with coverage
PYTHONPATH=src pytest tests/ --cov=homesearch
```

## Logs

Logs are written to both console and `homesearch.log` file.

## Troubleshooting

### "Gmail authentication failed"

- Make sure you're using an App Password, not your regular Google password
- Ensure 2-factor authentication is enabled on your Google account

### "No properties found"

- Check that the metro area name is valid
- Verify your search criteria aren't too restrictive

### "Rate limited"

- The app has built-in rate limiting, but if you hit API limits, wait and try again
- Consider reducing search frequency

### Web server won't start

- Check that port 8000 (or your custom port) isn't in use
- Try a different port with `--port 3001`

## License

MIT
