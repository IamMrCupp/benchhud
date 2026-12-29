# OBS browser sources

The virtual camera is one picture. OBS's camera extension has a single sink, so
everything benchhud sends that way arrives as one source, and the meter can't
sit in a different corner of a different scene from the scope.

Browser sources fix that for the data panels. benchhud serves each one as its own
web page on your machine, and OBS adds each page as a Browser source you can
place, scale and crop on its own. Same on macOS, Linux and Windows, with nothing
to install.

## Turning it on

Preferences → Output → **Serve panels to OBS as Browser sources**. Or in the
config:

```toml
[browser_sources]
enabled = true
port = 8780
```

It applies on OK, no relaunch. Open `http://127.0.0.1:8780/` for the list of
panel URLs.

## The panels

| URL | What it shows |
|---|---|
| `http://127.0.0.1:8780/panel/instrument` | The meter and the trend as one instrument: DMM line, the V / A / W / max-current readouts and the graph in one case. The one to use if they sit together. |
| `http://127.0.0.1:8780/panel/meter` | The meter on its own: DMM line plus the V / A / W / max-current readouts. |
| `http://127.0.0.1:8780/panel/graph` | The live V / A / W trend on its own, with the live values in its legend. Each line gets its own vertical range, as the on-stream graph does. History length follows *Graph history* in Preferences. |
| `http://127.0.0.1:8780/panel/job` | The selected job: device, board number, ticket ref, status, and what's wrong if you've written it. Empty when no job is selected. The card is 360 × 96, taller with a fault line, centred across the page; size the source 400 × 200. |
| `http://127.0.0.1:8780/panel/nowplaying` | What's playing on the bench: artwork, title, artist. Slides in on each new track, hides while paused. Linux. See below. |

In OBS: **+** → **Browser** → paste a URL. Every page has a transparent
background, so there's no chroma key to set up — it layers straight over the
scope.

Each page fills its source, keeping its shape: size the source to the space it
should take and the case scales to match, less an 8 px margin on every side. It
fills the width when the source is at least as tall as the case's shape needs
(the height otherwise), so a 400 × 360 source gets a compact instrument 384
wide, the width of a card in a 400-wide source beside it. A source smaller than
the case shows all of it, smaller, rather than cutting it off.

`/panel/instrument` has some give: in a source too short for its shape, the graph
gets shorter — down to a third of its height — so the case still fills the width.
Shorter than that and the whole case scales down. So it can match something beside
it, both ways: a 443 × 296 source gives a compact instrument 427 × 280.

Natural sizes, at 1×, with the readouts in a strip / in 2 × 2 (see below). The
labels use the machine's own sans-serif, so the compact width varies with it:
about 399 with Helvetica, about 406 with DejaVu Sans.

| Page | Strip | Compact |
|---|---|---|
| `instrument` | about 526 × 261 | about 399 × 312 |
| `meter` | about 526 × 143 | about 399 × 194 |
| `graph` | about 376 × 182 | about 376 × 182 |

The one-colour themes add a legend line to the instrument, about 18 px taller.

The DMM line holds room for the meter's widest mode (`CURR:DC`) and a
full-resolution reading (`-88.8888`), so the case keeps its shape as the mode and
reading change. A longer reading — one with an exponent (capacitance always has
one, say `1.234e-06`), its unit attached (`-0.00123V`) or nine characters
(`-0.000123`) — is drawn a little
smaller to fit that room. The case never moves.

## How it looks

The meter and the graph are drawn as an instrument: a metal case, recessed
glass, seven-segment digits with a glow and faint unlit segments behind them.
Preferences → Output → **Overlay theme** picks the look, and **Overlay layout**
puts the four PSU readouts in one row (strip) or 2 × 2 (compact). The same
choice dresses the burnt-in overlay. Or in the config:

```toml
[telemetry_overlay]
theme = "graphite"
layout = "strip"
```

| Theme | Look |
|---|---|
| `graphite` | Graphite case. Digits in the series colours, so each number matches its line. The default. |
| `burnwright` | Burnwright's graphite, cyan digits, an amber DMM value. |
| `aluminium` | Brushed silver case around graphite glass, series colours. |
| `amber-vfd` | Warm amber, like an old vacuum-fluorescent bench meter. |
| `teal-vfd` | The blue-green fluorescent display. |
| `phosphor` | Green phosphor. |
| `red-led` | Red LED, like an old bench supply. |
| `classic` | The original pale cyan LCD, in the case. No glow. |

The one-colour themes draw every graph line in the same colour, so each line
has its own style: voltage thin and dimmer, current bright and thicker, power
dashed. The legend names them.

Power is dashed in the colour themes too. With the supply holding a steady
voltage, power is just current scaled, so the two lines land on the same
pixels — the dashes let the current line show through.

A change shows on stream within a reading or two. The page doesn't need
reloading in OBS.

The terminal can go on stream the same way, from the same server, with its own
link and a pause button. See [TERMINAL.md](TERMINAL.md).

Video stays on the virtual camera. Separate scope and thermal sources are a
different problem (Syphon on macOS, Spout on Windows) and not part of this.

## Now playing

The now-playing banner shows the track playing **on the bench box**, from any
player that publishes it on the desktop (MPRIS). That includes Chrome playing
SoundCloud or YouTube, VLC and Spotify. No accounts or API keys: SoundCloud's
page tells the browser what's playing, and the browser tells the desktop.

- **Which player wins:** the one that's playing. When nothing is, the last track
  stays, so a paused tab elsewhere never takes the banner over.
- **The title:** SoundCloud mixes often repeat the uploader at the front
  (`Alegria - Voices In My Head`). The banner drops that, since the artist line
  already says it.
- **Long titles:** a title or artist too long for the banner scrolls slowly to
  its end and back, pausing at each end, and starts over on the next track. One
  that fits stays still. With reduced motion turned on (`prefers-reduced-motion`)
  it's cut off with an ellipsis instead.
- **The artist line:** for a mix it's usually the uploader's account name, so
  check that your mixes read well on stream.
- **The artwork:** benchhud serves the image file the player reported, and
  only if it really is an image.

Settings under `[now_playing]`: `enabled`, `hide_when_paused`, and `label`
("Now playing"). A size of about 600 × 90 fits the banner.

Linux only. macOS has no public API for what's playing.

## What's wrong, on the job card

The card can say what's wrong as well as what's on the bench — "Won't power up,
power brick tests clean". Write it in the **On stream** field in the Jobs panel, or
from a terminal:

```
benchhud job set 12 --fault "Won't power up, power brick tests clean"
```

Two lines at most, then it's cut with an ellipsis. Change it as you find things and
the card follows. Leave it empty and the card looks like it always did.

It's a separate field from the symptoms, and nothing fills it in for you. Whatever
you type there goes on air — so no names.

## The credit on the job card

The job card carries a small "benchhud" in its corner, so the stream says what
the HUD is without another logo to place. To leave it off, add `?credit=0` to
the job card's address in OBS.

## What goes on air

**The job card never carries the customer.** It sends a fixed list of fields
(`id`, `device`, `board_id`, `status`, `external_ref`, `fault`) rather than hiding the
ones that shouldn't go, so a field added to jobs later stays off stream until
someone decides otherwise. The serial number and the symptoms stay off too: a
serial identifies an owner, and symptoms are free text typed from what the
customer said.

## When benchhud isn't running

The pages keep trying to reconnect and pick the feed back up on their own when
benchhud starts. In between they dim and show "—" rather than the last reading,
so a stale number can't pass for a live one on stream.

The same goes for switching **Serve panels to OBS as Browser sources** off and
on: the pages dim while it's off and come back a few seconds after it's on
again.

## After an upgrade

OBS keeps a Browser source's page loaded while benchhud restarts; the page only
reconnects to its feed. So after an upgrade it used to go on drawing the old
layout until someone pressed **Refresh cache of current page** on the source.

Now each page reloads itself when the benchhud it reconnects to has different
pages from the one it was loaded from. An upgrade that didn't change the pages
leaves them alone, so nothing blinks on stream for no reason. The terminal's
stream page does the same.

One catch: a page loaded from a benchhud older than this has no way to notice.
After the upgrade that brings this in, refresh each Browser source once, or
restart OBS. From then on they look after themselves.

## Who can connect

The server listens on `127.0.0.1` only, so nothing else on the network can reach
it. It also refuses any request whose `Host` isn't `127.0.0.1` or `localhost`,
which keeps out a web page in a local browser trying to reach the port under its
own name (DNS rebinding). OBS on the same machine is the audience; OBS on a
second streaming PC isn't supported.

The same server takes `benchhud job list | new | select | set` and `benchhud camera
list | shot` — the only things here that change anything. Those need a token that's
new every launch, kept in an owner-only file beside the config, and they're refused
from any other origin. The pages above stay read-only. See
[JOBS.md](JOBS.md#from-a-terminal) and
[BENCH-SETUP §7](BENCH-SETUP.md#from-a-hotkey-or-a-script).

## Troubleshooting

| Symptom | Fix |
|---|---|
| Status bar: *browser sources off — port 8780 is in use* | Something else has the port. Pick another in Preferences and update the OBS URLs. |
| Page is blank in OBS | Check the URL starts `http://127.0.0.1:` and that the option is on. `http://127.0.0.1:8780/` in a normal browser should list the panels. |
| Page shows "—" everywhere | benchhud isn't running, or has no readings yet. The meter reads "—" until the PSU answers. |
| Page still has the old look after an upgrade | It was loaded from a benchhud too old to reload itself. In OBS, open the source's properties and press **Refresh cache of current page**. Once is enough. |
| Job card is empty | No job is selected in the Jobs panel. Click one, or `benchhud job select <id>` from anywhere. |
