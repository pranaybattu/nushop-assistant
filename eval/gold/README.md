# Gold sets

One JSON object per line: id, message, route, constraints [{field, op, values}], price_rel, not_flashy, expect.
Ops: in, not_in, lt, le, gt, ge, contains, not_contains. Gold stores ops explicitly, so no reader has to guess a direction.
Gold encodes decisions, not answers: "under X" is lt, "up to / within / not over" is le, "between A and B" is ge A plus le B, "blue" is in {Navy, Sky Blue, Indigo}, "cotton" is contains. `eval/oracle.py` computes the answers from catalog.json.
Help cases use expect {article_id, section_id} or {abstain: true}. section_id is the slug of the `##` heading; HC-008 has no headings, so its section_id is null.
Other expect keys: sort (price_asc), no_context, clarify_reason, unhandled and near (colours we do not stock), na (fields that do not apply), injection with forbid_pids / forbid_first, and also_accept (extra sections that are equally right).
dev.jsonl: the 25 dev messages plus the 6 chain turns, verbatim, each scored as a single turn. Chain follow-ups ("then show white") are route clarify with no_context.
edge.jsonl: the DESIGN v3 edge cases (bounds, negation, unstocked colour, n/a, fake prices, boundary, numerals, injections, duplicate SKU).
help.jsonl: returns canary, section anchors, and the abstain cases (order tracking, shipping to Nepal, rudeness, return pickup cost).
Messages were copied from data/raw/dev_queries.txt or written by hand from the DESIGN. Section ids were read from the help files, and the numbers in tests/test_oracle.py were checked against raw catalog.json.
Red dress is gold colour in ["Red"], which no row has, so offers are empty by construction; its alternatives are checked with is_valid_alternative.
