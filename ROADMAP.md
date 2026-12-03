# Rebuild plan

A generic, shareable rebuild of a personal Windows voice assistant. Nothing about any one person, home,
business or network is in this repository. Every personal detail lives in the user's own `config.toml` and
`data/`, which are git-ignored, and is set up from the HUD's SETTINGS screen.

## Principles

- **Local first.** Speech, voice and memory run on the user's PC. The setup wizard asks which AI to use (a
  local server such as Ollama or LM Studio, a model server elsewhere on the network or over SSH, or Claude
  through the user's own subscription) and checks that it answers before saving.
- **Off unless configured.** Every integration (calendar, email, home devices, media servers) stays off
  until its section is filled in, so a new user starts with a working assistant and adds things one at a time.
- **No personal examples.** Examples in code, help text, tests and docs use neutral names (Sam, Springfield,
  example.com, 192.0.2.x).
- **Private features are opt-in.** Anything that reads or speaks personal content is off until the user turns
  it on. The first-run wizard asks about each one. Text messages (Phone Link) are off by default even when Phone
  Link is set up, and the wizard asks separately whether to show texts and whether to announce new ones.
- **Persona is configurable.** The assistant's name and how it addresses the user ("sir", a first name, or
  neither) are settings, not strings in the code.
- **Windows only, said plainly.** Phone Link, SyncBack, media keys and Edge profiles are Windows features.

## Done (stage 1)

- The original's code copied without history, with the business-only tools removed.
- Personal details replaced throughout code, tests and docs: names, places, addresses, accounts, local news,
  team themes.
- `persona.py`: "sir" in Jarvis's own messages follows `[assistant] user_name` ("sir", "ma'am", a name, or
  nothing).
- Texts default off. The SETTINGS screen, plus a first-run SETUP window: name and address, town and units, AI
  (this PC / network / SSH / Claude, with model discovery and a test), microphone and speaker, and the texts
  opt-in.
- The HUD starts even when no AI server answers yet, so SETUP can be reached.
- First run from a fresh copy: `Start-Jarvis.cmd` installs the packages (`uv sync`) and the voice models
  (speech recognition, Piper or Kokoro voice, wake word) download into `models/` on first use; after that
  Jarvis starts offline. Tested from a fresh copy with no config, packages or models.

## Done (stage 2)

- AI choices: one AUTO order (`[llm] order`) across local models, Claude and ChatGPT (through the user's own
  Codex CLI sign-in), plus REMOTE JARVIS, which passes questions to another Jarvis's AI.
- The remote API (`[remote]`) on several addresses, with routes and saved places, and a test script.
- The assistant's name everywhere it's seen or heard, and a custom wake-word guide.
- Home brands as self-describing modules (`home_brands.py`, a template and a contributor guide), so people
  can add brands they can test.
- HOME > + ADD DEVICES: a network scan for local devices, the cloud accounts' status, and set-up guided
  through SETTINGS with SAVE & CHECK.
- Announcements when a home service stops answering (silenceable), with NO ACCESS tiles that keep its devices on
  screen.
- Clickable web addresses in set-up and settings help, opened in the default browser.
- LINK TO ...: a second device uses the main Jarvis as if sitting at it (views, files, announcements,
  tools), with read-only linked settings.

## In progress: macOS (branch `mac-port`)

- Done: `src/jarvis/platforms/` (Windows and Mac behind the same functions), `Start-Jarvis.command`,
  Keychain secrets, Spotlight search, Finder, `pbcopy`, media keys and Music / Spotify, CoreAudio meeting
  detection, This Mac's disks in the FILESYSTEM map, restart from the HUD, tests on both in GitHub Actions.
- To test on a real Mac: voice (microphone permission, wake word, speech), the HUD window, permissions
  prompts, media keys, meeting muting.
- Later: lowering other apps' volume while Jarvis talks, the mini HUD window (Tk needs the main thread on
  macOS), texts from the Messages app (read-only, with Full Disk Access), Time Machine in place of SyncBack.

## Next

- Defaults in one place: `config.example.toml` as the base layer under `config.toml`, instead of defaults
  scattered through the code.
- Opt-in review for other personal features (email announcements, home presence, camera alerts).
- A check-my-setup command, a licence, and notes on integrations that use unofficial access.

## Original order

1. Core: config loading, the SETTINGS screen (already built in the original), and a first-run wizard.
2. Agent and AI backends: local, remote, and API, with the fallback between them.
3. Voice: wake word, speech-to-text, text-to-speech, mute and the Speak switch.
4. Web HUD: CORE view, COMMS LOG, quick commands, mini window.
5. Memory and reminders.
6. Integrations, a group at a time, each with its own settings section and notes:
   - calendar and email (Microsoft 365 and Google)
   - text messages (Phone Link, read-only)
   - weather, news (feeds chosen by the user, no built-in local station), routes and ETA
   - home devices (Roku, Google TV, Cast, Bose, printers, Lutron, LG, GE, Nest, Ring, Meross, Govee, Blueair,
     B-hyve, ChargePoint, MOCREO)
   - media (Plex, Radarr, Sonarr, qBittorrent), files and folders, SyncBack
   - phone and car remote API
7. Install guide, a check-my-setup command, licence, and notes on integrations that use unofficial access.

## Not carried over

Business-specific tools stay in the private original and aren't part of this rebuild.
