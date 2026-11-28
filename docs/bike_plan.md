# Rides in Trainer

The bike is mainly cross-training for Curtis's running (a sub-16 5K), with occasional stretches where he works on
bike speed (Nov 28, 2026). Intake: part of Trainer, not a new app.

## What he rides

- **Zwift** (VirtualRide): structured sessions (Foundation, Tempo, Threshold Development, ...), about an hour, with
  power, cadence and heart rate. Zwift syncs to COROS (linked Nov 28, 2026) and to Strava; Dieter keeps one copy
  (coros.already_logged / strava.Sync._in_log_from_coros).
- **Outdoor rides** around Chandler on his COROS watch: about 20-23 miles at 15-17 mph, heart rate, no power meter.

Today Trainer stores rides and counts them in the Overview's fitness / fatigue / form (heart-rate load, the same
TRIMP as runs), but has no page for a ride and doesn't keep a ride's second-by-second data.

## Steps

1. **Keep each ride's data.** COROS rides already arrive as FIT files with power and cadence (fit.py). Keep a ride's
   series like a run's (time, speed, distance, heart rate, power, cadence, route), in its own table so run speed
   analysis is untouched.
2. **A ride page**, like the run page: distance, time, average speed, heart rate. Outdoor: the route coloured by
   speed. Zwift: a power graph instead of a map (the virtual route means nothing), with the workout's intervals
   picked out (laps or steady stretches) and their average power; time in heart-rate zones for both. The Screenshot
   card works for rides too.
3. **Cross-training in the week.** The Overview and This week show run load and ride load side by side, and ride
   hours as aerobic work that doesn't pound the legs. The running speed limit stays runs only.
4. **Bike fitness from power, for bike-speed stretches.** From Zwift power bests: a bike threshold (critical power,
   the same model as running's critical speed) and its trend, shown when he's riding with power regularly.
5. **Rides in the plan.** Zwift sessions on the usual week, ticked off when they arrive.

## Data rules

Rides from COROS (watch and Zwift-through-COROS) are his own data. A ride that only reached Dieter through Strava
follows Strava's terms: shown to him only, not used to train models.
