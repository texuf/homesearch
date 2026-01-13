To Get Started

1. Copy the environment file and add your keys:  
   cd /Users/austinellis/github/homesearch  
   cp .env.example .env

# Edit .env with your Yelp API key and Gmail credentials

2. Get your API keys:


    - Yelp (required, free): https://www.yelp.com/developers/v3/manage_app
    - Gmail App Password (required): https://myaccount.google.com/apppasswords
    - Google Places (optional backup): https://console.cloud.google.com

3. Run a test search:  
   PYTHONPATH=src python3 -m homesearch.main --test --metro "San Francisco"
4. Run the daily job once:  
   PYTHONPATH=src python3 -m homesearch.main --once
5. Run with scheduler (continuous):  
   PYTHONPATH=src python3 -m homesearch.main
