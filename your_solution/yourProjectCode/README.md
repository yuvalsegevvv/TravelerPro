# yourProjectCode

## איך מריצים
1. צריך Python 3.10 ומעלה, ו-Claude Code מחובר לחשבון. במקום Claude Code אפשר מפתח API: `python -m pip install -r requirements.txt`, מעתיקים את `.env.example` ל-`.env` וכותבים בו את המפתח.
2. `python run_team.py` מריץ את ארבעת התרחישים ושומר ב-`../outputs/`. עם מפתח API מוסיפים `--via api`.
3. `python run_team.py s4 --ask` שואל מי הלקוח ואיך להריץ, פותח את החלופות בדפדפן וממשיך לפי הבחירה.
4. `python check_outputs.py` מריץ את הבודק הרשמי.

Python 3.10+. With Claude Code nothing needs installing. With an API key: `python -m pip install -r requirements.txt`.

| File | What it does |
|---|---|
| `trip_parser.py` | Turns an agent's raw reply into a `trip_plan` shaped like `example_trip_plan.json`. It pulls the JSON out of prose or code fences, renames alias keys, pads times, expands "all", and orders keys and days. It fixes **format only, never content**, and logs every fix. It also checks the plan against `trip_plan.schema.json`. |
| `render_plan.py` | Renders a plan (and optionally its trace) as one HTML page: checks, travelers vs. caps, budget, tickets, rooms, a per-traveler daily timeline with problems flagged, tradeoffs, and alternatives for infeasible plans. The checks come from the official `validate.py`, imported read-only. |
| `stage1_single_agent.py` | Stage 1: one text-only call to Claude per scenario (no tools, skills or connections). Saves the raw reply, checks and view under `runs/stage1/`. Prompts are in `prompts/`. Takes `--via` too. |
| `place_limits.py` | Stage 3: runs the `place_limits` agent alone and checks its answer against the data. Holds its two tools (`place_windows`, `proposal_facts`). The prompt is read from `../stage3-agents/place_limits/agent.md`. Extra inputs are in `agent_inputs/`, runs in `runs/stage3/`. |
| `run_team.py` | Stage 4: the travel agent's workflow. Runs the team on a scenario and writes `../outputs/`. Saves a visual page (`.html`) next to every plan in `runs/stage4/`. Also takes the client's decisions, and who the client is (`--client`). |
| `claude_calls.py` | The only file that calls Claude: through Claude Code, or through the API with a key (`--via`). |
| `team_agents.py` | One function per agent: builds its message, calls the model, and keeps only vetoes the data proves. Prompts are read from the `agent.md` files and `travel-agent.md`. |
| `team_tools.py` | The agents' tools: facts, costs, the final audit and the alternatives. No model calls, and no use of the official validator. |
| `terminal.py` | Prints Hebrew in the right order in terminals that draw it reversed, and shows live progress. `HEBREW_TERMINAL=plain` turns the reordering off. Files are never affected. |
| `check_outputs.py` | Runs the official validator (unchanged) and prints its Hebrew readably. |
| `test_agents_live.py` | Stage 3: runs `vacation_timeframe`, `people_limits` or `planner` alone and checks the answer. |
| `samples/` | `messy_reply_s0.txt` (a sloppy reply that normalizes into the example) and `flawed_reply_s0.txt` (typical single-agent mistakes), each with its rendered `.html`. |

## All the commands

```bash
cd your_solution/yourProjectCode
python stage1_single_agent.py s2 s3                                              # stage 1, Haiku 5.5
python place_limits.py                                                          # stage 3, place_limits test
python run_team.py                                                              # stage 4, s1 to s4, writes ../outputs/
python run_team.py --planner sonnet                                             # faster: the planner uses Sonnet too
python run_team.py s4 --ask                                                     # interactive: asks who the client is and how to call Claude, then lets the client choose
python run_team.py s4 --client dana                                             # the client is a traveler, or any other name
python run_team.py --via api                                                    # call Claude with an API key
python check_outputs.py                                                         # official check of ../outputs/
python trip_parser.py reply.txt --scenario s2 -o ../outputs/trip_plan_s2.json   # normalize + schema check
python render_plan.py reply.txt --scenario s2 --trace ../outputs/trace_s2.json -o s2.html   # visual view
python -m unittest discover -s tests                                             # tests
```

**Client.** The scenarios name Noa as the organiser. `--client` replaces them as the one who is asked and decides. It takes a
traveler (id or name) or the name of someone who does not travel, and it does not change who travels. A run with another client is
saved only in `runs/stage4/`, so `../outputs/` keeps answering the original scenarios.

**Visual page.** Every run prints where its page is. With `--ask` the options open in the browser before the question, and the final
plan opens at the end. `--no-open` turns that off.

**Claude Code or API key.** `--via claude-code` uses your Claude Code login. `--via api` uses a key from `ANTHROPIC_API_KEY`, or from
`.env` in this folder (copy `.env.example`), and is billed to that key. Without `--via`: Claude Code if installed, otherwise the API.

`--scenario` takes `s1`–`s4`, `s0` (the example scenario) or a path.
