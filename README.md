# donna-server

The part of Donna that does the work. It keeps the calendar, asks the models, and plans the day. It
has no screen of its own: these show what it sends, and send it what you want.

**The rule:** all logic lives here, and only here. Clients draw and pass things on. If two of them would
have to work out the same thing, it belongs in this repo.

- [donna-cli](https://github.com/annyman/donna-cli): the `donna` command
- donna-web: the web UI, for the PC and phone

## Install on Fedora

You need [Ollama](https://ollama.com) 0.35.0 or newer, and a [Pollinations](https://enter.pollinations.ai) key.

```
sudo dnf install uv git
git clone https://github.com/annyman/donna-server
cd donna-server
cp .env.example .env        # then put your key in .env
ollama pull clef-flash
uv tool install --editable .
donna-server install        # starts now, and whenever you log in
```

llama-server works in place of Ollama. Donna looks for clef-flash on port 11434, or where
`DONNA_OLLAMA_URL` in `.env` says. clef-flash reads a request in one go, so give it room for that:

```
llama-server -m clef-flash-Q4_K_M.gguf --port 11434 -c 4096 -b 2048 -ub 2048
```

If your shell can't find `donna-server`, run `uv tool update-shell` and open a new terminal. Keep the
folder where it is, because Donna reads `.env` from it. Then install
[donna-cli](https://github.com/annyman/donna-cli#install-on-fedora) to talk to it.

```
donna-server status       # is it running, and can it reach what it needs?
donna-server web          # get the latest web UI
donna-server stop
donna-server start
donna-server restart      # after a git pull
donna-server logs -f      # watch what it says
donna-server uninstall    # stop running in the background
```

It runs as you, so none of these need sudo. On its own, `donna-server` runs in the terminal, with
`--port 4750` for another port and `--dev` to show every step. `donna-server --help` lists it all.

It listens at `http://localhost:4747`, on this PC only. To reach it from your own devices, use
Tailscale Serve, which `install` prints the command for. There is no password: anyone on your tailnet
can use it, and requests from other websites are refused.

What it can do is in [docs/api.md](docs/api.md).

## Or with Docker

Every push to `main` that passes the tests publishes `ghcr.io/annyman/donna-server`. On Linux, with
Ollama on the same PC, run this from this folder, next to your `.env`:

```
donna-server uninstall      # if you installed it before, as both use the same port
mkdir -p ~/.local/share/donna ~/.config/donna
docker compose up -d
```

It uses the same calendar file as before, and the web UI if `donna-server web` has put it there. Update
it with `docker compose pull && docker compose up -d`, and use `docker compose logs`, `stop` and
`restart` in place of the `donna-server` commands. Set `TZ` if you aren't in India. For your phone, add your PC's Tailscale name to `.env` as `DONNA_HOSTS`, because
the container can't find it by itself.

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

If a model can't be reached, Donna saves the sentence and tries again the next time you use
`donna`. Viewing, undo and the lines about breaks and lost time keep working. The calendar is one file, `~/.local/share/donna/donna.db`.

Every change is also kept in a `log` table in that file, with its time and your sentence, so that a
later version can learn from it. It never leaves your PC.

Reminders appear on the calendar but don't alert you yet.

## When something looks wrong

`donna --dev "..."` shows what each model was asked and answered, and what the scheduler did. The
server's own errors are in `donna-server logs`.

## Development

```
uv run pytest -n auto
DONNA_MESSY_FROM=9000 DONNA_MESSY_DAYS=1000 uv run pytest -n auto tests/test_messy_days.py  # more random days
uv run ruff check .
```

## License

[MIT](LICENSE)
