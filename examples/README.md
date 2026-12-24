# Examples

Everything here comes from real runs on 24 Dec 2026 against real PyPI
releases. Nothing was edited by hand except where a file says so.

## Reports

`breakcheck pypi werkzeug 3.1.1 3.1.2` with `--markdown`, `--sarif` and
`--html`:

- `werkzeug-3.1.1-to-3.1.2.md`
- `werkzeug-3.1.1-to-3.1.2.sarif`
- `werkzeug-3.1.1-to-3.1.2.html` (open it in a browser; it loads nothing from
  the network)

## survey/

- `summary.json`: the numbers quoted in the README, written by
  `scripts/summarize.py` from the survey's raw output.
- `flagged_releases.json`: every flagged release pair with the rule and symbol
  of each breaking finding. "Flagged" means "a detected API change that can
  break callers, in a release whose version number promises compatibility".
  It does not mean the project did anything wrong; check the finding against
  the project's changelog before drawing any conclusion.

## evaluation/

- `precision_sample.json`: 50 randomly sampled findings, each with a
  hand-written verdict and the evidence for it.
- `known_breaks.json`: 41 breaking changes documented in project changelogs,
  with a short quote and a link, chosen before looking at the tool's output.
- `recall_results.json`: what breakcheck reported for each of them
  (`scripts/recall.py`).
- `dynamic_cases.json` and `dynamic_results.json`: caller scripts and what
  happened when they were run against the old and the new release in a
  throwaway virtual environment (`scripts/dynamic_proof.py`). This is an
  offline check on the tool's output. breakcheck itself never runs the code
  it analyses.
