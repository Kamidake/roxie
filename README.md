# RoxieM3U playlist host

A small Render-ready service that publishes an M3U playlist from `streams.json`.

## Important source note
This project does not scrape RoxieStreams or extract third-party stream URLs. Add only HLS URLs that you own or are explicitly authorized to access and redistribute. The supplied `streams.json` contains a placeholder that must be replaced.

## Run locally
```bash
pip install -r requirements.txt
python server.py
```
Open:
- `http://localhost:10000/playlist.m3u`
- `http://localhost:10000/status.json`
- `http://localhost:10000/health`

## Add channels
Edit `streams.json`. Each entry supports:
- `name`: channel/event name
- `url`: authorized HTTP(S) stream URL
- `group`: playlist group
- `logo`: logo URL
- `tvg_id`: stable channel ID
- `referer`: optional HTTP referrer for compatible players
- `user_agent`: optional player user-agent override

The service refreshes the generated playlist every 15 minutes by default. You can change `REFRESH_SECONDS` in Render environment variables. `POST /refresh` triggers a manual refresh.

## Deploy to Render
1. Push this folder to a GitHub repository.
2. In Render, choose **New + → Blueprint** and select the repository.
3. Render reads `render.yaml` and deploys the web service.
4. Replace the example entry in `streams.json` with authorized stream details and redeploy.
5. Your playlist will be at `https://YOUR-SERVICE.onrender.com/playlist.m3u`.
