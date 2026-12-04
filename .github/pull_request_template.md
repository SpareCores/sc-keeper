# Summary

<!-- In your own words: what this PR changes, and what the reviewer should focus on. -->

# Details

<!-- Optional: a longer description, e.g. an AI-generated overview. Mark AI-generated text, e.g. "From AI:". -->

# Checks

<!--
Tick only what was done. Leave a check that starts with "If …" unticked when its
condition doesn't hold. Explain any other unticked check in the description.
The AI review and reading checks can't be skipped: without them, the PR isn't ready for review.
-->

AI review:

- [ ] If an AI session implemented the change: ran an AI review in that session
- [ ] Ran an AI review in a fresh session or a subagent, without the implementing session's context
- [ ] Read every changed line myself

Manual testing:

- [ ] If an endpoint was added or changed: ran the API locally, called the endpoint with `curl` (also with edge-case parameters), and inspected the response
- [ ] If user-visible docs changed (e.g. endpoint or parameter descriptions, enum values, response models): checked how they render in ReDoc (`/redoc`)
- [ ] If queries or the database setup at startup changed: ran the full test suite with `tox` and checked the slowest tests in its `--durations` output, and the response times of the affected endpoints with `curl -w '%{time_total}\n'` (e.g. under 1 second for search and detail endpoints, even with heavy filters and joins)
- [ ] If `docker/` changed: built the image locally

Tests:

- [ ] If the change fixes a bug or adds a feature: added or updated tests in `tests/`

Documentation:

- [ ] If API users notice the change: updated `CHANGELOG.md` following `.agents/changelog.md`
- [ ] If response fields or models changed: documented them with descriptions and examples (`src/sc_keeper/references.py`, examples in `src/sc_keeper/api.py`)
- [ ] If the change adds an endpoint or feature that changes how the API is used: reflected it in the API description (`src/sc_keeper/api_description.md`), and in `docs/examples.md` if the examples are affected
- [ ] If the setup, environment variables or conventions changed: updated `README.md` and `AGENTS.md`
