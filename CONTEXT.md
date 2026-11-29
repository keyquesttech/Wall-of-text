# Wall of Text: project context

Hand-over for a new session, updated 29 Nov 2026. It covers what exists, how it fits together,
what was decided and why, and what is still open.

Read next:
- `BUILD_PLAN.md`: the full plan.
- `design-handoff/HANDOFF.md`: the UI spec. It is the source of truth for screens; `design-handoff/` is never edited.
- `print-templates/PRINT_TEMPLATES.md`: everything printed.
- `docs/PROGRESS.md`: a dated log of every change, newest first.

## 1. Where everything is

| What | Where |
|---|---|
| Code | GitHub `keyquesttech/Wall-of-text` (**public**), branch `main`. Working copy on the Pi at `~/Wall_of_text` |
| Running app | `http://walloftext.local/`, port 80 |
| Installed copy | `/opt/walloftext` (code + `venv`), service `walloftext.service`, user `walloftext` |
| Data | `/var/lib/walloftext`: SQLite `walloftext.db`, uploaded fonts, `secrets.json` (0600: Google client + refresh token, Telegram bot token, email app password) |
| Passwords | `/etc/walloftext/passwords.txt`: site `root`, setup Wi-Fi `rootroot` (defaults, still in use) |
| Linux login | user `pi`. The Pi pushes to GitHub with a deploy key (`~/.ssh/walloftext_deploy`, host alias `github-walloftext`). `gh` is not signed in |
| Node (build only) | `~/.local/node` on the Pi (Node 22). The Pi serves the built `frontend/dist`; Node isn't used at run time |
| Public web pages | GitHub Pages from `docs/` (`index.html`, `privacy.html`), only needed by an External Google project |

## 2. Hardware (as known on 29 Nov)

- **Pi:** Raspberry Pi 4, Raspberry Pi OS Lite 64-bit (Debian 13 trixie), NetworkManager 1.52, Python 3.13. There is no battery clock.
- **Printer:** Gprinter CSN-A4, USB `0fe6:811e`, `/dev/usb/lp0` (udev adds `/dev/walloftext-printer`), 384 dots wide.
  - Prints `GS v 0` raster in back-to-back 128-row bands; a pause between bands leaves streaks.
  - Darkness is set with `ESC 7`; 120 reads well.
  - Paper-out is detected through `DLE EOT 4` (bits `0x60`).
  - Every print is rotated 180°, controlled in Settings › Printer.
  - It was unplugged for most of the late work, so the app showed it offline.
- **Buttons and panel light:** set up in Settings › Hardware › Buttons and › Lights. Defaults are GPIO17 (button 1), GPIO27 (optional button 2, off until added) and GPIO18 (panel light); each can be switched off or moved to another pin.
- **Auxiliary fan:** currently on **GPIO16**.
  - The pin is driven high, but the fan didn't spin. The likely cause is wiring: a GPIO pin can't power a fan, so it needs a MOSFET/NPN with a flyback diode, or a relay (often active-low, so turn on "Inverted output").
  - Control is either Speed (PWM) or On / off (no PWM).
  - The Fan page shows what the pin is outputting.
- **WS2812 LED strip:**
  - SPI is enabled by `deploy/enable_spi.sh` (`dtoverlay=spi0-0cs`, `core_freq_min=500`); `/dev/spidev0.0` exists. Data goes to GPIO10, header pin 19.
  - Green first showed as blue, which was a wrong colour order: the "Test colours" button finds the order (likely BRG).
  - Green then looked white-ish, fixed with gamma 2.6.
  - Not yet confirmed by the user after those two fixes.
- **Wi-Fi setup network and captive portal:** code done, not yet tried with a phone.

## 3. Architecture in one screen

- **Backend** `backend/walloftext/`: FastAPI, one process. Main parts:
  - `api/`: routes (`google.py`, `fortunes.py`, `device.py` includes `/hw/*` and `/device/time`)
  - `auth/`
  - `net/`: Wi-Fi state machine over nmcli
  - `render/`: one renderer for preview and paper; the print kit is in `render/kit/`
  - `queue/`: persistent queue and worker
  - `printer/`
  - `scheduler/engine.py`: missed-run policies (late_60, skip, always, notice), one-off schedules (`once_on`), quiet hours, holiday mode, daily limit, conditions
  - `sources/`: weather (Open-Meteo), `google.py` (Calendar + Tasks API, in-app sign-in), fortunes
  - `remote/`: email IMAP, `telegram.py`, `bot.py` (commands/templates/ask-how-to-print), `pipeline.py`, approval `inbox.py`
  - `hw/`: `manager.py` rebuilds button/LED/fan/strip on settings change, `pins.py` clash checks, `fan.py`, `neopixel.py`, `system.py` time/NTP
  - `restarts.py`: scheduled restart
  - `usb_backup.py`
  - `actions.py`: quick actions, fair fortune picks and CSV parsing
  - `templates_lists.py`: templates and the List
- **Frontend** `frontend/`: Preact + TypeScript + Vite. `design-handoff/tokens.css` is the base stylesheet, with `src/styles.css` on top.
  - Settings pages are in `src/routes/settings/pages.tsx` (`SETTINGS_PAGES` sets groups and order) and `remote.tsx` (Email, Telegram connection).
  - `src/components/controls.tsx`: Slider, NumberField, Select, TimeField, ColourWheel. Use these, not native range/number/select/time inputs.
  - `src/lib/crisp.ts` redraws every print preview at its exact on-screen pixel size, so previews stay sharp at any screen density.
- **Framework-free pages** `setup-ui/`: Wi-Fi setup, Sign in, guest note `/note`.
- **Deploy** `deploy/`:
  - `install.sh` (`--update` for normal deploys)
  - `enable_spi.sh`
  - systemd unit: Type=notify, watchdog, groups include `gpio` and `spi`
  - polkit rule: nmcli, reboot, udisks, timedated
  - udev, `deploy.ps1` (Windows)
- **Print documents:** the format is in `docs/DOCUMENT.md`. The preview PNG equals the printed bitmap (golden tests in `backend/tests/golden/`, regenerated with `tools/update_goldens.py`), except for the 180° rotation.

## 4. What the app does now (by Settings group)

- **Create:**
  - Modes: Text, Draw, Image, **List** (one shared checklist that empties once printed), Templates.
  - Quick chips: weather, agenda, fortune, reprint last, routines. They stay visible when the printer is offline.
  - **Schedule** button: schedules only that message, once or repeating. The full editor is in Schedules.
- **Schedules:** **New** opens the full editor, with "Start from" chips and Repeat / Once / No set time. Routines are made of blocks. The List is not a block.
- **Settings**, in six groups:
  - **Printing:** Printer (incl. Print timing: measured paper speed) · Print design (end line on/off) · Paper roll (roll length, length calibration slip) · Fonts · History (up to forever)
  - **What it prints:** Weather (default King's Cross, London N1C 4BP; Open-Meteo, or Met Office DataHub with an API key, falling back to Open-Meteo) · Google Calendar & Tasks · Fortunes (CSV upload, no repeats within a round)
  - **Messages:** Waiting for your OK · Guest page · Email · Telegram (connection, people, print style, commands, templates)
  - **Time & schedules:** Schedules (missed-print policy incl. "print a note") · Date & time (NTP or set by hand, time zone)
  - **Hardware:** Buttons (1 and an optional 2) · Lights (panel light and/or LED strip: one-line or mirrored-sides layout, effects per status incl. "scheduled print coming up" with a lead time, colour wheel editor, colour-order test) · Fan
  - **System:** Wi-Fi · Passwords & access · Backup (incl. USB) · Device (status, scheduled restart, power) · Logs (the app's own log and what it keeps) · Display
- **Google:**
  - Your own Cloud project with a "Desktop app" client. The user's project is **Internal** (Workspace).
  - Sign-in: paste the client ID and secret, open Google, then paste back the `http://127.0.0.1:53682/?code=…` address. This works because Google allows no redirect to `.local`.
  - Guide: `docs/GOOGLE_SETUP.md`.
- **Telegram bot:**
  - Built-in commands: /help /settings /templates /cancel.
  - Custom commands: reply with text, print an action, or set the style for the next message.
  - Optional "ask how to print" buttons.
  - Styles: message slip, plain, big, checklist; size S–XL.
- **Removed on purpose:**
  - SMS: gone everywhere, and the API refuses phone numbers.
  - The 4-step schedule wizard.
  - iCal links: replaced by the Calendar API.
  - The PC-made Google token tool.
  - The Shopping list chip and its schedule block.

## 5. How to work on it

On the Pi, in `~/Wall_of_text`:

```bash
cd backend && ../.venv/bin/python -m pytest -q          # 313 tests, ~70 s
cd frontend && PATH=$HOME/.local/node/bin:$PATH npm run build
tools/smoke/run_server.sh &                              # mock backend on :8099 (fresh data each start; password root)
.venv/bin/python tools/smoke/smoke.py && .venv/bin/python tools/smoke/a11y.py   # a11y must report 0 serious/critical
sudo bash deploy/install.sh --update                     # deploy: needs the user's sudo password
```

How the user works:
- After a change is finished and checked, offer to push and deploy, and ask first. The user answers "Push and deploy".
- Deploy by running `sudo bash deploy/install.sh --update` in a terminal tab. The user types the sudo password there, says "Done", and then the result is checked:
  - the service is active and the health check returns OK
  - the log since the restart has no errors
  - the new code is present in `/opt/walloftext`

Gotchas:
- `tools/smoke/run_server.sh` wipes its temp data dir. Start it on its own (background), not chained with `||`, or the shell safety check blocks it. Restart it after backend changes.
- **Time-of-day traps in tests:** quiet hours default to 22:00–07:30 and dim the strip and hold remote messages; one-off schedules made "30 min from now" sort first near midnight. Tests should switch quiet hours off or pick things by name.
- Settings are one JSON document merged over `DEFAULTS` (`store/settings.py`): keys not in DEFAULTS are dropped, and lists are replaced whole.
- DB migrations are a list in `store/db.py`; never remove an applied one. The Pi is at version 10 (12 after the cut-lines deploy).
- httpx logs are kept at WARNING and a formatter blanks bot tokens (`app.py`), because Telegram URLs contain the token.
- A full `install.sh` (no flag) factory-resets and forgets the home Wi-Fi. Use `--update`.
- `gh` isn't signed in, so GitHub settings (Pages and the like) are done by the user in the browser.

## 6. Privacy and secrets

- An audit on 25 Nov of every file and all commits found no credentials in the repo. Personal details were removed from the current files, and `.gitignore` blocks env files, keys, databases, backups and Google sign-in files.
- The user chose **not** to rewrite history. Their name and work email remain as the author of the past commits.
- Until 28 Nov the Telegram bot token was written to the Pi's journal by httpx; that is now fixed. The user was advised to `/revoke` the token with BotFather and paste a new one in Settings › Telegram. **Not confirmed done.**

## 7. Still open

- **Hardware:** wire the fan through a transistor/MOSFET or relay and confirm with Test; confirm the strip colours; wire and test the button(s) and panel light (30 s reset hold; with button 2 fitted, both held together); watch the print-progress bar on the strip during a real print; run Print timing on the real printer; try a real Met Office key.
  - The user keeps a hardware test checklist in Claude's memory. Leave it alone unless asked.
- **Phone tests:** the setup network and captive portal; `walloftext.local` from Windows, iPhone and Android.
- **Accounts:** confirm the Google sign-in, Gmail and Telegram with the real accounts; rotate the Telegram token.
- **Passwords:** change the defaults (`root` / `rootroot`) in Settings › Passwords & access.
- **Reliability:** a 24-hour soak (`tools/soak.py`) and 20 power cycles (`docs/PI_TESTING.md`).
- **Optional:** Phase 9 master SD image; HTTPS + service worker (not possible over plain HTTP).
