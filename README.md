# Tablet Deck

Turn an old tablet or phone into a Stream Deck style control panel for your Windows PC.
It runs as a small web server on the PC; the tablet just opens a page in its browser, so
there is nothing to install on the tablet. Works on very old devices too (tested target:
Android 4.4 with Chrome).

| Apps | Now Playing |
|---|---|
| ![Apps](docs/apps.png) | ![Now Playing](docs/media.png) |
| **Controls** | **System** |
| ![Controls](docs/controls.png) | ![System](docs/system.png) |

## Features

- **Apps**: up to 12 buttons that open apps, websites or run key shortcuts. Set them in `config.json`.
- **Now Playing**: title, artist, cover art, progress bar with seek, play/pause, next/previous, shuffle,
  repeat and a volume slider. Works with anything that shows up in the Windows media overlay
  (Spotify, YouTube in Chrome or Edge, and most players). The volume controls follow the app
  that is playing.
- **Controls**: mic mute (system-wide), call mute / camera / deafen / push to talk for
  Discord, Teams and Google Meet, PC volume, restore minimised windows, show desktop, lock.
- **System**: CPU, GPU and RAM with live graphs, disk space, network speed and a calendar.

## Requirements

- Windows 10 or 11
- Python 3.9 or newer
- A tablet or phone on the same Wi-Fi network, with any browser

## Setup

1. **Install.** Download or clone this repo, then in PowerShell inside the folder:

   ```powershell
   python -m pip install -r requirements.txt
   ```

2. **Allow it through the firewall.** Once, in PowerShell opened as administrator:

   ```powershell
   netsh advfirewall firewall add rule name="Tablet Deck" dir=in action=allow protocol=TCP localport=8765 profile=private
   ```

   `profile=private` keeps the port closed on public Wi-Fi (cafés, airports). It only opens on
   networks Windows treats as Private, so make sure your home Wi-Fi is set that way:
   *Settings > Network & internet > Wi-Fi > (your network) > Network profile type > Private*.

3. **Run it.**

   ```powershell
   python tabdeck.py
   ```

   It prints the address to open, for example `http://192.168.1.20:8765/`.

4. **Open it on the tablet.** Type that address into the tablet's browser. Tap anywhere once to go
   full screen. In Chrome, *Add to Home screen* gives you an icon that opens it full screen
   directly.

5. **Start it with Windows (optional).** Press `Win + R`, type `shell:startup`, and put a shortcut
   to `start-tabdeck.bat` in that folder. It runs the deck in the background with no window.
   To stop it, end `pythonw.exe` in Task Manager.

Changes to `config.json` or `deck.html` take effect after restarting the deck and reloading
the page on the tablet.

## Configuration

Everything you are likely to change is in `config.json`.

```json
{
  "port": 8765,
  "accent": "#3b82f6",
  "media_app": "spotify.exe",
  "colors": { "pink": "#ec4899", "blue": "#3b82f6" },
  "apps": [
    {"label": "Spotify", "icon": "music", "color": "pink", "open": "spotify:"}
  ]
}
```

| Key | What it does |
|---|---|
| `port` | Port the deck listens on. Update the firewall rule if you change it. |
| `accent` | Highlight colour used on the page (sliders, selected tab, today's date). |
| `media_app` | App whose volume the player controls when nothing is reported as playing. |
| `colors` | Named colours for the buttons. Add your own, e.g. `"teal": "#14b8a6"`. |
| `apps` | The buttons on the Apps page, in order. The first 12 are shown. |

### App buttons

Each button needs a `label` and one action:

| Action | Example | Use it for |
|---|---|---|
| `open` | `"open": "spotify:"` | Apps with a link scheme, websites, files, folders, programs on the PATH |
| `open` (list) | `"open": ["%LOCALAPPDATA%\\Programs\\App\\app.exe", "https://example.com"]` | Tries each in order: the first file that exists, otherwise the first link |
| `run` | `"run": "start chrome"` | Any command you could type in `cmd` |
| `keys` | `"keys": ["ctrl", "shift", "esc"]` | A keyboard shortcut |

Optional: `icon` (default `grid`) and `color` (a name from `colors`, default `blue`).

Icons: `cal camera chat code deafen expand folder globe grid headset lock mic micoff monitor moon
music mute next pause phone play prev pulse radio repeat restore scissors screenoff shuffle sliders
speaker sun sundim term trash vol vol+ vol-`

Key names: `a`–`z`, `0`–`9`, `f1`–`f24`, `ctrl shift alt win enter esc tab space backspace delete
left right up down home end pageup pagedown printscreen volup voldown volmute next prev playpause`

If something in `config.json` is wrong, the deck tells you which line or which button when it starts.

### Changing the page

The page itself (layout, CSS, JavaScript) is `deck.html`. Text in double braces, like `{{apps}}`,
is filled in by `tabdeck.py`, so leave those in place. The JavaScript is kept to ES5 so the page
still runs on old Android browsers.

## Optional access key

By default anyone on your network who knows the address can use the deck. To require a key,
set an environment variable before starting it (letters and digits only):

```powershell
setx DECK_TOKEN yourkey
```

Open a new PowerShell window, start the deck, then open `http://<pc-ip>:8765/?key=yourkey` once on
the tablet. The tablet remembers it; other devices get "Forbidden".

The deck also only accepts requests addressed to an IP or `localhost`, and button presses need a
header that other websites cannot send, so a web page open on your PC cannot press buttons.

## How the call buttons work

Discord, Teams and Meet only listen to their mute and camera shortcuts while their window is in
front. The call buttons bring each open call app forward for a moment, press its shortcut, and
then return to the window you were using.

| | Discord | Teams | Meet |
|---|---|---|---|
| Mute | Ctrl+Shift+M | Ctrl+Shift+M | Ctrl+D |
| Camera | | Ctrl+Shift+O | Ctrl+E |
| Deafen | Ctrl+Shift+D | | |

Meet only works when its tab is the active tab in the browser window. The **Mic** button is
different: it mutes the microphone in Windows itself, for every app.

## Troubleshooting

**The tablet shows OFFLINE or the page doesn't load**
- Check the deck is running (`pythonw.exe` or a `python tabdeck.py` window).
- Make sure the tablet and PC are on the same Wi-Fi.
- Add the firewall rule from step 2. The deck reminds you at startup if it can't find one.
- Check your Wi-Fi is set to **Private** in Windows (`Get-NetConnectionProfile` in PowerShell shows it).
  The firewall rule does not apply on Public networks.
- Your PC's IP may have changed after a restart. Run `ipconfig` and use the new address. Reserving
  an IP for your PC in your router settings stops this from happening.

**`extras: audio=False` or `media=False` at startup**
The lines below it say what is missing, and the deck prints the exact `pip` command to fix it.
Make sure you install into the same Python that runs the deck.

**Now Playing says "Nothing playing"**
- Start playback in the app first; Windows only reports media that is playing or paused.
- Open `http://localhost:8765/debug` on the PC to see what the deck receives and any errors.
- Repeat needs `winrt-Windows.Media` (included in `requirements.txt`).

**Shuffle, repeat or seeking flashes red**
The player refused the request. Not every app supports these through Windows. Seeking works in
browsers; Spotify may ignore it.

**Volume slider changes the whole PC volume**
The playing app has no audio session yet, or Windows doesn't say which app it is. Play something
first, or set `media_app` in `config.json`.

**"Port 8765 is already in use"**
The deck is probably already running in the background. End `pythonw.exe` in Task Manager, or
change `port` in `config.json`.

**A call button flashes red**
No Discord, Teams or Meet window was found. Meet must be the active tab, and Discord must have
its window open (not only in the tray).

## Files

| File | |
|---|---|
| `tabdeck.py` | The server: actions, PC stats, media, web server |
| `deck.html` | The page shown on the tablet |
| `config.json` | Your buttons and settings |
| `requirements.txt` | Python packages |
| `start-tabdeck.bat` | Starts the deck in the background |
