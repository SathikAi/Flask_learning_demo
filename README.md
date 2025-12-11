# Flask_learning_demo

This repository contains Flask demo apps and a Playwright-based scraper.

## Files
- `flask_structure.py` - simple Hello, World! Flask app
- `demo1_ytube.py` - YouTube query launcher demo
- `flask_demo_crypto.py` - Playwright-based CoinMarketCap scraper with Flask endpoints
- `requirements.txt` - pinned dependencies

## Setup

Create a venv and install dependencies:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

If you installed Playwright, run:

```powershell
python -m playwright install
```

## Run

Start a demo app, for example:

```powershell
python flask_structure.py
```

## Notes
- The `test_flask` folder contains a Python virtual environment and is intentionally ignored by `.gitignore`.
- To push changes to GitHub, add the remote and push using the commands below.

```powershell
git remote add origin https://github.com/SathikAi/Flask_learning_demo.git
git push -u origin main
```
