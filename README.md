# Artillery

A web UI for [gallery-dl](https://github.com/mikf/gallery-dl). Create download tasks, schedule them, watch them run. Built to live in Docker on Unraid.

![Dashboard](screenshots/dashboard.png)

---

## What it does

- **Tasks** — give a task a name, a list of URLs, and a cron schedule. Artillery runs gallery-dl for you and keeps the logs.
- **Media wall** — the dashboard shows a scrolling wall of your recent downloads so you can see what came in.
- **Quick download** — one-off download without creating a task.
- **Stats** — per-task run history, success/fail tracking, and downloadable archived logs.
- **Config** — edit your `gallery-dl.conf` from the browser. Backup and restore tasks + config as a zip.
- **Kiosks** *(early)* — upload images and display them fullscreen in a browser. Good for a Pi on a TV.

---

## Screenshots

| | |
|---|---|
| ![Tasks](screenshots/tasks.png) | ![Stats](screenshots/stats.png) |
| ![Config](screenshots/config.png) | ![Kiosks](screenshots/kiosks.png) |

---

## Docker

```bash
docker run -d \
  --name artillery \
  -p 8088:80 \
  -e PUID=99 \
  -e PGID=100 \
  -e TZ=America/New_York \
  -v /mnt/user/appdata/artillery/config:/config \
  -v /mnt/user/appdata/artillery/tasks:/tasks \
  -v /mnt/user/pictures:/downloads \
  obviousviking/artillery
```

| Volume | Purpose |
|---|---|
| `/config` | gallery-dl config, task schedules, kiosk data |
| `/tasks` | one folder per task — logs, URLs, run history |
| `/downloads` | where gallery-dl puts files |

gallery-dl updates itself on container start.

### Updating this fork

Run `sh recreate.sh` from the fork checkout on the Docker host after these
changes have been committed and pushed to your fork. It pulls with
`--ff-only`, builds `artillery:fork`, then replaces the container using the
existing config, task and download mounts. It does not deploy unpushed local
changes from another machine. Stop active downloads before recreating.

The image requires gallery-dl 1.32.18 or newer for updated Instagram GraphQL
handling; gallery-dl and yt-dlp are also upgraded at startup. The default
tool cache lives in `/config/.cache` (override with `XDG_CACHE_HOME`). A custom
`cache.file` setting in `gallery-dl.conf` still takes precedence.

Hotleak downloads sleep before each media extraction/download (15–45 seconds
by default; `ARTILLERY_STREAM_VIDEO_SLEEP` sets the minimum, 0 disables it).
Failed yt-dlp extraction is attempted once per video per run rather than
immediately retried, so later images can still be processed. Failed videos
are retried on a later run; this does not remove a server-side rate limit.
After a Hotleak video returns HTTP 429, Artillery skips all remaining Hotleak
videos in that run (including other creators in the same URL list), while
continuing images. Skipped videos are not marked downloaded or archived.
The video skip resets automatically for each new task or one-time run.

If Artillery shares a Gluetun VPN container's network (`--net=container:gluetun`),
you can enable automatic IP rotation in **Config → VPN (Gluetun)** (or via
`GLUETUN_AUTO_RECONNECT=1`, `GLUETUN_URL=http://127.0.0.1:8000`, and optional
`GLUETUN_API_KEY`). After a Hotleak run hits HTTP 429 and any other in-flight
tasks finish, Artillery calls Gluetun's HTTP control server (`PUT /v1/vpn/status`)
to reconnect the VPN tunnel and obtain a fresh public IP before queued/next runs start.

Local regression checks: install `requirements.txt`, then run
`python -m unittest discover -s tests -v`. These checks do not contact sites
or require cookies. Debug logs and browser captures can contain session
credentials; do not commit them. They are excluded from Docker builds.
Local browser captures, cookie exports and download logs are also gitignored.

`TZ` (e.g. `Asia/Seoul`, `America/New_York`) controls the timezone used for scheduling and for timestamps shown in the UI (Stats/History, last run, logs). If it's not set, the container defaults to UTC.

### Docker Compose

Prefer Compose? Same setup:

```yaml
services:
  artillery:
    image: obviousviking/artillery
    container_name: artillery
    ports:
      - "8088:80"
    environment:
      - PUID=99
      - PGID=100
      - TZ=America/New_York
    volumes:
      - ./config:/config
      - ./tasks:/tasks
      - ./downloads:/downloads
    restart: unless-stopped
```

```bash
docker compose up -d
```

(Windows: point the volumes at whatever local paths you're using, e.g. `C:/artillery/config:/config`, and drop `PUID`/`PGID` — those only matter on Linux hosts.)

---

## Unraid

Install from Community Applications. Map `/config` and `/tasks` to appdata, `/downloads` to wherever your media lives. Set PUID/PGID to match your Unraid user (usually 99/100).

Unraid injects `TZ` automatically from your server's Date/Time settings, even though it's not a field on the template — so timestamps normally just match your Unraid server's configured timezone with no extra setup. To run Artillery on a different timezone than the rest of your server, add a variable manually: container **Edit** → *Add another Path, Port, Variable, Label or Device* → Variable, key `TZ`, value e.g. `Asia/Seoul`.

---

## Kiosk mode (dedicated display)

Open a kiosk URL in Chromium with `--kiosk` and it runs fullscreen with no browser chrome:

```bash
# Linux / Raspberry Pi
chromium-browser --kiosk --incognito "http://your-server/kiosk/name"

# Windows
"C:\Program Files\Google\Chrome\Application\chrome.exe" --kiosk "http://your-server/kiosk/name"
```

The manage page generates these commands for you.

---

## Stack

Flask · gunicorn · gallery-dl · APScheduler · Bootstrap 5 · Docker
