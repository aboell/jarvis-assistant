# Adding a home-automation brand

Each manufacturer Jarvis can control (Govee, Meross, Nest, Ring and the rest) lives in **one file**:
`src/jarvis/tools/<brand>.py`. That file holds everything for the brand:

- how to sign in;
- how to list and control the devices;
- the words people use for them;
- what the AI model is told about them;
- the example voice commands on the HUD;
- the alerts it raises.

Nothing else in Jarvis names a brand. If you own devices nobody else here has, you're the right person to add them.

## The four steps

1. **Copy the template.** Copy [`docs/home-brand-template.py`](home-brand-template.py) to `src/jarvis/tools/<brand>.py`, then fill it in.
2. **Register it.** Add `"<brand>"` to `MODULES` in `src/jarvis/tools/home_brands.py` (one line).
3. **Add the settings section.** Add a commented-out section to `config.example.toml`, next to the other `[home.*]` sections:
   ```toml
   # [home.<brand>]            # <Brand> plugs: on/off (an API key from the <Brand> app)
   # api_key = ""
   ```
   SETTINGS turns that into a section the user can add, with the comments as its help.
4. **Try it with your own devices**, without starting Jarvis. These commands only read; nothing is switched on or off:
   ```
   .venv\Scripts\python -m jarvis.tools.home_brands               # every brand, and any mistakes in its BRAND
   .venv\Scripts\python -m jarvis.tools.home_brands check <brand> # sign-in, the device list, each device's status
   ```
   Then start Jarvis and say the phrases in your `commands`.

## The driver

The driver is the object your `connect` returns. It needs:

| | |
|---|---|
| `devices` | a list of `home.Device(name, kind, host, aliases, ref)`. Use the names from the brand's app. `ref` is yours (the brand's device id). |
| `act(dev, action, value) -> str` | Does one thing and returns a few words saying what happened ("turned on", "72°F, heating to 70"). Jarvis repeats this, so it should be plain. **`"status"` must only read.** For an action the device can't do, say what it can do: `"NOT DONE: ..."`. |

It can also have:

| | |
|---|---|
| `load()` | Reads the device list. Jarvis calls it at startup and again every `reload_every` seconds; if it fails, Jarvis tries again 10 minutes later. |
| `signed_in() -> bool` | `False` while the user hasn't signed in. `load()` and alerts wait until it returns `True`. |
| `watch(say)` | Alerts. Call `say("The dryer has finished")` from a daemon thread. Jarvis speaks it at the desk and queues it for the phone. |
| `start()` | Called once at startup, after `watch()`: live connections, listeners. |
| `card(dev) -> dict` | Extra fields for the device's HOME card (Govee adds its scene buttons this way). |

A few rules that keep Jarvis responsive and safe:

- **Imports.** Import the brand's library *inside* the methods. Without the library, only your brand turns off, and Jarvis still starts.
- **Timeouts.** Put a timeout (5 to 10 seconds) on every network call. A device that doesn't answer must not hold up a reply.
- **Async libraries.** For an async library, run its coroutines with `ctx.loop.run(coro)`. Keep `ctx.loop` from `connect`.
- **Passwords and tokens.** Never store a password. Keep tokens in `data/home/<brand>_*.json` (gitignored), and never log keys or tokens.
- **Sign-in command.** A sign-in that needs a password goes in a `python -m jarvis.tools.<brand> auth` command. See `meross.py` or `blueair.py`.
- **Asking first.** Anything that could cause harm or cost money, such as a siren, watering or unlocking, asks first. See how `bhyve.py` and `ring.py` use `reg` for a spoken yes. Use a custom `start` to get `ctx.reg`.

## When the service can't be reached

You don't write any code for outages. Let `load()` and `act()` raise when the service fails; Jarvis does the rest. It sorts the error into one of four kinds:

| kind | the error says | what the user hears |
|---|---|---|
| `signin` | `expired`, `invalid_grant`, `401`, `unauthorized`, `not signed in`, or it's a `NeedsSignIn` exception | at once: the sign-in has expired; sign in again with your `auth` command |
| `refused` | `403`, `forbidden`, `access denied`, `blocked` | at once: the service is refusing the connection |
| `no_answer` | a timeout, `connection refused`, `502`-`504`, a name that won't resolve | after two failures in a row: the service isn't answering |
| `error` | anything else | after two failures in a row: it isn't working |

Jarvis says each outage once, and again when the brand is reachable. While it's down, the devices it last had stay on the HOME screen as **NO ACCESS** tiles showing what's wrong. So keep error messages plain, and keep the library's own wording when it already says "expired" or "403". If your sign-in can lapse, raise a `NeedsSignIn` exception (any class with that name) from `load()`. Then the message points the user at your `auth` command, which Jarvis finds in your `setup` text.

Users can silence these with `announce_unavailable = false` in `[home]`, or in just your `[home.<key>]`.

## The `BRAND` declaration

| field | what it's for |
|---|---|
| `key` | The `[home.<key>]` settings section. In code, `home.<key>` gives your driver. |
| `title`, `summary`, `setup` | Shown in HOME > + ADD DEVICES: what it is, what it can do, and how to connect it. |
| `connect(conf, ctx)` | Builds the driver from the `[home.<key>]` settings. `ctx.loop` runs async code, and `ctx.announce` speaks. |
| `needs` | The setting that turns the brand on (for example `"api_key"`). If it's empty, the section existing is enough. |
| `kinds` | The kind of each device, and the words people use for it: `{"purifier": {"purifier", "purifiers", "air"}}`. "Turn off the purifiers" finds every device of that kind. A device's own name always works. |
| `groups` | The HOME screen group for each kind: `lights`, `climate`, `tv`, `audio`, `appliances`, `car`, `yard`, `security`, `plugs` or `office`. |
| `prompt` | What the AI model is told: the device names and the actions they take. `{names}` lists the names, and `{devices}` lists the names with their kinds. For more control, use a function `(driver) -> str`. |
| `commands` | The example voice commands for the HUD's commands list, as `(what you say, what it does)` pairs. They appear once the brand is set up. `{name}` is replaced with the assistant's name. |
| `read_first(text)` | Optional. For a question about your devices ("is the laundry done?"), returns the device to read before the model answers, or `None`. The model then answers from the real reading instead of guessing. Leave out anything that changes something (start, stop). |
| `alert` | The category of your alerts, one word (for example `"laundry"`). With it set, your `watch(say)` starts. |
| `start(driver, ctx)` | Optional custom startup in place of `watch()` and `start()`. It gets `ctx.reg`, `ctx.say` and `ctx.notify(category)`. |
| `scenes` | Set `True` if "scene" on your devices means the brand's own scenes, not Lutron's. |
| `reload_every` | How often to read the device list again, in seconds. The default is 3600; 0 means only once. |

### How the voice commands reach your driver

Jarvis gives the model one `home(device, action, value)` tool. Your `prompt` tells the model which device names exist and which actions they take.

So the commands people can say are whatever the model maps onto those actions: "turn the porch plug off" becomes `home("Porch plug", "off")`, and "is it on?" becomes `home("Porch plug", "status")`. List the actions your `act()` understands in the `prompt`. Put the phrases you have tested in `commands`, so people can see what to say.

## Tests

Add `tests/test_<brand>.py` that fakes the brand's API. Pass a fake `opener` like the template's, or monkeypatch the library. No test may reach a real account or device. `tests/test_govee.py` is a good model.

`tests/test_home_brands.py` already checks every brand's `BRAND`: that its fields are filled in, it has a `config.example.toml` section, and its words and groups are valid. Run everything with:

```
.venv\Scripts\python -m pytest -q
```
