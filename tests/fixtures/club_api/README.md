# The club API's example replies

These are the tracker gateway's own replies, not ones written here. They were
copied on 17 December 2026 (the fifth time, for contract 1.4: each tracker's IMEI in the fleet, at tracker repository commit 256f84c) from the tracker repository,
`docs/club-api-examples/`, where a test keeps them equal in shape to what the
gateway answers. The contract they illustrate is that repository's
`docs/CLUB-API.md`, version 1.4.

`tests/test_gateway_feed.py` and `tests/test_gateway_courses.py` serve them from a
fake gateway on 127.0.0.1 and drive `core/gatewayfeed.py` and
`core/gatewaycourses.py` from them, so that the client is tested against
what the other side really sends and not against what this side supposed it
would.

Do not edit them. When the contract changes, copy the whole folder again and
change this date; a test that then fails is showing a real disagreement between
the two sides.

| File | Reply to |
|---|---|
| `root.json` | `GET /club/v1/` |
| `feed.json` | `GET /club/v1/feed`, with claims tied to a race, fixes, statuses, a charger change, two track-complete notices and a course taken |
| `feed-empty.json` | `GET /club/v1/feed` with nothing new |
| `fleet.json` | `GET /club/v1/fleet` |
| `identify.json` | `POST /club/v1/units/{id}/identify` |
| `history-fixes.json` | `GET /club/v1/units/{id}/fixes`, a tracker's track between two times |
| `history-claims.json` | `GET /club/v1/claims`, claims between two times, with more to come |
| `error-unauthorized.json` | 401, any address without a good token |
| `error-epoch-changed.json` | 409, a cursor from another feed |
| `error-invalid.json` | 422, an identify request that cannot be used |
| `race-put.json` | `PUT /club/v1/races/{race_ref}/course`, a race's first document |
| `race-put-held.json` | `PUT /club/v1/races/{race_ref}/course`, a document whose start is not known (held) |
| `race-get.json` | `GET /club/v1/races/{race_ref}/course`, the document, the reply as it stands and the history |
| `race-delete.json` | `DELETE /club/v1/races/{race_ref}/course?reason=abandoned` |
| `error-race-invalid.json` | 422, a race document that cannot be used, with each problem in `fields` |
