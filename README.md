# Donna

A personal scheduler for the command line. Say what you need to do, and Donna finds the time.

```
donna "study physics 2h by friday"
donna "gym every mon, wed and fri at 6pm for 1h"
donna "remind me to call mum tomorrow at 11"
donna "move gym to 7"
donna "didn't finish physics"
donna "what's on thursday?"
donna "show me the week of 4 jan"
donna "clear everything after 3 tomorrow, except gym"
donna "undo"
```

On its own, `donna` shows today.

A task "at 6" is **fixed**: Donna never moves or splits it. Every other task is **pre-emptive**: it
goes into a pool that Donna moves and splits to fit around the fixed ones. Say "at 6 but movable" to
get 6 only if it fits. So you can wake
up, list everything, and get a timetable:

```
donna "gym 1h after 1pm, drawing 1h, 3d modelling 4h max 1h at a time, mini-project 2h"
```

When the day doesn't go to plan, say so, and the rest is arranged again from that moment:

```
donna "having lunch now, 40 min"
donna "taking a break"              # and later: donna "i'm back"
donna "i need 30 more minutes for drawing"
donna "i did nothing since 3"
donna "i only did drawing"
donna "i can work till 11 today"
```

## Install on Fedora

You need [Ollama](https://ollama.com) 0.35.0 or newer, and a [Pollinations](https://enter.pollinations.ai) key.

```
sudo dnf install uv git
git clone https://github.com/annyman/donna-server
cd donna-server
cp .env.example .env        # then put your key in .env
ollama pull clef-flash
uv tool install --editable .
```

If your shell can't find `donna`, run `uv tool update-shell` and open a new terminal. Keep the
folder where it is, because Donna reads `.env` from it.

## The server

`donna-server` runs the same calendar in the background, for the web UI, phone, widgets and
notifications. The `donna` command works with or without it.

```
donna-server install      # starts now, and whenever you log in
donna-server uninstall
systemctl --user restart donna-server    # after a git pull
```

It listens at `http://localhost:4747`, on this PC only. To reach it from your own devices, use
Tailscale Serve, which `install` prints the command for. There is no password: anyone on your tailnet
can use it, and requests from other websites are refused.

What it can do is in [docs/api.md](docs/api.md).

## Settings

Donna plans between 9 AM and 9 PM every day until you say otherwise. To change that, or the length
of rounds and breaks, copy the example and edit it:

```
mkdir -p ~/.config/donna
cp config.example.toml ~/.config/donna/config.toml
```

Another OpenAI-style provider works too: change the address and model in `.env`.

## How it works

- **clef-flash**, on your PC, decides what you want, which task you mean, and how demanding or
  important it is. A `?` marks a guess it isn't sure of. Correct it by saying so.
- **A cloud model** pulls the title, times and duration out of your sentence. It sees the sentence
  and today's date, never your calendar.
- **Ordinary code** decides when things happen. The rules are in [docs/plan.md](docs/plan.md).

If a model can't be reached, Donna saves the sentence and tries again the next time you run it.
Viewing, undo and the lines about breaks and lost time keep working. The calendar is one file, `~/.local/share/donna/donna.db`.

Every change is also kept in a `log` table in that file, with its time and your sentence, so that a
later version can learn from it. It never leaves your PC.

Reminders appear on the calendar but don't alert you yet.

## When something looks wrong

Add `--dev` to see what each model was asked and answered, what the scheduler did, and full
errors. Your key is never shown, but your sentences and calendar entries are.

```
donna --dev "study physics 2h by friday"
```

## Development

```
uv run pytest -n auto
DONNA_MESSY_FROM=9000 DONNA_MESSY_DAYS=1000 uv run pytest -n auto tests/test_messy_days.py  # more random days
uv run ruff check .
```
