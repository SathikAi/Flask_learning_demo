from flask import Flask, redirect, request, render_template_string, url_for
import webbrowser
import requests
import re
import time

app = Flask(__name__)

# Default query (from your script)
DEFAULT_QUERY = "Ilayaraja tamil songs"

# Simple index page with buttons to try both approaches
INDEX_HTML = """
<!doctype html>
<title>YouTube Quick Launcher</title>
<h2>YouTube Quick Launcher</h2>
<p>Query: <strong>{{query}}</strong></p>
<form action="{{ url_for('open_search') }}" method="get" style="display:inline;">
  <input type="hidden" name="q" value="{{query}}">
  <button type="submit">Open YouTube Search (reliable)</button>
</form>

<form action="{{ url_for('open_first_video') }}" method="get" style="display:inline; margin-left:10px;">
  <input type="hidden" name="q" value="{{query}}">
  <button type="submit">Open First Video (try)</button>
</form>

<p style="margin-top:20px;">
  If you're running this locally and want the server to open the page on the machine running Flask, use the "Open YouTube Search" button.
</p>
"""

@app.route('/')
def index():
    q = request.args.get('q', DEFAULT_QUERY)
    return render_template_string(INDEX_HTML, query=q)

@app.route('/open_search')
def open_search():
    """
    Option A — Redirect the user to the YouTube search results page for the query.
    This is reliable and doesn't try to control the user's desktop.
    """
    q = request.args.get('q', DEFAULT_QUERY)
    # Build YouTube search URL
    yt_search_url = "https://www.youtube.com/results"
    params = {"search_query": q}
    # Construct redirect URL (you can also open with webbrowser if you are running locally)
    redirect_url = f"{yt_search_url}?search_query={requests.utils.requote_uri(q)}"
    # If you want the server process (the machine running Flask) to open a browser window locally:
    # webbrowser.open(redirect_url)
    return redirect(redirect_url)

@app.route('/open_first_video')
def open_first_video():
    """
    Option B — Try to fetch YouTube search results and redirect to the first video.
    This attempts to find the first '/watch?v=...' link in the HTML. Not guaranteed
    because YouTube heavily relies on JS, and markup might change.
    """
    q = request.args.get('q', DEFAULT_QUERY)
    # Build request to YouTube search
    search_url = "https://www.youtube.com/results"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
    }
    params = {"search_query": q}

    try:
        resp = requests.get(search_url, params=params, headers=headers, timeout=10)
        html = resp.text

        # Try to find the first '/watch?v=' occurrence using regex
        # This is a simple approach: find href="/watch?v=..."
        match = re.search(r'href=\"(/watch\?v=[^\"]+)\"', html)
        if not match:
            # fallback: search for watch?v= anywhere
            match = re.search(r'(/watch\?v=[A-Za-z0-9_\-]{6,})', html)

        if match:
            video_path = match.group(1)
            video_url = f"https://www.youtube.com{video_path}"
            # Optionally open on server machine (uncomment if you want local open)
            # webbrowser.open(video_url)
            return redirect(video_url)
        else:
            # Could not find video in static HTML — redirect to search results instead
            fallback = f"https://www.youtube.com/results?search_query={requests.utils.requote_uri(q)}"
            return redirect(fallback)
    except Exception as e:
        # On error, redirect to search results
        fallback = f"https://www.youtube.com/results?search_query={requests.utils.requote_uri(q)}"
        return redirect(fallback)

if __name__ == "__main__":
    # Run the Flask app on localhost. Access http://127.0.0.1:5000/
    # Use debug=False in production.
    app.run(host="127.0.0.1", port=5000, debug=True)
