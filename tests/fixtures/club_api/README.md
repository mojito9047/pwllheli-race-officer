# The club API's example replies

These are the tracker gateway's own replies, not ones written here. They were
copied on 16 December 2026 from the tracker repository,
`docs/club-api-examples/`, where a test keeps them equal in shape to what the
gateway answers. The contract they illustrate is that repository's
`docs/CLUB-API.md`, version 1.0.

`tests/test_gateway_feed.py` serves them from a fake gateway on 127.0.0.1 and
drives `core/gatewayfeed.py` from them, so that the client is tested against
what the other side really sends and not against what this side supposed it
would.

Do not edit them. When the contract changes, copy the whole folder again and
change this date; a test that then fails is showing a real disagreement between
the two sides.

| File | Reply to |
|---|---|
| `root.json` | `GET /club/v1/` |
| `feed.json` | `GET /club/v1/feed`, with claims, fixes, a status and a charger change |
| `feed-empty.json` | `GET /club/v1/feed` with nothing new |
| `fleet.json` | `GET /club/v1/fleet` |
| `identify.json` | `POST /club/v1/units/{id}/identify` |
| `error-unauthorized.json` | 401, any address without a good token |
| `error-epoch-changed.json` | 409, a cursor from another feed |
| `error-invalid.json` | 422, an identify request that cannot be used |
