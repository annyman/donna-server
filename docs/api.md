# The server's API

Everything is JSON at `http://localhost:4747/api`. Times are the PC's own, without a zone:
`2026-12-31T13:30`, `13:30`, `2026-12-31`. Mistakes by the client give a 4xx with
`{"error": "..."}`.

| Request | What it does |
|---|---|
| `GET /plan?from=2026-12-28&days=7` | The days, what is on now and next, tasks without a slot, what undo would take back, and sentences waiting for a model |
| `GET /now` | Only what is on now and next, for widgets |
| `GET /tasks` | What is still to be done or was on in the last day, each with its `times` and `start`. A routine is there once, unless you add `?every=1` |
| `GET /tasks/3` | One task |
| `GET /events` | A stream of server-sent `plan` events, one for each change. Fetch the plan again on each |
| `POST /do` | Make a change |
| `POST /answer` | Answer the question a change stopped at |
| `POST /form` | A task as lines to type into, read and checked as you go |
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
| `edit` | `id` or `task`, `set`: only the values to change, null to take one away. `every`: true for all repeats |
| `move` | `id`, `to`: a new start. A fixed task stays fixed, any other takes it as a wish. `every` moves the whole routine |
| `pin`, `unpin` | `id`: make it fixed where it is, or pre-emptive |
| `cancel` | `id`, `every` |
| `done` | `id` |
| `missed` | `id`, `minutes_left` if part was done |
| `more` | `id`, `minutes` |
| `resize` | `id`, `to`: a new end for a task that is in one piece |
| `break` | `title` and `minutes`, both optional. Without `minutes` it lasts until `back` |
| `back`, `undo` | |
| `waiting`, `forget` | `id` of a waiting sentence: try it again, or drop it. `waiting` alone takes the first |
| `plan` | `day` as typed, `days`, and `week`: true for the whole week around it |
| `show` | `id` or `task`. The reply has all about it in `task` |

A client passes on what the user typed, and never has to read it:

- **`task`** instead of `id`: a name, part of one, or an id as text. Empty means the task that is on now. If
  several fit, the reply is a question.
- **`fields`** instead of `tasks` or `set`: lines as typed, such as `{"title": "Gym", "length": "1h", "at": "6pm"}`.
  They are those of `/form`, and also `at` (a fixed start), `around` (a wished one), `max_part`,
  `deadline_day` and `deadline_time`.
- **`phrase`** for `move`, `more` and `break`: such as `gym fri 6pm`, `30m drawing` or `tea 20m`.
- **`left`** for `missed`: such as `30m`.
- **`otherwise`**: a sentence to read instead if any of these isn't clear.

The reply has a `status`:

- **done**: `messages` to show (each a `text`, and `detail` if it belongs under the one before), `tasks` it was about (ids), `days` that changed, and `changed`, which
  is false if it only looked something up. `others_moved` means that other tasks have new times.
  Send whatever is in `next` as well, if it isn't null: that is how saved sentences get done.
- **failed**: `messages` say why. Nothing was changed.
- **question**: nothing has changed yet. Show `question.text`, with `question.options` as buttons or,
  if that is null, a text field. Then send `/answer` its `id` and an `answer`: the option's position
  from 0, the text, or null for no answer. There can be another question after it. A question stays
  open for at least 30 minutes, unless the server restarts.

A sentence can take a while. To be able to stop it, send a `request` name of your own with `/do`, then
`{"request": "..."}` to `/stop`. It answers `{"stopped": false}` if the change was saved already, so that
only `undo` can help. Add `"dev": true` to get the steps that were taken as `log`.

`POST /preview` takes `{"change": {...}, "from": date, "days": 1}` with any action from `add` to `more`
except `missed`. It gives the plan as it would be, `landed` (where the task goes), `moved` (what else
changes), and `summary`, which says the same in a few lines. In its `days`, each block says if it is
`new`, if it `moved`, and when it `was` before.

## Days

Each day has its `hours`, `blocks`, `reminders` and `free` time, all in order. A block says if it is
`past`, `now` or `next`, which `part` of how many it is, and the minutes of each of its `rounds`, or null
if it has no breaks. `work` is the minutes of work that day.

`current` also has `minutes_left` and its `progress`: which `round` of how many `rounds`, the `sizes` of
them and the minutes `done` in each, and `rest_left` if you're in a short break. `next` has
`minutes_until`.

## Forms

`POST /form` takes the `form` so far (nothing for a new task), an `id` and `every` if it is for a task
there already, and `fields` that were typed since. `also` can list other new tasks to be saved with it.
Nothing is saved. It returns:

- `form`: to send back next time, or to save as one of the `tasks` of `add` or the `set` of `edit`.
- `lines`: each with a `name`, the `text` to show, and a `hint` about what can be typed.
- `problems`: by line, why it couldn't be read. Such a line keeps its old value.
- `missing`: the `name` of the next line that has to be filled in and a `text` to ask for it, or null.
- `status` and `summary`: what saving would lead to, where the task would go and what would move.
- `plan`: the plan as it would be, if you send `days` and maybe `from`.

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

Tasks in a plan also have `id`, `series`, `status`, `minutes_left`, `open` (a break until you're back),
`type` (`fixed`, `pre-emptive` or `reminder`) and `repeats` (such as `every Mon, Wed`).
