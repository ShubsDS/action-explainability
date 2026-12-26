# costs/

The append-only spending ledger that `td.cost` writes. It's committed to git, and nobody edits it
by hand. Each line is one event: `reserve`, `settle`, `release` or `reconcile`. See the `td.cost`
docstring.

The ledger is kept in parts, so that no file comes near GitHub's 100 MB limit:

- `ledger.0001.jsonl`, `ledger.0002.jsonl`, ... are closed parts, oldest first. They are never
  written again.
- `ledger.jsonl` is the part being appended to. When it reaches 20 MB (`config.LEDGER_PART_BYTES`)
  `td.cost` renames it to the next numbered part and starts a new one.

The ledger is the closed parts in order, then `ledger.jsonl`. Read it with
`td.cost.read_events()`, not by opening `ledger.jsonl` alone. Commit every file in this folder.
The first four parts were cut from the single file on 2026-12-26 by `scripts/split_ledger.py`;
together with what it left in `ledger.jsonl` they are that file byte for byte.

At the end of each milestone:

1. Run `Budget("<M>").reconcile("tinker", billed_usd)` with the Tinker billing figure, and the
   same for OpenRouter.
2. Commit the ledger (every part), and put the differences in the milestone report.

If a crash leaves reservations open, check provider billing by hand first. Then clear them with
`Budget("<M>").release_stale(rids, reason)`.
