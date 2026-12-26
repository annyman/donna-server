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
donna "undo"
```

On its own, `donna` shows today.

## Install on Fedora

You need [Ollama](https://ollama.com) 0.35.0 or newer, and a [Pollinations](https://enter.pollinations.ai) key.

```
sudo dnf install uv git
git clone https://github.com/annyman/donna
cd donna
cp .env.example .env        # then put your key in .env
ollama pull clef-flash
uv tool install --editable .
```

If your shell can't find `donna`, run `uv tool update-shell` and open a new terminal. Keep the
folder where it is, because Donna reads `.env` from it.

## Settings

Donna plans between 9 AM and 9 PM until you say otherwise. To change that, or the amount of
protected free time, copy the example and edit it:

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
Viewing and undo keep working. The calendar is one file, `~/.local/share/donna/donna.db`.

Reminders appear on the calendar but don't alert you yet.

## When something looks wrong

Put `--dev` first to see what each model was asked and answered, what the scheduler did, and full
errors. Your key is never shown, but your sentences and calendar entries are.

```
donna --dev "study physics 2h by friday"
```

## Development

```
uv run pytest -n auto
uv run ruff check .
```
