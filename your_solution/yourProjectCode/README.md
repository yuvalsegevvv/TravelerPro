# yourProjectCode

## איך מריצים
1. צריך Python 3.10 ומעלה, ו-Claude Code מחובר לחשבון. כל הפקודות רצות מהתיקייה הזאת.
2. אין Claude Code? מתקינים עם `python -m pip install -r requirements.txt`, מעתיקים את `.env.example` ל-`.env`, כותבים בו מפתח API, ומוסיפים `--via api` לכל הרצה.
3. מתכננים את ארבעת התרחישים: `python run_team.py`. התוכניות נשמרות ב-`../outputs/`.
4. אם אין תוכנית שעומדת בכל הדרישות (למשל ב-`python run_team.py s4`), מופיעה בסוף ההרצה שאלה ללקוח. מקלידים את מספר החלופה, והתכנון ממשיך ממנה.
5. בודקים את התוכניות בבודק הרשמי: `python check_outputs.py`.

## Options of `run_team.py`

`python run_team.py [scenarios] [options]`. Scenarios are `s1`, `s2`, `s3`, `s4`. With none, all four run.

**How to run**

| Option | What it does |
|---|---|
| `--ask` | Adds questions at the start: who the client is and how to reach Claude. Also opens the page of every plan. Not needed for the human in the loop. |
| `--no-ask` | Never stops to ask the client. |
| `--client NAME` | Who ordered the trip and decides: a traveler (`dana`) or any other name. Default: Noa. It does not change who travels. |
| `--via claude-code` or `--via api` | Use your Claude Code login, or an API key. Default: Claude Code if installed, otherwise the API. |
| `--planner sonnet` | Faster planning at a higher cost. Default: `haiku`. |
| `--no-open` | Do not open the visual pages in the browser. |

**Human in the loop**

This is automatic and needs no option. When no plan fits every rule (`s4`), the run ends with a question to the client and numbered
alternatives, which also open in the browser. The client types a number, and the team improves that plan, checks it again and shows
the final one. `0` cancels. The final plan is saved in the run's folder as `final_plan_s4.json` and `.html`.

It needs someone to answer, so it works in a terminal and in PyCharm's Run window. In a script, the run ends without asking.

**What the client agrees to change**

To decide in advance instead of answering the question:

| Option | What it does | Example |
|---|---|---|
| `--destination CODE` | Insist on Eilat (`ETH`), Athens (`ATH`) or London (`LON`) | `--destination LON` |
| `--budget AMOUNT` | Set a new group budget, in ILS | `--budget 23000` |
| `--domestic-ok` | Give up "abroad only" | `--domestic-ok` |
| `--without NAME` | Plan without this traveler | `--without yael` |
| `--passport-renewed NAME` | Assume this traveler renews their passport | `--passport-renewed yael` |
| `--allow NAME:ITEM` | Accept one place despite this traveler's steps, diet or quiet limit | `--allow dana:A-ETH-03` |

Options can be combined: `python run_team.py s4 --destination LON --budget 23000`. In this table, travelers are `noa`, `dana`, `itai`, `ran` or `yael`, and item codes are in the visual page of a plan.

**Where results are saved**
- Every run gets its own folder in `runs/stage4/`, with the plan, a visual page (`.html`) and every model call.
- `../outputs/` is updated only when the client is the original one and nothing was changed, because it must answer the original scenarios.

## Files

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

## Other commands

| Command | What it does |
|---|---|
| `python stage1_single_agent.py s2 s3` | Stage 1: the single agent on two scenarios |
| `python place_limits.py` | Stage 3: test the `place_limits` agent alone |
| `python test_agents_live.py planner` | Stage 3: test `planner`, `people_limits` or `vacation_timeframe` alone |
| `python -m unittest discover -s tests` | Offline tests, no calls to Claude |
| `python trip_parser.py reply.txt --scenario s2 -o plan.json` | Turn a raw reply into a plan file |
| `python render_plan.py plan.json --scenario s2 -o plan.html` | Make the visual page of a plan file |

The first three call Claude, and take `--via` too.
