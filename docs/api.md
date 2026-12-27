# The server's API

Everything is JSON at `http://localhost:4747/api`. Times are the PC's own, without a zone:
`2026-12-31T13:30`, `13:30`, `2026-12-31`. Mistakes by the client give a 4xx with
`{"error": "..."}`.

| Request | What it does |
|---|---|
| `GET /plan?from=2026-12-28&days=7` | The days, what is on now and next, tasks without a slot, what undo would take back, and sentences waiting for a model |
| `GET /now` | Only what is on now and next, for widgets |
| `GET /tasks` | Every task still to be done, and those of the last day, each with its `times` and `start` |
| `GET /tasks/3` | One task |
| `GET /events` | A stream of server-sent `plan` events, one for each change. Fetch the plan again on each |
| `POST /do` | Make a change |
| `POST /answer` | Answer the question a change stopped at |
| `POST /preview` | See the plan after a change, without making it |
| `POST /stop` | Give up on a change that is still being worked out |
| `POST /hear` | A recording in, `{"text": "..."}` out. Send the sound itself, as `audio/webm` or similar |

## Changes

`POST /do` with an `action`:

| Action | Also send |
|---|---|
| `say` | `sentence`: anything you could type after `donna` |
| `read` | `sentence`: the same, but new tasks come back as `understood`, to correct and then `add` |
| `add` | `tasks`: a list of tasks, as below. One change, however many |
| `edit` | `id`, `set`: only the values to change, null to take one away. `every`: true for all repeats |
| `move` | `id`, `to`: a new start. A fixed task stays fixed, any other takes it as a wish |
| `pin`, `unpin` | `id`: make it fixed where it is, or pre-emptive |
| `cancel` | `id`, `every` |
| `done` | `id` |
| `missed` | `id`, `minutes_left` if part was done |
| `more` | `id`, `minutes` |
| `break` | `title` and `minutes`, both optional. Without `minutes` it lasts until `back` |
| `back`, `undo` | |
| `waiting`, `forget` | `id` of a waiting sentence: try it again, or drop it |

The reply has a `status`:

- **done**: `messages` to show (each a `text`, and `detail` if it belongs under the one before), `tasks` it was about (ids), `days` that changed, and `changed`, which
  is false if it only looked something up. `others_moved` means that other tasks have new times.
- **failed**: `messages` say why. Nothing was changed.
- **question**: nothing has changed yet. Show `question.text`, with `question.options` as buttons or,
  if that is null, a text field. Then send `/answer` its `id` and an `answer`: the option's position
  from 0, the text, or null for no answer. There can be another question after it. A question stays
  open for at least 30 minutes, unless the server restarts.

A sentence can take a while. To be able to stop it, send a `request` name of your own with `/do`, then
`{"request": "..."}` to `/stop`. It answers `{"stopped": false}` if the change was saved already, so that
only `undo` can help. Add `"dev": true` to get the steps that were taken as `log`.

`POST /preview` takes `{"change": {...}, "from": date, "days": 1}` with any action from `add` to `more`
except `missed`. It gives the plan as it would be, `landed` (where the task goes) and `moved` (what
else changes).

## A task

```
{"title": "Physics", "kind": "task", "minutes": 120,
 "fixed": false, "date": null, "time": null, "after": null, "before": null,
 "priority": 2, "load": 2, "split": true, "max_part": null,
 "deadline_date": null, "deadline_time": null,
 "repeat": [], "repeat_until": null, "guesses": []}
```

Only `title` is needed, and Donna asks for `minutes` if they're missing. The rest default to the above.

- `kind` can be `reminder`, which needs a `time` and takes up none.
- `fixed` needs a `time`. For any other task, `time` is when you'd like it.
- `priority` and `load` go from 1 to 3. `repeat` lists days, with Monday as 0.
- `guesses` names what clef-flash wasn't sure of: `priority`, `load`.

Tasks in a plan also have `id`, `series`, `status`, `minutes_left` and `open` (a break until you're back).
