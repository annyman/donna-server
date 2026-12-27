# Donna: the agreed rules

Donna works like a CPU scheduler where you are the CPU. Fixed events are reserved time. Tasks without
a start time wait in a pool, and Donna arranges the pool through the day.

## Two kinds of task

- **Fixed:** you gave an exact start, such as "at 1". Donna never moves or splits it.
- **Pre-emptive:** everything else, including "after 1". Donna can move and split it. If you say "in
  one go", it can move but isn't split.
- **"At 1:30, but movable"** is pre-emptive. It gets 1:30 if it can, else later that day, else
  earlier. A repeat goes at that time or later.
- Only you can turn one into the other. If two fixed tasks clash, Donna asks which one becomes
  pre-emptive, or which to drop.

## Adding

- A task needs a duration and a reminder needs a time. Donna asks if they are missing, and adds
  nothing if you don't answer. Other guesses are marked with `?`.
- One sentence can hold many tasks. It is one change, with one timetable and one undo.
- A task joins today's pool, or the next day's once the available hours are over.

## Never broken

- Fixed events stay where they are, and nothing overlaps.
- Pool tasks stay inside the available hours. An event you give a time may sit outside them.
- Unsplittable tasks are done in one go, unless you interrupt them yourself.
- Every unfinished minute is on the timetable or listed as having no slot.

## Order in the pool

1. **Urgent** tasks, which cut into a splittable task under way.
2. **What you were doing** when something interrupted it.
3. **Deadlines**, nearest first. "By Friday" means the end of Friday's available hours.
4. **Priority.** Equal tasks take turns within a day.

A task pushed back counts as one priority level higher for every 2 days without progress, up to
High, so nothing waits for ever.

## Rounds and parts

- **Rounds:** 20 minutes of work, then 5 minutes off. Breaks come on top of the work you asked for.
  Fixed events and unsplittable tasks have no breaks inside.
- **Parts:** at most 2 hours of work, or the maximum you give for a task, and at least 40 minutes. A
  task shorter than two such parts isn't split.
- **Between tasks or parts:** 15 minutes, or 30 between two demanding tasks. The 30 is given up only
  to meet a limit.

## When it doesn't fit

- What doesn't fit overflows to the next day: lowest priority first, then the one added last. A
  splittable task can do a part on each day. "After 1 pm" still holds on the next day.
- If you named the day, or gave a deadline, Donna asks instead.
- A routine without a time is skipped on a full day, so it never piles up.
- A fixed task you turn pre-emptive in a clash moves later that day, else earlier that day, else to the next.

## Changes during the day

- **Clearing** cancels everything that starts in the time you name, as one change. It drops a long
  task's parts in that time, and keeps its other parts. If any words are unclear, nothing is cleared.
- After every change the whole pool is arranged again from nothing. Only the task under way and what
  starts within 30 minutes stay.
- **A meal or break** pauses the task under way and moves the rest back. Without a length, everything
  waits until you say you're back. It never moves an event.
- **Lost time:** pool work planned since then goes back in the pool. What you reported as done stays.
- **Early or late:** the rest moves up or back.
- **Running out of day:** work overflows, unless you say you can work later.
- **Done** is assumed once the time has passed, unless you say otherwise.
- **Missed** tasks go back in the pool. A missed fixed task stays missed unless you want it back. After three misses, Donna asks whether to shrink, split or
  drop it. A missed repeat is skipped.
- **Repeats:** daily and weekly, kept on the calendar four weeks ahead. Looking further ahead shows
  where they would go.

## Later

Prediction, reminder alerts, and the graphical interface.
