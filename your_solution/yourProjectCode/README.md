# yourProjectCode

Python 3.10+, standard library only (no installs).

| File | What it does |
|---|---|
| `trip_parser.py` | Turns an agent's raw reply into a `trip_plan` shaped like `example_trip_plan.json`. It pulls the JSON out of prose or code fences, renames alias keys, pads times, expands "all", and orders keys and days. It fixes **format only, never content**, and logs every fix. It also checks the plan against `trip_plan.schema.json`. |
| `render_plan.py` | Renders a plan (and optionally its trace) as one HTML page: checks, travelers vs. caps, budget, tickets, rooms, a per-traveler daily timeline with problems flagged, tradeoffs, and alternatives for infeasible plans. The checks come from the official `validate.py`, imported read-only. |
| `stage1_single_agent.py` | Stage 1: one text-only call to Claude per scenario (no tools, skills or connections). Saves the raw reply, checks and view under `runs/stage1/`. Prompts are in `prompts/`. Needs the `claude` CLI, signed in. |
| `place_limits.py` | Stage 3: runs the `place_limits` agent alone and checks its answer against the data. Holds its two tools (`place_windows`, `proposal_facts`). The prompt is read from `../stage3-agents/place_limits/agent.md`. Extra inputs are in `agent_inputs/`, runs in `runs/stage3/`. |
| `run_team.py` | Stage 4: the travel agent's workflow. Runs the team on a scenario and writes `../outputs/`. Also takes Noa's decisions. |
| `team_agents.py` | One function per agent: builds its message, calls the model, and keeps only vetoes the data proves. Prompts are read from the `agent.md` files and `travel-agent.md`. |
| `team_tools.py` | The agents' tools: facts, costs, the final audit and the alternatives. No model calls, and no use of the official validator. |
| `terminal.py` | Prints Hebrew in the right order in terminals that draw it reversed, and shows live progress. `HEBREW_TERMINAL=plain` turns the reordering off. Files are never affected. |
| `check_outputs.py` | Runs the official validator (unchanged) and prints its Hebrew readably. |
| `test_agents_live.py` | Stage 3: runs `vacation_timeframe`, `people_limits` or `planner` alone and checks the answer. |
| `samples/` | `messy_reply_s0.txt` (a sloppy reply that normalizes into the example) and `flawed_reply_s0.txt` (typical single-agent mistakes), each with its rendered `.html`. |

## How to run

```bash
cd your_solution/yourProjectCode
python stage1_single_agent.py s2 s3                                              # stage 1, Haiku 5.5
python place_limits.py                                                          # stage 3, place_limits test
python run_team.py                                                              # stage 4, s1 to s4, writes ../outputs/
python run_team.py --planner sonnet                                             # faster: the planner uses Sonnet too
python run_team.py s4 --ask                                                     # ask Noa when the team stops, then finish the chosen plan
python check_outputs.py                                                         # official check of ../outputs/
python trip_parser.py reply.txt --scenario s2 -o ../outputs/trip_plan_s2.json   # normalize + schema check
python render_plan.py reply.txt --scenario s2 --trace ../outputs/trace_s2.json -o s2.html   # visual view
python -m unittest discover -s tests                                             # tests
```

`--scenario` takes `s1`–`s4`, `s0` (the example scenario) or a path.
