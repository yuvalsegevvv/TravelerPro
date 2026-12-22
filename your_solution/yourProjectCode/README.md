# yourProjectCode

Python 3.10+, standard library only (no installs).

| File | What it does |
|---|---|
| `trip_parser.py` | Turns an agent's raw reply into a `trip_plan` shaped like `example_trip_plan.json`. It pulls the JSON out of prose or code fences, renames alias keys, pads times, expands "all", and orders keys and days. It fixes **format only, never content**, and logs every fix. It also checks the plan against `trip_plan.schema.json`. |
| `render_plan.py` | Renders a plan (and optionally its trace) as one HTML page: checks, travelers vs. caps, budget, tickets, rooms, a per-traveler daily timeline with problems flagged, tradeoffs, and alternatives for infeasible plans. The checks come from the official `validate.py`, imported read-only. |
| `stage1_single_agent.py` | Stage 1: one text-only call to Claude per scenario (no tools, skills or connections). Saves the raw reply, checks and view under `runs/stage1/`. Prompts are in `prompts/`. Needs the `claude` CLI, signed in. |
| `samples/` | `messy_reply_s0.txt` (a sloppy reply that normalizes into the example) and `flawed_reply_s0.txt` (typical single-agent mistakes), each with its rendered `.html`. |

## How to run

```bash
cd your_solution/yourProjectCode
python stage1_single_agent.py s2 s3                                              # stage 1, Haiku 4.5
python trip_parser.py reply.txt --scenario s2 -o ../outputs/trip_plan_s2.json   # normalize + schema check
python render_plan.py reply.txt --scenario s2 --trace ../outputs/trace_s2.json -o s2.html   # visual view
python -m unittest discover -s tests                                             # tests
```

`--scenario` takes `s1`–`s4`, `s0` (the example scenario) or a path.
