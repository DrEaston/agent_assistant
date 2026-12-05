# Notifications, and recovery check-ins

Curtis (Dec 3, 2026): Dieter should ask how he's recovering, conversationally, right after a big effort (speed or
threshold) and otherwise every couple of days, not after every run. He wants it as a card, inside a small
notifications section that tells him whenever something needs him (recovery, the scheduler, a change ready to
merge), and as push notifications on his phone.

## Intake

Two parts:

- **Notifications: shared storage in `core/notify/`**, with one small page (`/notifications`). Any app posts to it;
  Today and the page show it; push sends it to his phone.
- **Recovery check-ins: Trainer** (`apps/trainer/`), which posts a notification when one is due.

## What he sees

- **"For you" at the top of Today**: everything waiting on him, newest first, one line each, tap to act. It replaces
  the scattered prompts Today has now (reports to check, Logbook proposals, pictures waiting, "Which shoes?").
- **A count on the Dieter tile/header** on every page when something is waiting.
- **`/notifications`**: the same list, plus what he finished or dismissed recently. Each item: Done (by doing it),
  or Dismiss.
- **Push to his phone** for the ones that are about now (a recovery check-in, a change ready to merge, a scheduler
  item due today), not for the counts. Quiet hours by default 9 pm to 7 am; the push waits until morning.

## What it's made of

`core/notify/store.py`, additive tables:

- `dieter_notifications`: user_id, app, kind, title, body, url, created_at, due_at (shown from then), push (yes/no),
  pushed_at, done_at, dismissed_at, and a `key` so the same thing is never posted twice (e.g. `recovery:21209969558`).
- `dieter_push_subscriptions`: one row per phone or browser he turned push on for.

`post(user_id, app, kind, title, url, key, push=False, due_at=None, body="")`, `done(key)`, `waiting(user_id)`. The
things Today counts now (reports, Logbook, Media) are read live by small adapters, so nothing gets out of sync.

## Push to his phone

Standard web push: free, no app store. Dieter becomes installable (a web app manifest and a service worker), and a
"Turn on notifications" button on `/notifications` subscribes that device. On an iPhone, push only works once Dieter
is added to the Home Screen (iOS 16.4 and later), and opened from there. Keys: a VAPID key pair in Secret Manager
(`dieter-push-key`, like the memory key), and `pywebpush` to send.

## A clock

Some notifications are about time, not about something happening: "it's been a couple of days, how are you
feeling?", or a scheduler item due today. A Cloud Scheduler job calls a signed internal endpoint
(`/internal/notify/tick`) every hour; it posts whatever is due and sends pushes outside quiet hours. (Cloud Scheduler:
3 jobs a month are free.)

## Recovery check-ins (Trainer)

- **A big effort**: a run with reps (200 m or longer), a tempo, or a race, or 150+ speed points. Strides alone don't
  count. From his runs: last night's 8 × 1K at threshold scored 191; the 200s and the turkey trot 230 to 305; stride
  days 10 to 105.
- **When one's due**: as soon as a big effort is read (Strava's webhook brings it in minutes): "How are you
  recovering from last night's 8 × 1K?" with a push. Otherwise, every 2 days since his last check-in, if he's run
  since. At most one waiting at a time; a newer one replaces an unanswered older one.
- **Answering is a chat.** Tapping the card opens Ask Dieter with Dieter's question already asked. He answers in his
  own words; Dieter can ask one follow-up ("anything sore?"). Saved as a recovery check-in: his words, the runs it
  follows, when, and Dieter's short read of it (fresh / a bit tired / sore / hurting, plus where it hurts if he
  says). Trainer's run and week pages show it; the memory pass may also learn from it.
- **Dismiss** skips that one; the next comes after 2 more days or the next big effort.

## The after-run check-in goes

Trainer stops asking after every run (shoes, how it felt 1-10, a note). Shoes come from Strava instead: the shoe he
picked in Strava is matched to his Dieter shoe by name (a new one is added), so mileage still counts. The old
answers stay where they are.

## "Ready to merge"

When Claude Code opens a change and its tests pass, it posts a notification through the connector (a new
`studio_ready_to_merge` tool: what changes, the pull request link), with a push. It's done when the pull request is
merged.

## Steps (each its own pull request)

1. `core/notify`: the store, "For you" on Today, the count, `/notifications`. Today's existing prompts move in.
2. Recovery check-ins in Trainer, posting to it; the after-run check-in goes; shoes from Strava.
3. Push: installable Dieter, the service worker, "Turn on notifications", quiet hours.
4. The clock: Cloud Scheduler every hour (time-based check-ins, scheduler items due today).
5. "Ready to merge" from Claude Code.

## Decisions (Curtis, Dec 3)

- Android (Chrome): push works from the browser; installing Dieter to the home screen is optional.
- Yes to the push key and the hourly Cloud Scheduler job.
- Quiet hours 9 pm to 7 am.
- The after-run check-in goes entirely; shoes come from Strava.
