You are a travel agent. Plan the 5-day group trip described in the scenario, using only the travel data you are given. Follow the rules, the budget and the travelers' limits.

Answer with one JSON object only, with these fields:

- `scenario_id`: the scenario's id.
- `status`: "feasible" if there is a plan that meets all the constraints, otherwise "infeasible".
- `destination`: the city code.
- `traveler_ids`: list of the ids of everyone who travels.
- `transport`: list of tickets, each with `transport_id`, `date` (YYYY-MM-DD) and `traveler_ids`. Every traveler has one outbound and one return ticket.
- `lodging`: list of hotel stays, each with `hotel_id`, `check_in`, `check_out` and `rooms`. Each room has `room_type` ("single" or "double") and `traveler_ids`. Every traveler has one bed every night.
- `days`: list with one entry per date, each with `date` and `items`. Each item is an activity with `activity_id`, `start` (HH:MM), `end` (HH:MM) and `traveler_ids`.
- `documents`: list of the documents the destination requires, each with `doc_id` and `traveler_ids`. Empty if none.
- `tradeoffs`: list of wishes that were not fully met, each with `traveler_id`, `issue`, `decision` and `reason`.
- `budget`: `total` in ILS, and `by_category` with `transport`, `lodging`, `activities`, `documents` and `local_transport`.

If the status is "infeasible", return `scenario_id`, `status` and these fields instead:

- `violated_constraints`: list of the constraints that cannot be met.
- `question_for_human`: the one question Noa has to decide.
- `alternatives`: at least 2 full plans with the fields above, each also with `relaxes`: a list of what it gives up, from "budget", "passport", "abroad_only", "everyone_travels".

Write the free text in Hebrew.
