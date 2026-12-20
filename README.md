# Trench pump guard

A small program that keeps a submersible sump or trench pump from running dry. It watches the pump's outlet hose
with a camera, and when the stream of water weakens or stops, it cuts the power through a smart plug.

A submersible pump overheats if it runs without water. The usual fix is a float switch. This is for places where
that isn't practical, and it gives you a few extras: a live dashboard, a history of every run, rain data to compare
against, a clip of the seconds before each shutoff, and phone alerts.

> **Read this first.** This is a hobby project that controls mains power to a pump. It can fail: a camera can go
> offline, a lens can fog, the detector can be wrong. It fails safe where it can (see below), but it is not a
> certified safety device. Don't rely on it where a dry run would be dangerous or costly. Use at your own risk.

## What it does

- **Guard.** While the pump is on, it watches the hose outlet about once a second. It has two ways to measure:
  - **Night (dark picture):** how far the bright water jet reaches from the outlet.
  - **Day (bright picture):** how much the water surface near the outlet ripples. In daylight, pavement and gravel
    texture look like a jet, but they don't move; flowing water does.

  It picks the mode from the picture's brightness when each run starts, and turns the pump off when:
  - at night, the stream falls below 70% of that run's peak, twice in a row;
  - by day, the water stops moving for 10 seconds;
  - no water shows up within 30 seconds of starting (90 seconds by day, since flow takes longer to show);
  - it gets no fresh camera frame for 15 seconds;
  - the run goes past 20 minutes;
  - the program stops or crashes (it turns the pump off on its way out).
- **Camera-loss resume.** If the camera picture drops mid-run, the pump is cut for safety. If the picture comes
  back within 10 minutes, the pump turns back on and the same run continues.
- **Auto-restart (optional, off by default).** A dashboard switch starts the pump again 30 minutes after every stop
  (waiting out any rest period first).
- **Rest period.** After an automatic stop for low or no flow, the pump stays off for 30 minutes so the trench can
  refill. Starts from the plug's own app are switched back off. The dashboard's "Start anyway" overrides the rest,
  and the guard still watches that run.
- **Dashboard.** Live video of the hose outlet at the camera's frame rate, the measured stream length against the
  shutoff line, Start and Stop buttons, and a frame-rate counter.
- **History.** Every run is saved (start, end, peak, who started it, why it stopped) in a local SQLite file, with
  rain totals from [Open-Meteo](https://open-meteo.com/) so you can see whether more water in the ground means
  more outflow.
- **Shutoff clips.** The 10 seconds before every shutoff are saved as a short video and attached to the run.
- **Alerts.** A desktop notification on every automatic shutoff, and optional phone push notifications through an
  installable web app (PWA).
- **Remote access (optional).** Reach the dashboard from your phone through a Cloudflare Tunnel, behind a
  passcode login.

## What you need

- A **Tapo smart plug** that the program can control. Built and tested with a Tapo P400M (a 2-outlet plug).
  Other Tapo plugs that work with [python-kasa](https://github.com/python-kasa/python-kasa) should work too, but I
  haven't tried them.
- A **Tapo camera** with an RTSP stream, pointed at the hose outlet. Built and tested with a Tapo C260. The camera
  must send an H.264 `stream2` at 1280x720.
- A computer that stays on and is on the same network as both: macOS is what it was built on. Linux should work
  (see [Other computers](#other-computers)). It has not been tried on Windows.
- Python 3.10 or newer, and [ffmpeg](https://ffmpeg.org/) on your `PATH`.

## Set up

### 1. Install

```bash
git clone <this repo> trench-pump && cd trench-pump
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
brew install ffmpeg          # or: apt install ffmpeg
```

### 2. Prepare the camera

In the Tapo app, open the camera's settings, then **Advanced settings > Camera Account**, and create a camera
account. This is separate from your Tapo login. The program reads the video with it. Note the camera's and the
plug's IP addresses (in the app's device info, or your router's list), and give both a fixed address on your router
so they don't change.

### 3. Configure

```bash
cp config.example.json config.json
cp .env.example .env
```

Edit `config.json`: the plug and camera addresses, the outlet's name, your coordinates if you want rain data, and
leave `jet_band` for the next step. Put your passwords in `.env`. Neither file is committed (see `.gitignore`).
Passwords stay out of `config.json` on purpose.

Instead of a `.env` file you can export those variables from anywhere, such as your keychain. On macOS:

```bash
security add-generic-password -a tapo -s tapo-pump-password -w         # prompts for the password
export TAPO_PASSWORD=$(security find-generic-password -s tapo-pump-password -w)
```

Check the plug connection and find the outlet's exact name:

```bash
set -a; . ./.env; set +a
python tools/find_outlets.py
```

### 4. Aim the detector (calibrate)

The night detector only looks at a thin band of the picture: the strip the water crosses, just past the hose
outlet. The day detector looks at a larger area (`day_box`) where the outflow spreads and ripples.

```bash
python tools/calibrate.py
```

It saves `calibration.jpg` with the night band in blue and the day area in yellow, and prints both readings. Move
them in `config.json` (`jet_band` is `[left, top, right, bottom]`, `day_box` is `[left, right, top, bottom]`, both in
1280x720 pixels) until the band covers the jet's path and the day area covers the water that ripples while the pump
runs. Then:

1. With the pump off, the reading should be low (around 0 to 25).
2. Run the pump and run it again. The reading should be well above `min_stream` (default 60). Mine reads about
   190 with a full stream and about 100 with half.

By day, the water-movement reading should be under about 20 with the pump off and well above 60 while water
flows (mine reads 80 to 300).

If the readings are close together, the box is in the wrong place or the lighting is poor. Dim light works, but the
camera's frame rate drops (about 11 fps at night on mine), and infrared night vision can wash out a thin stream.

### 5. Run

```bash
./run.sh
```

Open <http://127.0.0.1:8765>. The page is only reachable from the computer running it unless you set up remote
access.

**Before you trust it:** start the pump from the dashboard and confirm the guard sees water. Then pull the hose
out of view, or block the outlet, and confirm the pump shuts off. Do this every time you change the camera angle.

## Settings

All in `config.json`:

| Setting | Default | Meaning |
|---|---|---|
| `plug_ip`, `camera_ip` | (required) | Local addresses of the plug and camera |
| `outlet_name` | `Pump` | Name of the outlet in the Tapo app |
| `jet_band` | (required) | Measuring band, `[left, top, right, bottom]` in 1280x720 pixels |
| `drop_percent` | `70` | Shut off when the stream falls below this share of the run's peak |
| `min_stream` | `60` | A run whose peak never gets this high counts as "no water" |
| `rest_minutes` | `30` | How long the pump rests after an automatic stop |
| `max_run_minutes` | `20` | Longest single run |
| `detect_threshold` | `12` | How bright a streak must be to count as water (night) |
| `day_box` | `[440, 640, 320, 560]` | Daylight measuring area, `[left, right, top, bottom]` in 1280x720 pixels |
| `day_brightness` | `125` | Picture brightness (0 to 255) above which the day measurement is used |
| `auto_restart_minutes` | `30` | Delay for the dashboard's auto-restart switch |
| `latitude`, `longitude`, `place_name` | none | For rain history and forecast. Leave out to skip rain |
| `port` | `8765` | Dashboard port |
| `data_dir` | `~/.trench-pump` | Where history, clips and keys are stored |

## Phone alerts (installable app)

The dashboard is an installable web app that can send push notifications. This needs a secure address, so it
works through a tunnel or your own HTTPS domain, not `http://127.0.0.1`.

1. Open the dashboard address on your phone and sign in.
2. iPhone: tap Share, then **Add to Home Screen**, and open it from the Home Screen (needs iOS 16.4 or later).
   Android: install from Chrome's menu.
3. In the app, tap **Enable phone alerts**, allow notifications, then tap **Send a test alert**.

Push messages travel through Apple's or Google's push services, as with any web push. They contain only a short
status line. Notification keys are generated on first run and kept in `data_dir`. Each phone is tied to the exact
address it subscribed from: if the address changes (a new quick tunnel, say), delete the app, open the new address,
add it again and re-enable alerts.

## Remote access

To reach the dashboard away from home, put it behind a Cloudflare Tunnel:

```bash
brew install cloudflared
cloudflared tunnel --url http://127.0.0.1:8765      # prints a random https://....trycloudflare.com address
```

That address changes every time the tunnel restarts. For a permanent address, use a
[named tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) on a domain you own.

**Set `DASHBOARD_PASSCODE` before you start a tunnel.** Anyone who reaches that address could otherwise see your
camera and start your pump. With a passcode set:

- Visits through the tunnel get a login page. Nothing else (video, status, controls, clips, alerts) is served
  without it. Without a passcode, remote visits are refused outright.
- Five wrong tries lock the login for 10 minutes, and every attempt is logged.
- A successful login keeps that device signed in for 30 days.
- Visits straight from the computer itself don't need the passcode.

Use a long passcode you don't use anywhere else. Keep the address private too. If you want more, put
[Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/policies/access/) in front of a named tunnel
as a second lock.

## Keeping it running on low power

The guard needs the computer awake, plugged in, and on your network. The camera decoding is the main power draw.

- On macOS, `run.sh` already uses `caffeinate -i`, so the computer won't sleep from being idle.
- Let the **display** sleep (System Settings, Lock Screen, turn display off after 1 minute). That doesn't stop the
  program or the tunnel.
- **Low Power Mode** (System Settings, Battery) is fine to leave on.
- On a laptop, keep it plugged in. Closing the lid puts it to sleep unless an external display is attached, or you
  run `sudo pmset -a disablesleep 1`. Undo that with `sudo pmset -a disablesleep 0` when you're done.
- The best low-power option is a small always-on computer such as a Raspberry Pi. See below.

## Other computers

Nothing is macOS-only except the nicety of `caffeinate` and the Keychain examples. Desktop notifications use
`osascript` on macOS and `notify-send` elsewhere. A Raspberry Pi or Linux box needs Python, ffmpeg and
`pip install -r requirements.txt`; decoding 720p video continuously is the heavy part, so a Pi 4 or better is
sensible. This path is untested here.

## Files

| Path | What it is |
|---|---|
| `pump_app.py` | The guard, camera reader and web server (one process, so the guard is always running) |
| `jet.py` | The stream detector |
| `history.py` | Run history and rain data (SQLite) |
| `config.py` | Reads `config.json` and the environment |
| `static/` | The dashboard page and the installable-app files |
| `tools/calibrate.py` | Shows where the detector is looking |
| `tools/find_outlets.py` | Lists the plug's outlets |
| `run.sh` | Starts everything |

## Privacy

Everything runs on your computer. Your address, camera, location and passwords stay in `config.json`, `.env` and
the data folder, and none of those are committed. The program talks out only to: your plug and camera on the local
network; the Tapo cloud (through python-kasa, to log in to the plug); Open-Meteo, with the coordinates you set
(for rain data); Apple's and Google's push services (only if you turn on phone alerts); and Cloudflare (only if you
run a tunnel).

## Limits

- It looks for water in the camera image. A dirty or fogged lens, a spider web, or a changed camera angle can fool
  it. Re-run the calibrate tool after anything changes.
- If the computer, the network, the camera or the program goes down, the guard goes with it. The program turns the
  pump off when it exits normally, but it can't act after a power cut or a hard crash.
- Thresholds are tuned to one setup. Expect to adjust them.
- Turn off any auto-off timer on the outlet in the Tapo app. It cuts runs short, and the guard records those stops
  as "turned off outside the dashboard".

## License

MIT. See `LICENSE`.
