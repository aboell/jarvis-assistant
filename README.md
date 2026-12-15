# Jarvis

A JARVIS-style voice assistant for **Windows and macOS**, with a web HUD, where **the AI runs on hardware
you own**:

| Part | Engine | Runs on |
|---|---|---|
| Brain (language model, tool calling) | Any OpenAI-compatible local server: **LM Studio** or **Ollama** on this computer, a model server elsewhere on your network, or one reached over SSH. Optionally **Claude** through your own Claude subscription | Your GPU / CPU |
| Speech-to-text | **faster-whisper** | CPU |
| Text-to-speech | **Kokoro** (or **Phonon** or **Piper**, optional extras) | CPU |
| Wake word ("hey jarvis") | **openWakeWord** | CPU |
| Memory search (embeddings) | an embedding model on the same local server | GPU / CPU |

Ordinary internet *data* services are used where useful (Open-Meteo weather, Wikipedia, news feeds,
Microsoft Graph for calendar and mail), but no cloud AI unless you opt in to Claude. `llm.base_url` is checked
at startup and Jarvis refuses to run against a public-internet AI endpoint.

Runs on Windows 10/11 and on Macs with Apple Silicon and macOS 14 or later. The Mac version is newer; see
[On a Mac](#on-a-mac) for what's different. Examples below use Windows paths and commands; the Mac ones are
in that section. Both run the same code, settings and HUD, and a Mac and a PC can link to each other.

Away from the desk, the **Jarvis Auto** Android app talks to your Jarvis from your phone, from **Android
Auto** in the car and from a **Wear OS** watch, and the sideloaded **Jarvis Helper** app brings your text
messages in. See [Phone, car and watch apps](#phone-car-and-watch-apps-jarvis-auto). They're in testing:
email **jarvis@andy.b-4.cc** to join.

## System requirements

Speech recognition (Whisper), the voice (Kokoro or Phonon) and the wake word always run on this computer's
CPU. What differs is where the AI model runs. Jarvis itself uses about 2 GB of RAM.

### AI on the same machine (Ollama or LM Studio)

The model needs a context length of 16k (Jarvis's instructions and tools alone are about 4,500 tokens) and
must support tool calling.

| | Minimum | Recommended |
|---|---|---|
| **Graphics card memory** | 8 GB (RTX 3060 / 4060 class). Runs a 4B–8B model at Q4 with 16k context: the default `gemma-4-e4b-it`, or `qwen3:8b` | 12–16 GB (RTX 4070 Ti Super / 4080), or 24 GB (3090 / 4090) for 12–14B models with plenty of headroom |
| **CPU** | Modern 6-core | 8 or more cores (Whisper and the voice run here, so a faster CPU answers sooner) |
| **RAM** | 16 GB | 32 GB |
| **Mac** | Apple Silicon, 16 GB, macOS 14 or later | M-series Pro/Max with 32 GB or more (the model shares the Mac's memory) |
| **Disk** | SSD, about 15 GB free | SSD, 30 GB or more (to try several models) |

Without a graphics card the model runs on the CPU and replies take many seconds, which is too slow for
voice.

### Subscription AI (Claude or ChatGPT)

| | Minimum | Recommended |
|---|---|---|
| **Graphics card** | None | None |
| **CPU** | Modern 4-core | 6–8 cores. Whisper `base.en` takes about 0.5 s per sentence on a fast desktop CPU and noticeably longer on a slow laptop CPU |
| **RAM** | 8 GB | 16 GB |
| **Mac** | Any Apple Silicon Mac, macOS 14 or later | |
| **Disk** | SSD, about 5 GB free | |
| **Internet** | A steady connection | |
| **Account** | Claude Pro or Max (signed in to the Claude Code CLI), or ChatGPT Plus, Pro or Business (signed in to the Codex CLI) | |

Memory search still uses a small embedding model on a local server (e.g. `nomic-embed-text` in Ollama,
about 300 MB), which runs fine on the CPU. Each question counts against your plan's usage limits (see
**Optional Claude tier** and **Optional ChatGPT tier** below).

In both cases a decent microphone matters more than any spec above for how well Jarvis hears you.

## Install

1. Install [uv](https://docs.astral.sh/uv/) and a local model server: [LM Studio](https://lmstudio.ai) (start
   its server: `lms server start`) or [Ollama](https://ollama.com). Load a model that supports tool calling,
   and an embedding model for memory search (e.g. `nomic-embed-text`). Give the model a **context length of
   16k** (Jarvis's instructions and tools alone are ~4,500 tokens): in Ollama, tray icon > Settings > Context
   length (or `OLLAMA_CONTEXT_LENGTH=16384`), then restart it; in LM Studio, set it when loading the model.
   SETUP's TEST checks this.
2. Run `Start-Jarvis.cmd` (on a Mac, `Start-Jarvis.command`). The first time, it installs the Python packages (`uv sync`) and downloads the
   voice models into `models/` (speech recognition, the voice and the wake word, a few hundred MB), which
   takes a few minutes; after that Jarvis starts offline. The HUD opens in its own window and, the first
   time, asks a few questions
   (**SETUP**): your name, which AI to use (it finds and tests the server), microphone and speaker, and
   whether to show your text messages. The answers go into `config.toml`; everything else is in the
   **SETTINGS** tab, each setting with a note on what it does.

Every integration (calendar, email, home devices, media servers) stays off until its section is filled in.

### On a Mac

Jarvis runs on a Mac with Apple Silicon (M1 or later) and macOS 14 or later. Install uv (`brew install uv`)
and Ollama or LM Studio as above, then double-click **`Start-Jarvis.command`** in Finder (or run
`./Start-Jarvis.command` in Terminal). The first run installs everything, as on Windows. Where this README
says `.\.venv\Scripts\jarvis.exe`, a Mac uses `.venv/bin/jarvis` (for example
`.venv/bin/jarvis --calendar-login`).

macOS asks for permission the first time Jarvis needs it (System Settings > Privacy & Security):
- **Microphone**, for the app Jarvis runs in (Terminal, if you started it there): listening.
- **Files and Folders**: the FILESYSTEM map and file search in Documents, Desktop and Downloads.
- **Accessibility**: the play/pause and track keys ("pause the music", "next song").
- **Automation**: "what's playing?" and pausing in Music and Spotify.

What's different from Windows:

| | On a Mac |
|---|---|
| Saved passwords and sign-ins | In the macOS **Keychain** (Windows keeps them encrypted in `data/`). Sign in again on the Mac; Windows copies can't be read there. |
| File search | Jarvis's own index, plus **Spotlight** for words inside documents. `~/Library` is left out of the index and the map. |
| FILESYSTEM map | Starts at **This Mac** > Macintosh HD and any disks under `/Volumes`. |
| HUD window | Edge's app window, or Chrome's when Edge isn't installed. Keep it in the Dock. |
| Apps (`[apps]`) | The Windows programs in the example settings are matched to Mac apps (Notepad → TextEdit, File Explorer → Finder…). Add Mac apps by name, e.g. `safari = "Safari"`. |
| "What's playing?" | Music and Spotify. Music in a browser isn't seen (macOS doesn't share it). |
| Volume | Up, down and mute change the Mac's volume. Lowering other apps while Jarvis talks is Windows only for now. |
| Zoom and Teams calls | Muted as on Windows (needs macOS 14.2 or later). |
| Meeting notes | Your microphone is recorded; the other side of a call needs a loopback audio device on a Mac. |
| Switching AI | "switch to this Mac" (or "this laptop") picks this computer's own models. |
| Linking | A Mac can link to a Jarvis on a Windows PC (or the other way round) with LINK TO …, exactly as below. |
| Not on a Mac (yet) | The mini HUD window, Phone Link texts and SyncBack. |

What differs between the two lives in `src/jarvis/platforms/` (`windows.py`, `mac.py`); everything else is
shared. The tests run on both (`.github/workflows/tests.yml`).

### On Linux

Jarvis runs on Linux, Wayland or X11; the platform layer is `src/jarvis/platforms/linux.py`.

```sh
uv sync                      # add --extra wake for the wake word (openwakeword, ONNX)
cp config.example.toml config.toml    # then point [llm] at your model server
uv run jarvis                # or: uv run jarvis --wake --web
```

Packages it uses when present: `wl-clipboard` (or `xclip`) for the clipboard, `playerctl` for media,
`grim` + `slurp` for Wayland screenshots, `pactl` for volume, and a Secret Service (`gnome-keyring`,
KDE Wallet) for saved sign-ins. Session environment (`WAYLAND_DISPLAY`, `XDG_*`) is read from the
systemd user environment, so a Jarvis started from your desktop session reaches the display and clipboard.

| | On Linux |
|---|---|
| Apps (`[apps]`) | The Windows names in the example settings map to the usual equivalents (Notepad → Gnome Text Editor, Task Manager → System Monitor…); add your own by name. |
| Clipboard | `wl-clipboard` on Wayland, `xclip`/`xsel` on X11. |
| Volume | Up, down, mute through `pactl`. Lowering other apps while Jarvis talks (ducking) is not implemented. |
| Screenshots | `grim` + `slurp` on Wayland. |
| Window focus | Wayland does not allow it; focus requests answer false by design. |
| Texts | Phone Link is Windows-only. The phone app's push path (`POST /v1/texts`) works everywhere. |
| Meeting notes | Your microphone is recorded; loopback of the call needs a virtual source device. |

### Ollama or LM Studio

Either works; SETUP fills these in for you. For reference (SETTINGS > llm):

| | Ollama | LM Studio |
|---|---|---|
| `base_url` on this computer | `http://localhost:11434/v1` | `http://localhost:1234/v1` |
| `base_url` on another computer | `http://<its address>:11434/v1` | `http://<its address>:1234/v1` (turn on "Serve on Local Network") |
| `model` | as `ollama list` shows it, e.g. `qwen3:8b` | the model's identifier, e.g. `qwen/qwen3-8b` |
| Context length (16k) | tray icon > Settings > Context length, or `OLLAMA_CONTEXT_LENGTH=16384`; SETUP's TEST can make a 16k copy of the model | set Context Length when loading the model |
| `[llm.tunnel]` `remote_port` (SSH) | `11434` | `1234` |
| `ollama_context` | the server's context length (only used with a fallback) | `0` |

Over SSH, `base_url` is `http://127.0.0.1:<local_port>/v1` (e.g. `11435`), and `ssh <ssh_host>` must work from
this computer without a password: create a key with `ssh-keygen -t ed25519`, add the host to
`~/.ssh/config` (`C:\Users\<you>\.ssh\config` on Windows), and put the key's `.pub` line in the server's
`~/.ssh/authorized_keys`.

## Run

`Start-Jarvis.cmd` (Mac: `Start-Jarvis.command`) starts voice, the "hey jarvis" wake word and the HUD. With
`[llm.tunnel]`, Jarvis opens
an SSH port-forward to a model server that only listens on its own localhost
(`ssh -N -L 127.0.0.1:<local_port>:127.0.0.1:<remote_port> <ssh_host>`) and restarts it if it drops. With
`[llm.fallback]`, a second server (for example LM Studio on this computer) answers when the main one is unreachable
or busy, and the main one is retried after a while.

**When the VPN drops.** If the model server is reached over a VPN, `[llm.vpn]` lets Jarvis restart it.
Jarvis checks the way to the server every 30 s and mends only the link that broke: a closed SSH tunnel is
reopened, a stuck one reconnected; when `check_host` (only reachable over the VPN) stops answering while the
internet still works, 3 checks running, it runs `restart_command` (at most 3 times an hour). No internet: it
waits. The VPN fine but the server not answering: it says so. What's wrong shows on the AI server's entry in
the HUD's backend list (hover it) and in `jarvis.log`.

On a laptop, a WireGuard tunnel whose endpoint is a host name breaks when the laptop changes networks: the
name was looked up once, so at home it holds the inside (RFC 1918) address and elsewhere the public one, and
on the other network it just goes quiet (WireGuard only shows that the last handshake was long ago).
Restarting the tunnel looks the name up again. So Jarvis watches the computer's own network addresses: when
they change, or it wakes from sleep, it checks every 10 s for 5 minutes and restarts the VPN on the first
failed check instead of after 3 (that one restart doesn't count against the hourly limit).
`watch_network = false` turns this off; VPN adapters (WireGuard, Tailscale, names with "vpn"...) are left
out of the comparison, and `adapter = "<name>"` adds one whose name doesn't show it.

Restarting a VPN needs admin rights, which Jarvis doesn't have. On Windows, once, in an **admin** PowerShell,
make a scheduled task that restarts the VPN's service, and let your account start it (for WireGuard the
service is `WireGuardTunnel$<tunnel name>`; `Get-Service WireGuardTunnel*` lists them):

```powershell
$svc = 'WireGuardTunnel$MyTunnel'
$a = New-ScheduledTaskAction -Execute "$env:windir\System32\cmd.exe" -Argument "/c net stop `"$svc`" & net start `"$svc`""
$p = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskPath '\' -TaskName 'Jarvis Restart VPN' -Action $a -Principal $p -Force
# let your own account (not an admin) run it; Task Scheduler keeps its own permissions for each task
$sid = ([Security.Principal.NTAccount]'YourAccount').Translate([Security.Principal.SecurityIdentifier]).Value
$ts = New-Object -ComObject Schedule.Service; $ts.Connect()
$t = $ts.GetFolder('\').GetTask('Jarvis Restart VPN')
$t.SetSecurityDescriptor($t.GetSecurityDescriptor(4) + "(A;;GRGX;;;$sid)", 0)
```

`YourAccount` is the Windows account Jarvis runs under (`whoami`). Keep the task at the top level of Task
Scheduler: a task folder stays admins-only. Check it from your normal PowerShell, without running it:
`schtasks /query /tn "\Jarvis Restart VPN"` (Ready = good, "Access is denied" = the last line didn't run).

then in `config.toml`:

```toml
[llm.vpn]
check_host = "jump.vpn.example"            # e.g. the SSH jump host's VPN name
restart_command = 'schtasks /run /tn "\Jarvis Restart VPN"'
```

Mac/Linux: `restart_command = "sudo -n wg-quick down wg0; sudo -n wg-quick up wg0"`, with a sudoers rule
allowing `wg-quick` without a password.

**Optional Claude tier (your subscription).** `[llm.claude]` adds Claude as an
opt-in cloud tier: pick **CLAUDE** in the HUD, or let **AUTO** use it only when
the local models fail. Jarvis runs the official Claude Code CLI
(`claude -p`) signed in with your claude.ai account. That counts against your
plan's usage limits; there is no API key and no per-token billing, and Jarvis
strips `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN` from Claude Code's environment so it
can't fall back to API billing. Claude Code runs with all its built-in tools
off (`--tools ""`) and only Jarvis's tools, which reach it through an MCP
server inside Jarvis (127.0.0.1, random port, bearer token), so they run here with the
usual confirmations.

Speed: with `persistent = true` (default) Jarvis keeps **one warm Claude Code
process** for the whole session instead of starting the CLI per question
(~2 s each). Measured: plain questions start answering in ~0.4-0.5 s, tool
questions say a short "Let me check" within ~0.4-1.7 s and finish in ~3.5 s.
Turns answered by local models are recapped to Claude on its next turn, and the
session restarts on crash, date change, `/reset`, or after `max_session_turns`.

**AUTO's order.** `[llm] order` lists which AI AUTO asks first and which next when
one fails or isn't available: `"local"` (your model server and its fallback),
`"claude"` and `"chatgpt"`. The default `["local", "claude", "chatgpt"]` uses the
cloud only when your own models are unavailable; `["claude", "local"]` asks
Claude first for speed, with your models as backup (cloud-first uses your plan's
usage on every question). Tiers that aren't enabled are skipped; one left out is
never used by AUTO, though you can still pick it in the HUD. The HUD's
**Claude first (speed)** switch moves Claude to the front of the order (or back
after your models), and the Intelligence panel shows the current order. Configs
from before `order` existed still work: each tier's old `prefer` /
`auto_fallback` are turned into the same order.

**Claude model and fast mode.** The HUD's CLAUDE MODEL picker switches between
Haiku, Sonnet (default) and Opus (Opus 5.5); the warm session restarts with the
new model and catches up on the conversation. **Fast mode** (Opus only,
`fast = true` or the HUD switch, which asks for confirmation) passes
`--settings '{"fastMode": true}'` to Claude Code: same model, up to 2.5x faster
output. On a subscription, fast mode is **paid from usage credits, not your
plan's limits** ($8 / $40 per million input/output tokens for Opus 5.5) and
needs usage credits turned on at claude.ai > Settings > Usage; without credits
Claude Code refuses it or drops back to standard speed. The HUD shows an
estimate of credits spent. Fast mode speeds up *output*, so it helps most on
longer answers; short voice replies gain little. Try it with
`scripts\claude_fast_test.py --fast` (spends a cent or so of credits).
Note: Anthropic doesn't allow third-party *products* to offer claude.ai login;
this is your own script running your own signed-in CLI.

**Optional ChatGPT tier (your ChatGPT plan).** `[llm.chatgpt]` adds ChatGPT the
same way, through OpenAI's official Codex CLI signed in with your ChatGPT
account: install it (`npm install -g @openai/codex`) and sign in once with
`codex login` ("Sign in with ChatGPT"). Questions count against your plan's
usage limits (Plus, Pro or Business); there is no API key and no per-token bill.
Jarvis runs `codex exec` for each question with **only a ChatGPT sign-in allowed**
(`forced_login_method = "chatgpt"`; `OPENAI_API_KEY` is removed from its
environment), Codex's own tools (shell, browser, computer use, image generation,
web search) switched off, a read-only sandbox, your own `~/.codex/config.toml`
ignored, and Jarvis's tools offered through the same local tool bridge Claude
uses. Pick **CHATGPT** in the HUD (the button appears once it's enabled), or
let AUTO use it where it sits in `[llm] order` (by default after your models and
Claude). `reasoning_effort = "low"`
keeps spoken answers quick. Each question starts Codex afresh, so expect a few
seconds more than Claude's warm session. SETUP offers it as an AI choice.

**Remote Jarvis (another Jarvis answers).** `[llm.remote_jarvis]` passes questions to another Jarvis on
your network, e.g. from a laptop to the desktop at home. That Jarvis answers with everything it has (its
AI, home devices, email, calendar, memory, routes), and the reply is shown and spoken here. On the other
Jarvis turn on `[remote]` with this computer's network in its `allow` list; here set `url` (its `host` and
`port`, e.g. `http://192.168.1.20:8765`) and its `key`. Check the connection first with
`python scripts/remote_check.py --url <url> --key <key>`. Then pick **REMOTE JARVIS** in the HUD (the
Intelligence panel shows whether it's reachable), or put it in the AUTO order: `order = ["remote_jarvis",
"local"]` asks the Jarvis at home first and falls back to this computer's own setup when it can't be reached
(away from home without the VPN). Questions go to the other Jarvis's remote conversation, so it keeps the
thread and a read-back ("send this email?") is confirmed by saying "yes" here; actions on that computer itself
(opening an app, music) happen there, except web pages (searches, news stories, music, Gmail and Google
Calendar pages), which open in this computer's browser. What you said is sent as is; only addresses on your network or a VPN
are used, never the public internet.

**Sharing the server GPU.** Ollama there keeps one model loaded and runs one
request at a time, and other jobs use it too. Jarvis therefore:

- checks Ollama's `/api/ps` before each request; if another model is loaded,
  or Jarvis's model is loaded with a different context than
  `llm.ollama_context` (someone else's job), it answers with the fallback and
  sends nothing to the server, so it never forces a reload that would disrupt
  that job;
- gives the server `llm.first_token_timeout` (6 s) to start answering; if it's
  busy, Jarvis cancels and uses the fallback, then skips the server for
  `llm.slow_backoff_seconds` (30 s);
- keeps the server's prompt cache warm. The instructions and tool list
  (~5,700 tokens from the car, ~6,500 at the desk) take ~0.4 s when cached and
  ~4.3 s to re-read cold. Nothing in them changes from day to day (the date and
  time go in each question), and every 2 minutes Jarvis looks at `/api/ps`: when
  our model was just (re)loaded it sends the desk and car prompts once in the
  background. It never loads the model itself, never touches another job's model,
  and waits while a question is being answered.

Server-side Ollama settings that matter for speed (in the server's environment, e.g. its
`docker-compose.yaml`):
`OLLAMA_CONTEXT_LENGTH=131072` (match `llm.ollama_context`; all layers fit in
VRAM with `OLLAMA_FLASH_ATTENTION=1` and `OLLAMA_KV_CACHE_TYPE=q8_0`) and
`OLLAMA_KEEP_ALIVE=24h` (avoid 10–40 s cold loads).

```powershell
cd C:\path\to\jarvis-assistant
.\.venv\Scripts\jarvis.exe                    # typed chat
.\.venv\Scripts\jarvis.exe --voice            # press Enter, then speak
.\.venv\Scripts\jarvis.exe --wake --overlay   # hands-free: "Hey Jarvis..."
```

On a Mac:

```bash
cd ~/jarvis-assistant
.venv/bin/jarvis                              # typed chat
.venv/bin/jarvis --wake --overlay             # hands-free: "Hey Jarvis..."
```

Or double-click **Start-Jarvis.cmd** / **Start-Jarvis.command** (hands-free + status orb). Right-click the
orb to quit; drag it to move it. Say "goodbye" to end a voice session.

**Its name and wake word.** `[assistant] name` (or SETUP) renames the assistant: it introduces
itself by that name, and the HUD (title, buttons, hints) and its own messages use it. Internal names
stay "Jarvis" (the project, files, settings keys, `Start-Jarvis.cmd` / `.command`). The **wake word doesn't change
with the name**: the wake-word engine has three built-in phrases ("Hey Jarvis", "Alexa", "Hey
Mycroft"), so a renamed assistant still answers to "Hey Jarvis" until you train a model for its new
name. [docs/wake-word.md](docs/wake-word.md) explains how (a browser notebook, about an hour, mostly
waiting) and how to use it (`[voice] wake_word = "models/wakeword/hey_friday.onnx"`); the HUD always
shows the phrase that actually works.

**Personality and self-settings.** Jarvis has a dry, sarcastic wit scaled by
`assistant.humor` (0 = strictly professional, 6 = default, 10 = maximum sass);
the answer always comes first, and jokes are dropped for serious or sensitive
topics. You can change its settings by asking: "change your greeting to Welcome
back, Sam", "talk a little faster", "tone down the sarcasm", "use George's
voice", "call me boss", "wait longer before answering". Changeable: greeting,
user_name, humor, personality (free-form style requests), speech_speed, voice
(Kokoro English voices by first name), follow_up_seconds, end_of_speech_pause.
They're saved in `data/user_settings.json` (applied over config.toml at start)
and speech changes apply immediately. Safety net: per request, each action tool
(music, media keys, opening things, settings, memory, reminders) runs at most
once and at most three in total.

**Speech latency.** Kokoro synthesizes ~3x faster than real time on the CPU, so
the wait is for the *first* piece: Jarvis now speaks the opening few words
(up to ~42 characters, at a comma or word break) on their own while the rest of
the sentence is synthesized, cutting time-to-first-sound from up to ~2 s to
~0.5-0.8 s. (Kokoro on the GPU via DirectML was tested and fails on this model.)
Phone numbers are read digit by digit ("four zero two, five five five, one two three four", not "four
hundred two"), at the desk, in announcements and in the phone app's audio; times, prices and other numbers
are read as usual.

**Interrupting.** Say **"Hey Jarvis"** while Jarvis is talking: it stops
mid-sentence, chimes and listens for your next request ("stop" / "never mind" /
"that's enough" then just leaves it quiet). In the HUD, the red **■ stop** button
(shown while Jarvis is thinking or speaking) or **Esc** does the same. The mic
stays live during replies only to hear the wake word, at a slightly stricter
threshold (`voice.barge_threshold`, 0.6) because Jarvis's own voice reaches the
mic; tested on its own speech, ordinary sentences score 0.0 and even "Jarvis"
alone ~0.3. Turn it off with `voice.barge_in = false`.

**Meetings.** While a Zoom or Teams call is using the microphone, Jarvis switches its
own microphone and voice off (the HUD says so), so it doesn't hear the call or talk over
it; announcements show in the HUD instead of being spoken. When the call ends, whatever was on comes back on; anything
you switch back on yourself during the call is left alone. Detection uses the system's own
"microphone in use" list (Windows', or CoreAudio's on macOS 14.2 and later), so it works with the Zoom and Teams desktop apps (not calls in a
browser tab). Teams can keep the microphone for up to a minute after you hang up.
`[meetings]` sets the apps; `enabled = false` turns it off.

**Mini window and STOP.** (The mini window is Windows only for now; STOP works everywhere.) Whenever the
HUD page isn't the window in front (another
app is, the browser is minimized, or no HUD page is open), a small always-on-top
window shows Jarvis's state (standing by / listening / thinking / speaking, with what
was heard or said) and has MIC, SPEAK and STOP buttons. Drag it anywhere (remembered
in `data/minihud.json`); ⤢ or a double-click brings the HUD to the front; × hides it
until you next leave the HUD. `[hud] mini_window = false` turns it off. **STOP** (also
in the HUD header, or Esc) stops what Jarvis is doing right now: speech (a reply or an
announcement), the answer being written, listening, or a yes/no question waiting (as a
no). Nothing is muted: the next request works as usual.

**Music gets quieter while Jarvis talks** (Windows only for now). Whenever Jarvis speaks (replies,
new-email and reminder announcements), every other app playing sound (YouTube
Music, Spotify, Plex, videos) fades to 20% of its volume in the Windows Volume
Mixer, then fades back 1.5 s after Jarvis stops. Apps that are silent or muted
are left alone, and if you change an app's volume while it's lowered, Jarvis
leaves your setting. If Jarvis stops mid-sentence, the next start restores the
levels (`data/ducked.json`). Change the level with `voice.duck_percent` or by
voice ("keep the music at 30 percent while you talk", 100 = don't lower it);
`voice.duck_music = false` turns it off. Uses the `pycaw` package.

**Switching AI by voice (or typing).** Say "switch to Claude", "use Claude
Opus" / "Sonnet" / "Haiku", "switch to this PC" (or "this Mac"), "use the AI server", or "back
to auto"; "which AI are you using?" tells you. These are handled in code
(`switching.py`) before any model sees them, so they're instant and work even
when a backend is down, and the HUD selector follows. A switch can carry a
request: "switch to Claude and tell me the weather". Requests that only mention
a backend ("use this PC to open Spotify") aren't treated as switches.

In wake mode, after Jarvis answers it keeps listening ~5 s for a follow-up, so
you can continue the conversation without repeating the wake word.

## Web HUD

| | |
|---|---|
| ![CORE: the orb, agenda, focus and VIPs, text messages and the comms log](docs/images/hud-core.webp) | ![FILESYSTEM: every drive as a map of orbs, with the inspector and find by name](docs/images/hud-filesystem.webp) |
| **CORE** | **FILESYSTEM** |
| ![HOME: every device, grouped, with one-touch controls](docs/images/hud-home.png) | ![SETTINGS: every setting with its note](docs/images/hud-settings.png) |
| **HOME** | **SETTINGS** |

![COMMANDS: what you can say, grouped](docs/images/hud-commands.webp)
**COMMANDS**

`Start-Jarvis.cmd` / `Start-Jarvis.command` (or `jarvis --web`) runs voice + wake word **and** serves
a HUD at <http://127.0.0.1:8765> (this computer only). The HUD opens in its own Edge app window
with no tabs or address bar and its own taskbar button, which you can pin
(right-click > Pin to taskbar; on a Mac, Edge's or Chrome's window, kept in the Dock).
`[hud] app_window = false` opens it as an ordinary browser tab instead.
`--no-voice` gives a typing-only HUD; `--port` changes the port.

- **Look** — a start screen ("[ CLICK TO INITIALIZE ]", or ENTER SILENT to start
  with spoken replies off; shown once per browser session, skip with `?nosplash`),
  monospace HUD type on a deep-navy gradient, and an **energy orb** core: ~44
  luminous ribbons orbiting in 3D around a white-hot center inside a tick-mark
  bezel (`orb.js`). Its colours, speed and pulse follow Jarvis's state (blue idle,
  bright cyan listening, gold thinking, green speaking, red fault) and your mic /
  Jarvis's voice level. **FOCUS** (or `F`) hides the side panels. The previous
  ring-style core is still available at `?core=rings`; `?demo=thinking` etc.
  previews a state.
- **CORE** — animated core that reacts to state (idle / listening / thinking /
  speaking) and to your mic and Jarvis's voice levels; live transcript and
  streamed replies; comms log with tool calls (click to see results) and a
  SERVER/LOCAL tag + timing on each answer; typed commands (press `/` to focus);
  a **Talk** button (no wake word needed); in-browser approve/decline for
  confirmations.
- **Intelligence routing** — AUTO (your `[llm] order`, falling back down the list when one is busy,
  slow or unreachable), SERVER, LOCAL, and CLAUDE / CHATGPT / REMOTE JARVIS when those are set up, with the
  live status of each (more than four choices split over two rows). **LINK TO <NAME>** sits above them
  when `[link]` is set (see below).
- **Header** — the tabs, STOP, COMMANDS, FOCUS, weather, link status and clock stay on one line: on a narrow
  window the tabs move left, then the header tightens a step at a time (smaller gaps, marks instead of
  words, less weather) rather than wrapping.
- **COMMANDS** — a list of things to say, grouped (calendar, mail, memory, reminders, home, driving &
  places, movies & TV, news, files, music, this PC...), so you can find what Jarvis can do without reading
  this file.
- **Audio** — microphone on/off (off = Jarvis isn't listening at all) with a level
  meter, and speak-replies on/off.
- **Telemetry / agenda / weather** — CPU, RAM, GPU, VRAM, disks; today's and
  tomorrow's events from all calendars; current weather.
- **FILESYSTEM** — read-only map of any drive or folder. Click a file to preview
  it: images (TIFF/HEIC via ffmpeg), the first 100,000 characters of text files,
  and a 5-second clip of videos (cut by ffmpeg from ~10% in, any format, cached
  in `data/preview_cache`). Previews only read files inside `[filesystem]
  allowed`, only on the local HUD (never the remote API). Zoomable sunburst (Filelight/DaisyDisk style) or
  squarified treemap (WinDirStat style), inspector, largest-items list,
  breadcrumbs; clicking a folder past the mapped depth maps it in turn. It opens
  on **THIS PC** (every drive, then folders; **THIS MAC** with its disks on a Mac) and is instant: sizes come from
  Jarvis's file index (summed in memory at start and after each re-index), not
  a fresh walk of the disk. Space the index skips (system files, AppData or ~/Library,
  FileHistory…) shows as "system & unindexed". RESCAN does a live disk walk of
  the current folder instead (deep scan allows up to 5 minutes for whole
  drives). Deep link: `#fs=G:\Git|treemap`.
  **Find by name:** the search box (press `/`) looks names up in the whole file index, not just the mapped
  folder: names holding every word first (exact, then starting with it, then containing it, newest first),
  then close spellings ("invocie" finds invoice.pdf). Click a file to preview it, a folder to map it, or
  **MAP FOLDER** to map the folder a file is in: that file is then drawn in magenta (its orb, wedge or tile,
  and the way to it from the mapped folder), and a chip above the map previews it or stops highlighting.

### Linking to another Jarvis (LINK TO ...)

A Jarvis on another device, say a laptop, can **link** to the Jarvis on your main computer and work as if
you were sitting there. Either side can be Windows or a Mac (a MacBook linked to the Jarvis on a home PC, for
example):

- **Views:** its calendar, weather, HOME (status, controls, cameras, history), focus mode and VIPs show here.
  So do views this HUD doesn't have, such as a FrameworkMapper screen, as extra tabs. FILESYSTEM switches
  between this computer and the linked one, and **OPEN HERE** copies one of its files over and opens it here
  (a program or script is only shown in File Explorer or Finder, never run).
- **Announcements:** its announcements, reminders and new-mail notices are spoken here, and its yes/no
  questions ("water the patio?") are asked here.
- **Who answers:** in the INTELLIGENCE panel, **AUTO** lets the linked Jarvis answer, with its AI and
  everything it has; if it can't be reached, this device's own AUTO order answers. **LOCAL**, **SERVER**,
  **CLAUDE**, **CHATGPT** or **REMOTE JARVIS** answer with their own AI but use the linked Jarvis's tools
  (calendar, email, home, to-do, memory, reminders) next to this device's own. Apps, files, clipboard and music
  stay this device's; the linked computer's file search is offered as `linked_search_files`.
- **SETTINGS:** **READ-ONLY <NAME> SETTINGS** shows the linked Jarvis's settings (secrets only as set / not
  set); nothing can be changed there from here.
- **Texts:** with `link_texts = true` in the main Jarvis's `[remote]` (off by default: they're private), its
  TEXT MESSAGES panel shows here (tagged with its name), "any new texts?" asks it, and the panel reloads when
  new ones arrive. Its new-text announcements are spoken here either way, like its other announcements.
- **What stays here:** the microphone, speaker and this device's own sensors.

How to set it up:

1. **On the main Jarvis:** `[remote]` enabled, with this device's network in `allow`, and `link = true`
   (and `link_texts = true` to share its texts).
   Optionally give the device its own key in `[[remote.devices]]` (`name`, `key`), so it can be turned away
   without changing the others; its name shows on that HUD as **LINKED: <name>** while it's linked.
2. **On this device:** `[link]` with a `name` you choose (e.g. "Home Jarvis"; the button and messages use
   it), `url` (the main Jarvis's `[remote]` address and port; a list is tried in order, e.g. the VPN address
   and the home address), and `key`.
3. **Turn it on:** **LINK TO <NAME>** at the top of the INTELLIGENCE panel. It shows once `[link]` is set.
   Every start begins unlinked: turn it on again when you want it. It reads **<NAME> OFFLINE** while the main Jarvis can't be reached;
   once linked, the link reconnects by itself.

Remote Jarvis (`[llm.remote_jarvis]`) is a different thing: it only borrows another Jarvis's AI and keeps
this device's own setup and views.

### Remote access (other devices: a phone or car app, another computer, scripts)

`[remote]` lets other devices use this assistant: they send a question or command over your network and
get the answer back (the text, and the spoken reply as audio on request). It's a small separate API, not
the HUD, listening on one address of this computer only (`host`, `port`). Every request must come from a network
in `allow` **and** carry `Authorization: Bearer <key>` (the 32+ character key in `config.toml`).

- **At home:** `host` = this computer's address on your network (e.g. `192.168.1.20`), `allow` = your network
  (e.g. `["192.168.1.0/24"]`).
- **Away from home:** over a VPN such as WireGuard (never open it to the internet): `host` = this computer's VPN
  address, `allow` = the VPN's network. If the tunnel is down at start, Jarvis retries every 30 s.
- **Both:** `host` can be a list, e.g. `["10.0.0.2", "192.168.1.20"]` with `allow = ["10.0.0.0/24",
  "192.168.1.0/24"]`. Each address starts on its own, so a VPN that isn't up yet doesn't hold up the home
  network; every request still needs an allowed network and the key, whichever address it arrives on.
- **Windows Firewall:** the first time, Windows asks whether Python may accept connections; allow it on
  private networks (the network must be set to Private). A firewall rule for just that port and network is
  tighter still. **macOS:** if the firewall is on (System Settings > Network > Firewall), allow incoming
  connections for Python when asked.
- **Testing from the other device:** `python scripts/remote_check.py --url http://<this computer>:8765 --key <key>`
  checks the connection, the address and key, a real question (`--ask "..."`) and the spoken reply
  (`--speak`), and says what to fix when a step fails. It needs only Python, no packages.

`[remote.route]` (driving times, traffic, maps) and `[remote.places]` (saved places) sit under `[remote]`
because their best parts use the phone's position. Configs from before keep working with `[route]` and
`[places]`.

Remote turns can do everything the desk can, since the phone app is used away from the car
too: news, weather, calendar, notes, reminders, Wikipedia, file search and file details
(`file_info`: dates, sizes, what's in a folder), home devices ("turn off the front lights",
"is the laundry done?"), and the computer's own actions (opening apps, files and web pages, music,
media keys), which happen on the computer at home. Actions that need a yes/no use the confirm
read-back: Jarvis reads it back and the next request confirms or cancels it. Only while
`in_car` is the model told to keep answers short. Home alerts ("the dryer has finished", motion, a leak)
reach the phone through `/v1/heartbeat` as `kind: "home"` with a `category`, and
"show me the backyard camera" adds a `picture` (`{"name", "url", "caption"}`) to the
`/v1/ask` reply.
The car has its own conversation (separate from the desk), follows the HUD's AI
selection, and shows in the HUD log as YOU · CAR. Trips the car app starts itself (`/v1/trip`) show there
too, with their result.

| Endpoint | Body | Returns |
|---|---|---|
| `GET /v1/ping` | | `{"ok": true, "name": "Jarvis"}` |
| `POST /v1/ask` | `{"text": "...", "voice": false}` | `{"reply", "backend", "seconds"}` (+ `audio_wav_base64` if `voice`; `map`, `places`, `navigate` when a tool made them; `confirm` when the reply waits for a yes/no) |
| `GET /v1/map/<id>.png` | `?w=640&h=400&theme=dark\|light` | `image/png`: map + live traffic + markers |
| `POST /v1/speak` | `{"text": "..."}` | `audio/wav`, Jarvis's voice (24 kHz mono) |
| `POST /v1/reset` | | clears the car conversation (also automatic after 15 idle minutes) |
| `POST /v1/heartbeat` | `{"in_car": true, "location": {...}}` | `{"alerts": [{"id", "text", "kind", "sentences"}], "trip": {"destination", "arrive", "minutes_left"} or null}` |
| `POST /v1/trip` | `{"destination", "lat"?, "lon"?, "location"?}` | start (or replace) the watched trip to a place the driver picked in the car app: the same as the `watch_trip` tool, without a model call or spoken reply. With `lat`/`lon` it goes exactly there (no geocoding). `{"trip": {"destination", "arrive", "minutes_left"}}` (the heartbeat's shape); 400 no destination or GPS fix, 422 place not found, 501 no TomTom key, 502 TomTom failed, 503 Jarvis still starting (retry). Each failure has a `reason` (`not_found`, `no_destination`, `no_position`, `no_tomtom`, `routing`, `starting`), so the app can pass a `not_found` request to `/v1/ask` instead. The place isn't logged |
| `POST /v1/route` | `{"location": {...}}` | turn-by-turn for the watched trip (TomTom): `{"destination", "arrive", "duration_s", "distance_m", "traffic_delay_s", "points": [[lat, lon]...], "steps": [{"offset_m", "lat", "lon", "maneuver", "text", "street", "exit"?, "signpost"?, "roundabout_exit"?}]}`; `{"trip": null}` when nothing is watched; 400 no GPS, 501 no TomTom key, 502 TomTom failed, 503 Jarvis still starting (retry) |
| `GET /v1/radar/<id>.png` | `?w=&h=&theme=dark&lat=&lon=&heading=` | the latest weather radar for a `show_radar` map, re-centred on the car (see *Out and about*) |
| `GET /v1/tile/<kind>/<z>/<x>/<y>.png` | `kind` = `base` or `traffic` | TomTom map tiles for the app's own route map, drawn through the PC so the key stays there (cached a day, traffic a minute); 400 bad tile, 501 no TomTom key, 502 TomTom failed |
| `POST /v1/texts` | `{"messages": [...]}` (up to 1,000) | texts sent by the phone (Jarvis Helper), kept 30 days; `{"ok", "stored", "skipped"}`. Needs `[texts] enabled = true` |
| `GET /v1/texts/state` | | `{"enabled", "keep_days", "source", ...}`: where to resume sending |
| `DELETE /v1/texts` | | forgets every text the phone sent (text sync turned off) |
| `GET /v1/home` | `?fresh=1` re-reads every device | every home device, grouped, with a state each (the HUD's HOME snapshot; cached 20 s) |
| `POST /v1/home/control` | `{"name", "action", "value"}` | `{"text", "item"}`: one button press (the siren and pairing stay voice-only) |
| `GET /v1/home/camera` | `?name=Backyard camera` | `image/jpeg`: the camera's latest picture (`X-Snapshot-Note`: its age) |
| `GET /v1/home/history` | `?name=Living Room TV&range=24h` (`7d`, `30d`, `1y`; `@network` for internet / Wi-Fi / who's home) | the card's history: line charts, on/off timeline, time on per day, sessions, events |
| `POST /v1/transcribe` | the recording as the body: WAV, Ogg/Opus (recommended), M4A, WebM, 3GP, MP3, FLAC… | `{"text": "..."}` (`""` if nothing intelligible), via the desk's Whisper model |

Reply audio starts with 600 ms of silence (`[remote] lead_in_ms`, or `lead_in_ms` in
the request) so the phone's audio path is open before the first word.
`/v1/speak` returns Ogg/Opus (~10x smaller) when `Accept` prefers `audio/ogg` or the
body has `"format": "opus"`; WAV otherwise.

`/v1/ask` also takes the phone's GPS fix: `"in_car": true` and
`"location": {"lat", "lon", "accuracy_m", "speed_mps", "heading_deg", "age_s", ...}`
(left out when there's no fix). The model is told where the user is and how fast
they're driving, and `get_eta` ("how long until I'm home?") routes from there; a
follow-up without a fix reuses the last one for 15 minutes. Routing uses TomTom with
live traffic when `[remote.route] tomtom_key` is set, otherwise OSRM/OpenStreetMap (no
traffic). Saved places (`home`, `work`, ...) go in `[remote.places]`. At the desk, trips
start from home. A place is only used when its name matches what was asked (otherwise Jarvis says it
couldn't find it, rather than picking something else); one asked for without a town or state is looked for
in `[remote.route] default_city` and `default_state` (SETTINGS), when that's within about 50 miles.

**Traffic on a trip** (needs the TomTom key). "I'm heading to the airport, let me
know about traffic" starts `watch_trip`: every 2 minutes Jarvis re-routes from the
phone's latest position and raises an alert when the arrival time moves by 5+
minutes (later or earlier), or a new slowdown ahead costs 3+ minutes ("Traffic
update: a traffic jam on I-55 about 6 miles ahead, adding about 7 minutes. You'll
now reach Springfield Airport around 4:12, about 7 minutes later."). The app should
`POST /v1/heartbeat {"in_car", "location"}` about once a minute while driving; the
response's `alerts` (each with `text` and `sentences` for `/v1/speak`) are new
since the last call. Without heartbeats, an alert is spoken at the start of the
next answer. Alerts also show on the HUD. The trip ends on arrival, after 30
minutes without a position, or on "stop watching traffic". `trip_status` answers
"am I still on time?". Thresholds: `[remote.route] alert_minutes`, `incident_minutes`,
`check_seconds`.

**Out and about** (needs the TomTom key; `tools/explore.py`):

* `find_nearby`: "nearest gas station", "coffee near the mall", "an EV charger", "a gas
  station on the way" (along the watched trip). Ranked by live drive time (Matrix API),
  with opening hours and, for EV chargers, free plugs right now.
* `traffic_report`: "how's traffic on I-55?", "any accidents downtown?": speed vs
  normal (Traffic Flow) plus accidents, closures and road works (Traffic Incidents).
* `compare_travel_times`: "which is quicker, Costco or Walmart?"
* `show_map`: around you, a place, or "my route". The PNG (map + traffic tiles +
  markers) is drawn on the computer, so the TomTom key never leaves it.
* `navigate_to`: "take me to the second one" / "navigate to the airport": the `/v1/ask`
  reply carries `"navigate": {"name", "address", "lat", "lon"}` and the phone starts
  turn-by-turn navigation. Car app only.
* `show_radar`: "show me the radar", "is it raining around me", "zoom out", "radar for
  Springfield". The NEXRAD composite (Iowa Environmental Mesonet, free, US only, new every
  5 minutes) over the dark map, centred on the car, with one spoken sentence on what's
  nearby ("Light rain to the northwest, about 12 miles away."). Its map has
  `"kind": "radar"` and `"refresh_s": 300`: the car app fetches
  `GET /v1/radar/<id>.png?w=&h=&theme=dark&lat=&lon=&heading=` again that often and gets
  the latest radar (JPEG), re-centred on the car, with the car arrow, the watched trip's
  route and the radar's own time. Radar tiles are cached 4 minutes on the PC.
* `rain_on_route`: "will I hit rain?", "weather ahead": what the radar shows now along the
  rest of the watched trip, every 2 miles, with the route's ETAs ("Heavy rain from
  Shelbyville to Riverton, starting about 35 minutes ahead."). A watched trip also gets one
  heartbeat alert (`"kind": "weather"`) per stretch of heavy rain 10-30 minutes ahead.

Maps also appear in the HUD log. The `/v1/ask` reply adds `"map": {"id", "url",
"caption"}` (fetch `url` with the same Bearer key) and, after `find_nearby`,
`"places": [{"n", "name", "address", "lat", "lon", "drive_minutes", "hours", "phone"}]`.
Not on the free TomTom key: fuel prices and parking availability.

For the quickest spoken reply: call `/v1/ask` without `voice` and speak the pieces in
its `sentences` list, fetching `/v1/speak` for the next piece while the previous one
plays (`"lead_in_ms": 0` for every piece after the first). While the model writes the
reply, Jarvis already generates the voice for each of those pieces (a long first
sentence is cut at a comma so the first audio is short), so `/v1/speak` for them is
usually instant. Pieces that end mid-sentence get no trailing silence.

Speech recognition (desk and phone) takes a `vocabulary` list of names to expect and
`[voice.corrections]` ("heard" = "meant") in `config.toml`.

Security: the HUD server binds to 127.0.0.1 only; every API call and the WebSocket
require a random per-launch token embedded in the page, and the WebSocket
rejects other origins, so other websites in your browser can't drive Jarvis.

## Phone, car and watch apps (Jarvis Auto)

**Jarvis Auto** is the Android app for Jarvis. It works on the phone, in the car through **Android Auto**,
and on a **Wear OS** watch. All three use the Jarvis you run yourself, through the `[remote]` API above,
over your home network or a VPN such as WireGuard. It has no ads and no analytics, and it sends nothing to
anyone but your own Jarvis.

![Jarvis Auto on Android Auto: turn-by-turn and the route map beside the live weather radar and Jarvis's spoken answer](docs/images/jarvis-auto-android-auto.webp)

- **Phone:** a HUD in Jarvis's style: the animated orb, the conversation, quick commands, history, a HOME
  dashboard with one-touch controls, and LINK settings (server address and key, **SAVE + TEST**). Tap to
  talk, or type. Replies are spoken in Jarvis's own voice, sentence by sentence, and music pauses for them.
- **Android Auto:** a car-screen app that listens through the car's microphone and speaks through the car.
  It has Quick, History and HOME screens (lights, purifiers, sprinklers, presets...). Jarvis's alerts are
  read out as they arrive: traffic on a watched trip, new email, home alerts ("the dryer has finished") and
  heavy rain ahead. Maps show on the car screen.
- **Weather radar in the car:** "show the radar" (or the quick command) puts the live NEXRAD radar on the
  car screen, centred on the car with your route drawn on it, and Jarvis says what's nearby ("light rain
  about five miles to the west"). It stays live, refreshing every 5 minutes, and **LARGER** grows it up to
  full screen. "Will I hit rain?" checks the rest of the trip.
- **Turn-by-turn in Jarvis:** "navigate to ..." guides in Jarvis itself, with the next turn on the car
  screen and in the car's cluster or head-up display, a small route map, and live-traffic rerouting from
  `/v1/route`. Ask about traffic, the rain on your route or the nearest gas station along the way.
- **On the phone itself:** "open <app>", "call <contact>" and "text <contact> ..." run on the phone. A text
  is read back and sent only after you say yes. Contacts stay on the phone.
- **Wear OS (Galaxy Watch and others):** Jarvis's orb opens the app; tap it to talk. There are home switches,
  a tile, an arrival-time complication, and turn-by-turn on your wrist during a trip. The watch goes
  through the phone.

Android 10 or later on the phone (Android 11 or later on the watch). Set up the desktop side first: turn
on `[remote]`, put the phone's network (or the VPN's) in `allow`, and give the app its own key in
`[[remote.devices]]`. Then enter the address and key in the app's LINK tab. A TomTom key
(`[remote.route] tomtom_key`) adds driving times, traffic, maps and turn-by-turn.

**Jarvis Helper (texts).** Jarvis Auto can send texts, but it doesn't read your messages, and Google Play
doesn't allow that kind of app to. **Jarvis Helper** is a small separate app that you sideload (install from
its APK, outside Google Play). With its text sync turned on, it sends your phone's SMS and MMS, with your
contacts' names, to your Jarvis (`POST /v1/texts`). They then show in the HUD's TEXT MESSAGES panel, in "any
new texts?" and in the announcements, and they're kept on your Jarvis for 30 days. Turn on `[texts]
enabled = true` on the desktop first. Turning sync off in the helper deletes what it sent.

**Joining the testing.** Jarvis Auto is in internal testing on Google Play. To join, or to get the Jarvis
Helper APK, email **jarvis@andy.b-4.cc** with the Google account you use on your phone.

## What it can do

`get_time`, `open_app` (approved list in `config.toml` only), `open_url`,
`media_control` (play/pause/next/volume), `play_music` / `now_playing`, `news_headlines` / `news_article`, `search_files` / `open_file`, `system_status`, `top_processes`,
`get_weather`, `wikipedia_lookup`, `open_web_search`, `remember` / `recall` /
`list_notes` / `forget` (long-term memory), `set_reminder` / `list_reminders` /
`cancel_reminder` (spoken when due), and `calendar_events` once Microsoft 365
is set up.

**Memory.** "Remember that ..." saves a note in `data/jarvis.db` (if the model only *says* it noted
something, Jarvis saves it anyway). Saved notes are part of every request (the newest ~1,500 characters;
past that, the notes closest to each request are added to it), so Jarvis uses them without having to
think of searching; `recall` searches by meaning and returns only close matches. A note saying how to
pronounce something ("Siobhan is pronounced Shivawn", "MPH is read as miles per hour") changes what the voice
says, at the desk and in the car. Something that happens once at a time ("pick up the kids at 4 o'clock")
isn't saved as a lasting note: Jarvis offers a reminder instead (or keeps it if you say so).

**Music.** "Play Cake radio", "shuffle Green Day", or "play Short Skirt Long
Jacket by Cake" looks the artist or song up on YouTube Music (via `ytmusicapi`,
no sign-in) and opens it in the browser, which starts playing by itself; anything
already playing is paused first. Artist radio works for any artist. Pause, skip
and volume use the media keys; "what's playing?" reads Windows' media sessions (on a Mac, Music and
Spotify).
Optional shortcuts go in `[music.presets]`. (iHeartRadio's Windows app was tried
first: it ignores links to stations, so it can't be started hands-free.)

**File search.** "Find my car insurance letter", "where's the Jarvis
config on the G drive?", "PDFs from this week", "search my files for the lease"
(`search_files`), then "open the second one" / "show it in Explorer"
(`open_file`; "show it in Finder" on a Mac). Only the `[filesystem] allowed` folders are searched. At every
start Jarvis rescans all of them in the background (smallest first, and again
every `rescan_hours`) into its own index, `data/file_index.db` (SQLite with a
trigram text index): about 1 million entries here, ~350 MB, and name searches
answer in ~10 ms. While a rescan runs, the previous index keeps answering.
Skipped: File History, the recycle bin, node_modules/.git/venvs and AppData (on a Mac,
~/Library and the Trash). Windows Search (Spotlight on a Mac) adds matches *inside* documents where it
indexes (for example C:\Users\you and D:\), automatically when few names match. `open_file` only
opens items inside the allowed folders and never runs programs or scripts
(those are shown in File Explorer or Finder instead).

**News.** "What's the latest news?" reads numbered headlines (NPR, New York
Times and BBC by default; "local news" = the feed you set as `local`; also world, business,
technology, science, health, politics, or any topic via Bing News) and asks which
one you'd like more on. "Tell me more about number two" (or "...the one about
the explosives") fetches the article and gives a spoken overview; "read me the
whole article" reads it; "open it" opens it in the browser. The New York Times
blocks automated reading, so for NYT stories Jarvis uses the same story from
another outlet (it says so), or NYT's own summary if none is found; "open it"
uses your signed-in browser for the full NYT article. Feeds are configurable in
`[news.feeds]`.

### Productivity

**Morning briefing and wrap-up.** "Brief me this morning" (or "morning briefing",
"brief me"): today's meetings and when to leave for an in-person one (drive time
from home), mail that needs you grouped by account, reminders, deadlines this week,
replies you're watching for, the weather and three headlines. "Wrap up my day":
mail still open from today, sent mail nobody has answered for 3+ days, tomorrow's
first commitment, unread mail in watched folders, the to-do list, tomorrow's
reminders and deadlines. Everything is gathered in parallel straight from the tools
(a few seconds), then read out. The HUD shows a reminder of each command at the top
left (7-10 AM and 3-6 PM) until you've asked for it that day.

**Focus mode and VIPs.** "Focus for 90 minutes" (or the 30M / 60M / 90M buttons in
the HUD's **FOCUS · VIP** panel, the column right of the orb): new-email announcements are held except
from enabled VIPs; when it ends Jarvis says what came in ("While you were focused, 6
emails came in, from ..."). "End focus" stops it early. The VIP list (`data/vips.json`)
is edited in the panel (add, remove, switch each on or off, ALL ON / ALL OFF) or by
voice: "update VIP list", "add Dave Smith, dave@acme.com", "remove Dave", "turn off
Dave", "turn all VIPs off". An entry is a name, an address, or both; "@acme.com"
covers a whole company.

**Text messages (read-only, off until you turn them on).** They're private, so SETUP asks first, and both
settings start off: `[texts] enabled = true` shows them, and `announce = true` also says new ones out loud.
With Microsoft Phone Link linked to the phone, Jarvis reads the texts
Phone Link syncs (recent SMS and MMS; not RCS chat messages), with names from the phone's contacts:
"any new texts?", "what did Alex text me?", "read my texts from yesterday". The HUD's **TEXT
MESSAGES** panel, under FOCUS · VIP, lists the last 24 hours; `show = "3d"` (or `"12h"`, up to `"30d"`)
changes how far back the panel and "any new texts?" look. New texts are announced ("Text from
Alex: ..."); a sender not in your contacts is only "a text from a number not in your contacts".
Announcements follow the Speak switch, the `[email]` quiet hours and focus mode (VIPs by name come
through). Jarvis never sends a text, and never logs a message's words.

Where the texts come from: the sideloaded **Jarvis Helper** phone app (see
[Phone, car and watch apps](#phone-car-and-watch-apps-jarvis-auto)), with its text sync turned on, sends its
own SMS and MMS (with the phone's contact names) to `POST /v1/texts`. They're kept 30 days in
`data/texts.db` and used while the app keeps sending. Otherwise Jarvis reads Phone Link's database (opened
read-only). Since December 2026 Phone Link encrypts that database; Jarvis then says so (on the HUD and when
asked) instead of showing the last texts it could read. Turning sync off in the app deletes what it sent
(`DELETE /v1/texts`).

**Speak switch.** With *Speak replies* off on the HUD Jarvis says nothing out loud, neither replies nor
announcements (email, texts, reminders, home alerts, meeting prep) nor chimes; everything still shows
on the HUD, and yes/no questions appear there. The switch is kept across restarts (`data/controls.json`).

**Email.** "What needs me?" / "anything important since 8?" sorts unread mail (Inbox
and watched folders) by rules into needs-you, bills & receipts, and FYI, and reads
only the needs-you ones (VIPs first). "Reply to that and say Thursday at 2 works":
read back, sent only after your yes, in the same thread. From the car, replies are
saved and offered for a yes after your next request at the desk. "Remind me if Dave
hasn't replied by Friday" watches for the reply (quiet if it comes, spoken if it
doesn't); "who am I waiting on?" lists sent mail with no answer for 3+ days.
**Deadlines:** "respond by Dec 5", "renewal due 1/15" and similar in the last two
weeks of mail; "find deadlines", then "add number 2" puts it on a calendar (all day,
after your yes) with a reminder a week ahead. The morning briefing mentions new ones.

**Meetings.** Ten minutes before a meeting with other people in it (Microsoft 365
calendars), Jarvis says who's in it, their latest email, what was agreed last time
and anything open with them; "prep me for my next meeting" does it on request.
"Take notes" records your microphone and the computer's sound (the other side of a call; Windows only for
now) separately, transcribes both on this computer as it goes, and holds announcements meanwhile;
"stop taking notes" has the AI server write a summary, decisions and action items
(a minute or two later Jarvis says they're ready). Notes go to `data/meeting_notes/`
(Markdown with the transcript). "Go through the action items" makes a reminder for
each of yours after a yes. Uses `soundcard` for the computer's sound.

**Desk helpers.** Copy some text, then "make this more professional", "summarize
this", "turn this into bullet points": the result goes back on the clipboard, ready
to paste. "Add to my list: call the insurance agent" / "what's on my list?" / "mark
2 done" keeps a to-do list (`data/todo.json`), separate from memory notes.

### Home devices

The `home` tool checks and controls devices on the LAN listed under `[home]` in
`config.toml`: "what's on in the house?", "turn off the garage TV", "put Netflix on
in the bedroom", "kitchen speaker volume 30", "pause the office speaker", "is the
printer low on ink?", "dim the office lights to 40", "close the shades".

| Kind | How | Notes |
|---|---|---|
| `roku` | ECP, HTTP port 8060 | Needs *Control by mobile apps > Network access* = Default on each Roku, or it only reports status. Apps launch from a table of well-known channel ids. |
| `cast` | Google Cast, port 8009 | Volume, mute, play/pause/stop/skip, what's playing. |
| `androidtv` | Android TV Remote, ports 6466-6467 | One-time pairing: "pair the living room TV", then read out the code shown on the TV. |
| `bose` | SoundTouch, HTTP port 8090 | Power, volume, mute, presets, TV/Bluetooth source. |
| `printer` | IPP, port 631 | Status and ink/toner levels. |
| `lutron` | Caseta LEAP, port 8081 | One-time pairing: "pair the Lutron bridge", then press the button on the back of the bridge. Lights, shades, fans and scenes then appear automatically (new ones within 10 minutes). Optional shorter names: `names = {"Basement Sitting Area Main Lights" = "Basement Lights"}` on the device entry (the bridge's name still works too). |

Cloud-connected appliances, configured in their own sections under `[home]`:

| Section | What | Sign-in |
|---|---|---|
| `[home.lg]` | LG ThinQ washer/dryer: state, time left, "the dryer has finished" | Personal Access Token from connect-pat.lgthinq.com |
| `[home.nest]` | Nest thermostat: temperature, setpoint, mode, eco, fan | Google Device Access project, then **RE-AUTHORIZE NEST** in SETTINGS > home > nest (opens Google's sign-in in this computer's browser; no restart needed) or `python -m jarvis.tools.nest auth`. Google ends the sign-in after 7 days while the OAuth consent screen is in Testing: publish it to Production |
| `[home.ring]` | Ring cameras: status, battery, motion history, snapshots, motion detection, siren (asks first), real-time motion announcements | `python -m jarvis.tools.ring auth` (unofficial API; only a refresh token is stored) |
| `[home.mocreo]` | MOCREO sensors, read locally: the hub runs in Hybrid Mode and publishes to an MQTT broker you run (Mosquitto, for example), and Jarvis subscribes read-only. Temperature / leaks, named in `[home.mocreo.names]`; alerts for leaks, per-sensor limits (`[home.mocreo.limits]`) and sensors that go quiet | An MQTT user for Jarvis on the broker (`mqtt_host`, `mqtt_user`, `mqtt_password` in `config.toml`) |
| `[home.ge]` | GE appliances via SmartHQ, live connection: the dishwasher's state, wash stage, time left, door, rinse aid, "the dishwasher has finished"; the dishwasher can also be started, paused or cancelled (GE's remote start: someone must close the door and press Remote Enable on it first, so it can't start open or empty). Other GE appliances are read-only | `python -m jarvis.tools.ge auth` (handles the emailed code; only a refresh token is stored) |
| `[home.chargepoint]` | ChargePoint home charger: plugged in / charging, kW, kWh and miles added, start / stop, "the car has finished charging" | `python -m jarvis.tools.chargepoint auth` (password, or the browser's `auth-session` cookie if the bot check blocks it) |
| `[home.meross]` | Meross smart plugs: on/off, power in watts (metering models), by their names in the Meross app | `python -m jarvis.tools.meross auth` (only the session token is stored) |
| `[home.govee]` | Govee lights and plugs: on/off, brightness, color and white temperature, scenes (Govee's, your DIY scenes and snapshots), multi-colour patterns across the light's sections, music mode; a double-width HOME card with preset buttons (`[home.govee.presets]`); "the Govee lights" when there is one | `api_key` from Govee Home: Profile > Settings > Apply for API Key; check with `python -m jarvis.tools.govee` |
| `[home.blueair]` | Blueair air purifiers: air quality (PM2.5), filter use, on/off, auto / night mode, fan speed | `python -m jarvis.tools.blueair auth` (only the session is stored, not the password) |
| `[home.dogwatch]` | DogWatch SmartFence transmitter: online on the network and checking in with DogWatch (via Pi-hole's query log); spoken alert when it drops | optional `pihole_password` (a Pi-hole app password); if Jarvis and the fence are on different networks, allow HTTP from Jarvis's computer to the transmitter |
| `[home.bhyve]` | B-hyve sprinkler timer: schedule on/off, watering now (zone, time left), rain delay, next and last watering; water a zone (asks first), stop, set/cancel a rain delay; "the sprinklers have finished" | `python -m jarvis.tools.bhyve auth` (only the session token is stored) |
| `[home.fortigate]` | The FortiGate (read-only `network` tool): "is the internet up?", bandwidth in use, "who's home?" / "is Sam home?" (phones on the Wi-Fi, from `[home.fortigate.people]`), and an announcement when a never-seen device joins | A REST API admin with a read-only profile, trusted host = this computer |

Questions about the thermostat, the laundry, the internet or who's home read the device before the model answers.

**Adding a manufacturer.** Each brand above is one file in `src/jarvis/tools/`. It ends in a `BRAND`
declaration that sets:
- how to connect;
- the words for its devices and their HOME group;
- what the model is told;
- the example voice commands on the HUD;
- its alerts.

Nothing else names a brand, so anyone with devices to test can add one. [docs/adding-a-home-brand.md](docs/adding-a-home-brand.md)
walks through it, starting from [docs/home-brand-template.py](docs/home-brand-template.py). To try a brand
on its own, read-only, run `python -m jarvis.tools.home_brands check <brand>`.

**Adding devices.** HOME > **+ ADD DEVICES** finds devices and writes them into `[[home.devices]]` for
you. SCAN THIS NETWORK listens a few seconds for devices announcing themselves (mDNS and SSDP, as Google
Home and phones do) and asks each its name: Rokus, Google / Android TVs, Google and Nest speakers, Bose
SoundTouch, printers and Lutron bridges. Other things it hears (HomeKit, Hue, Sonos, smart TVs) are listed
as found but not supported yet. Announcements don't cross routers, so for devices on a separate network
(an IoT network) type its address range (`192.168.20.0/24`, private ranges of up to 256 addresses) or one
address: those are checked on the few ports these devices answer on. A range check makes many connections
in a few seconds, which a firewall with intrusion prevention may notice. Tick the devices, name them, and
ADD (it asks first, keeps a backup of `config.toml`, skips ones already there), then restart. The same
window lists the cloud accounts (LG, GE, Nest, Ring, Meross, Govee, Blueair, B-hyve, ChargePoint, MOCREO,
FortiGate), whether each is **SUCCESSFULLY SET UP**, and what it needs. A scan's progress and result
("Scanning…", "3 new devices found", "Nothing found there") show in bold yellow at the top of the results,
so they don't get lost among earlier findings.

**Guided set-up.** Each thing an account still needs is a link. It opens SETTINGS at the exact field to
fill in, with the help next to it (web addresses in help text open in your browser in a new tab). **SAVE &
CHECK** saves the change and tests the account right away. **BACK TO DEVICES** returns to the scan results
to carry on. A sign-in that needs a password still runs in a terminal (`python -m jarvis.tools.<brand>
auth`); the link shows the command.

**When a service stops answering.** If a home service that was working can't be reached, Jarvis says so
once, for example "The Nest sign-in has expired, so I can't reach it. Sign in again to reconnect it.", and
again when it's reachable. A sign-in that expired or was refused is announced at once; a service that just doesn't answer,
after two failed checks in a row. Its devices stay on the HOME screen as **NO ACCESS** tiles with what's
wrong and since when, plus **NETWORK ✓ / ✗ · ACCESS ✗**: a ✓ means the service still answered, so your
network is fine and only the account is the problem. To silence these announcements, say "stop telling me
when home services can't be reached" (or "stop the Nest alerts" for one service) and "turn those back on"
to resume; that writes `announce_unavailable = false` under `[home]` or the one `[home.<brand>]`, which you
can also set yourself.

**HOME screen.** The HUD's HOME tab (or "show home status") shows every device above, grouped (lights,
climate, TVs, speakers, appliances, car, cameras, plugs, office), with the internet status and who's home
across the top and anything needing attention highlighted. Cards have one-touch controls: lights on/off and
brightness, TV power/volume/mute, speaker play/pause/volume, thermostat ±1° / heat / cool / eco / off,
charger start/stop, plugs on/off, and a camera's latest picture. It refreshes every minute while open.
The siren and pairing stay voice-only (they ask first / need you at the device).

**Home history.** Every HOME reading (every 2 minutes) is kept in `data/home/history.db` (`[home.history]`,
on by default): temperatures, humidity, set points, freezers, air quality, purifier fan and filter, ink,
camera battery and Wi-Fi, charging energy, internet speed, firewall load, Wi-Fi clients and radio use, switch
PoE, and the weather outside; how long each TV, speaker, light, plug, appliance and purifier was on, the furnace
heating or cooling, the sprinklers watering, the car charging, who was home, and outages; and moments: camera
motion, every home alert, what a speaker or TV played, and B-hyve's own watering log (zone, minutes, gallons).
Raw readings are kept 35 days, hourly low / average / high forever. Each card's 📈 button (and a click on the
network row) opens its graphs for 24 hours, 7 days, 30 days or a year. Ask by voice too: "how long was the
living room TV on today?", "how cold did the garage freezer get last night?", "how often did the sprinklers
run this month?", "when did Alex get home?", "what was on the most this week?" (the `home_history` tool).

Pairing certificates and tokens are kept in `data/home/`. If your devices are on a separate IoT network,
let only this computer reach these ports, one way, so devices on the IoT network can't start connections back.

Risky actions (currently: deleting a memory) ask for a spoken or typed yes/no,
and the code — not the model — decides whether it happened.

## Configure

Use the HUD's **SETTINGS** tab, or edit `config.toml` yourself (git-ignored; `config.example.toml`
documents every option).

**SETTINGS tab.** Every section and setting in `config.toml`, plus the documented ones you haven't set
(greyed, with **set** / **ADD THIS SECTION**), each with its note from `config.example.toml`. Search finds a
setting by name or note. Sections with others under them (PAGES > HOME, llm, voice...) fold up in the menu;
the arrow opens or closes them, and they open by themselves when you search or follow a link to a setting.
Lists (folders, aliases) are one per line; email accounts, devices and calendars are
cards you can add and remove. Saving changes only the lines that changed, so comments and layout stay. The
result is checked by loading it as Jarvis would, and the previous file is kept in `data/config_backups` (last
20). **EDIT FILE** edits the whole file as text. Secrets (keys, tokens, passwords, secret calendar addresses)
never go to the page: it shows only whether each is set, an empty box keeps the saved one, and in the file view
they show as `"__KEEP:…__"` markers. A value changed by voice ("speak faster") wins over `config.toml` and is
pointed out. **SETUP** asks the first-run questions again. **RESTART JARVIS** applies saved settings. Without a `config.toml` the tab shows the example, and
saving creates the file.

The main sections:

- `[assistant]` the assistant's name; `user_name`, how it addresses you ("sir", "ma'am", your name, or
  empty for neither, used in its own messages too: "Sam, the dishwasher has finished"); home location
  for weather; units
- `[apps]` the allowlist of apps Jarvis may open
- `[voice]` microphone/speaker (partial device name), Whisper size, the voice (`tts_engine`, `tts_voice`),
  wake-word sensitivity. Kokoro is the voice out of the box. **Piper** (faster, less natural) is an optional
  extra because it's GPL-licensed: install it with `uv sync --extra piper` (keep `--extra piper` on later
  `uv sync` runs, or it's removed), then set `tts_engine = "piper"`. **Phonon** (Gradium's Phonon 31M,
  Apache-2.0, being tried as an alternative to Kokoro) is another optional extra: `uv sync --extra phonon`,
  then `tts_engine = "phonon"` and a catalog voice such as `tts_voice = "Edwin"` (British men: Edwin, Hugh,
  Alfie, Spencer, Toby, Teddy). Either one asked for without being installed falls back to Kokoro's
  `bm_george`. `scripts\voice_samples.py` renders the same lines with each installed engine and times them.
- `[llm]` model name, `reasoning_effort` (`"none"` = fast; try `"low"` if it
  makes poor choices)

### Calendars

`[calendar]` in `config.toml` merges any number of sources (duplicates of the
same meeting across calendars are shown once):

- **Microsoft 365** accounts (`[[calendar.microsoft]]`), read through the
  multi-tenant Entra app *Jarvis Calendar (local assistant)* (delegated
  `Calendars.Read` only; created with `scripts/create_entra_app.py`). Sign in
  with `.\.venv\Scripts\jarvis.exe --calendar-login [account]` (Mac: `.venv/bin/jarvis --calendar-login`). Use a
  private browser window so the browser doesn't reuse another signed-in
  account; Jarvis rejects a sign-in that doesn't match the configured account.
  Tokens are DPAPI-encrypted in `data/graph_token_cache.bin` (in the Keychain on a Mac).
- **iCal feeds** (`[[calendar.ics]]`), e.g. Google's *Secret address in iCal
  format*. Fetched at most every 10 minutes.

**Changing events** ("put lunch with Bob on my Google calendar Thursday at noon",
"move my dentist appointment to 4:30", "cancel tomorrow's standup"): the tools
`calendar_add`, `calendar_change` and `calendar_cancel` work on the Microsoft 365
accounts (delegated `Calendars.ReadWrite`) and on Google Calendar (`[calendar.google]`,
the Calendar API with scope `calendar.events`). Every change is read back (calendar,
title, day and time; guests to be notified) and needs a yes, at the desk or from the
car app. With no calendar named, Jarvis asks; an event is found by words from its
title (plus its date) and several matches are asked about. Sign in with
`--calendar-login` (Microsoft: device code per account; Google: browser sign-in).

Google Calendar setup (once): in console.cloud.google.com create a project, enable
the *Google Calendar API*, configure the OAuth consent screen (External; publish it
"In production" so the sign-in doesn't expire after 7 days; Google will show an
"unverified app" warning for your own app), create an OAuth client of type *Desktop
app*, download its JSON as `data/google_client_secret.json`, then run
`--calendar-login`. Once signed in, that calendar is read through the API (live)
instead of its iCal link (`replaces_ics`).

With Google **Advanced Protection** no app may connect to the calendar
(`Error 400: policy_enforced`); use `mode = "web"` in `[calendar.google]` instead:
adding opens Google Calendar's own new-event page in Edge, filled in, and you click
Save; moving or cancelling finds the event in that calendar's iCal link (`ics`) and
opens its day for you to change it. Desk only; no sign-in or Cloud project needed.

### Email

"Send an email to Bob from work saying…" `[email]` lists the accounts
(`[[email.accounts]]`, each with spoken `names`) and an address book
(`[email.contacts]`). Set up with `.\.venv\Scripts\jarvis.exe --email-login` (Mac:
`.venv/bin/jarvis --email-login`):

- **Microsoft 365** (`type = "microsoft"`): the same Entra app as the calendar,
  signed in with delegated `Mail.Send` + `People.Read` (+ `Calendars.Read`).
  Sent through Microsoft Graph; a copy goes to Sent Items. Names are looked up in
  the address book, then the account's contacts/people.
- **Gmail** (`type = "gmail"`): an app password (2-Step Verification required),
  checked against Gmail and saved DPAPI-encrypted in `data/`; sent over SMTP.
- **Gmail in Edge** (`type = "gmail_web"`, for accounts where app passwords and
  third-party access are blocked, e.g. Google Advanced Protection): Jarvis opens a
  filled-in Gmail compose window in an Edge profile (`edge_profile`, default the
  `[music]` one) and you click Send. Desk only.

Reading (Microsoft 365 accounts, `Mail.Read`, read-only, nothing is marked read):
"Any new email?" checks the Inbox; "Check the Clients folder" / "Anything unread in
Invoices on Acme Corp?" checks a folder or subfolder at any depth (spoken names
match loosely; "Inbox/Clients" picks one when names repeat); "Any email from Bob?"
searches every folder; "Check all my folders" covers everything except Deleted
Items, Junk, Drafts and Sent; "What folders do I have?" lists folders with unread
counts. New mail is announced from the Inbox and from each account's
`watch_folders` (e.g. `["Clients", "Invoices"]`, or `["all"]`), so mail that rules
file away is announced too. Gmail can't be read (Advanced Protection).

Nothing is sent without a yes to a read-back of the account, recipients, subject
and text: at the desk through the normal confirmation (voice or HUD); from the
car app, Jarvis reads it back and the next reply ("yes" / "no") sends or cancels
it (anything else drops it; it expires after 3 minutes). With no account named,
Jarvis asks which one; an unknown or ambiguous recipient is asked about, never
guessed.

### Movies and TV (Radarr / Sonarr)

`[radarr]` and `[sonarr]` in `config.toml`: `url` and `api_key` (Settings -> General ->
Security), optionally `quality_profile` / `root_folder` (default: what most of the
library already uses). "Download Dune Part Two" looks the title up, reads back the
match ("Add the movie Dune: Part Two (2024) to Radarr and start downloading it now?")
and on a yes adds it with the search started immediately; already in the library but
missing -> a new search; already downloaded -> says so. Shows: the whole show, or
"just season 3". "What's downloading?" reads both queues. Works from the car too (the
yes/no is the next request).

### Plex

`[plex] url` and `token` (your X-Plex-Token): "scan the Movies library", "refresh Plex
TV", "scan all Plex libraries" start a library scan (Plex's "Scan Library Files");
"is Plex still scanning?" reports running scans.

### qBittorrent

`[qbittorrent] url` (plus `username` / `password` if its Web UI asks this computer to log in):
"how are the torrents doing?" lists what's downloading (progress, speed, time left),
what's stalled for lack of seeds, and what's finished. Read-only.

### SyncBack

If SyncBack (Free, SE or Pro) is installed, Jarvis finds it and its profiles by itself
(override with `[syncback] exe` / `profiles_dir`). "Sync the movies", "run the Pixar
and Disney syncs", "sync everything" start those profiles minimized in the background
(`SyncBackFree.exe -m "<profile>"`); short names match the full profile names. "How did
the syncs go?" reads each profile's last run and result; a run Jarvis started posts
"SyncBack: Movie sync finished." on the HUD when it ends. Works from the car app too.

### Your own pages (SETTINGS › PAGES)

Build a tab of your own without code: **SETTINGS › PAGES** (first in the list).

1. **+ CONNECTION**: where the data comes from.
   - **MCP server**: its streamable HTTP address, with no sign-in, a bearer token, or **OAuth** (SAVE, then
     **SIGN IN** opens the server's sign-in page in the browser; the tokens refresh on their own).
   - **Web API**: an address that answers JSON, with no sign-in, a bearer token, an API key header, or a
     username and password.
2. **+ PAGE**: the tab's name and how often it's read again (every 15 minutes by default, 5 at the least).
3. **+ PANEL**: pick the connection, then a tool (MCP) or a path and query (web), and fill in its arguments.
   **TRY IT** reads it once and shows what came back: pick the list to show, click the fields you want as
   columns (or **add all as columns**, up to 12), choose how each is shown (time, "2 h ago", money, a
   status chip...), and see the preview. A panel can be a table (optionally grouped under TODAY / YESTERDAY
   by a date field, sorted, limited), a tile in the top row (one number), a key / value list, or a bar list.
   **WIDTH** (full, half or quarter) and **ROW** place it: four quarters fill a row, so 1/4 + 1/2 + 1/4 fits
   one, and the builder warns when a row is over-full. Narrow screens show two to a line, then one.
4. **SAVE PAGES**: the tab appears at once, before SETTINGS, and refreshes in the background.

Arguments can hold dates that move with the day: `{today}` and `{midnight_yesterday}` (local midnight),
`{now}`, `{date}` (YYYY-MM-DD), `{days_ago:7}`, `{hours_ago:12}`.

**Read only.** An MCP server's tools are offered only when the server marks them read-only *and* their names are
reads (`get_`, `list_`, `report_`, `search_`...); any other is refused when called. Web connections only GET.
The builder lists the tools it left out and says why, and shows about how many reads a day each connection gets
(some servers record every read in their logs). Tools a server adds later are found by a page's **REFRESH**
(at once), the background re-read (at most hourly) or **LOAD TOOLS** in the builder, and pass the same
read-only check.

**HOME is a page too.** It's listed first under PAGES as a built-in page: rename its tab, hide it, or move it
among the tabs (the arrows on each page set the tab order). Its settings, the `[home]` sections of
`config.toml` (devices, LG, Nest, FortiGate, history...), sit under PAGES in the SETTINGS list and are linked
from its entry. Hidden, it still reads the devices in the background for the car app and "show home status".

Kept on this PC in `data/pages/`: `pages.json` (the connections and pages), `secrets.json` (tokens, passwords
and API keys, never sent to the HUD) and each OAuth sign-in. A panel keeps only the fields you chose. Pages are
this PC's own: a linked device doesn't see them.

## Adding a tool

Write a function, then register it in a module under `src/jarvis/tools/`:

```python
reg.add("name", "What it does and when to use it.",
        params({"arg": {"type": "string"}}, ["arg"]), func,
        confirm=False)   # True = ask the user first
```

Keep descriptions specific — a small local model relies on them heavily.

## Development

```powershell
python -m uv run pytest                       # unit tests
python -m uv run python scripts/smoke_test.py # end-to-end against LM Studio
python -m uv run python scripts/voice_selftest.py  # TTS -> wake word -> STT, no mic
```

Logs go to `jarvis.log` (`-v` for verbose).

## License

Jarvis is licensed under the **Apache License 2.0** ([LICENSE](LICENSE), [NOTICE](NOTICE)). You may use,
change and share it, including commercially, as long as you keep the license and notices and say what you
changed.

Parts it uses have their own licenses:
- **Piper** (the optional `piper` extra) is GPL-3.0-or-later. It isn't installed unless you ask for it; an
  installation or copy you share that includes it falls under the GPL.
- **openWakeWord's wake-word models** ("Hey Jarvis" and the others, downloaded on first run) are CC BY-NC-SA
  4.0: **not for commercial use**. Its code is Apache-2.0. A wake-word model you train yourself
  ([docs/wake-word.md](docs/wake-word.md)) is yours.
- **D3** (`src/jarvis/web/static/vendor/d3.min.js`) is ISC; the Kokoro voice model is Apache-2.0; other
  Python packages come from PyPI under their own licenses.

The Jarvis Auto and Jarvis Helper apps are separate and not covered by this repo's license.
