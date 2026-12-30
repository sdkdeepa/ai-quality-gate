# Trial on a real project: Click

The [benchmark](../README.md#measured-results) uses problems chosen by hand. This trial runs the
gate on the real history of [Click](https://github.com/pallets/click), to see what it reports
when nobody has planted anything.

## Setup

- 50 consecutive changes on Click's `main` (first-parent history), `240603f2` to `fb0a8e1a`,
  starting from an approved baseline at `679a7a0e`
- `aqg` 1.0.0, pytest 9.0.2, Python 3.13, macOS
- Default policy, with no `required` tests
- Each change was compared with the one before it: the baseline was approved again after each run

## Results

| | Changes |
|---|---:|
| pytest failed | 0 of 50 |
| Gate decision BLOCK | 0 of 50 |
| Gate decision WARN | 50 of 50 |
| WARN only because of the usual skipped tests | 38 of 50 |
| **Gate also reported removed tests** | **12 of 50** |

For those 12, the test function names in Click's code were compared before and after the change:

| Change | Checks reported removed | Test function names gone |
|---|---:|---:|
| `7925a341` Merge stable into main | 148 | 0 |
| `8a4ce842` Validate `style()` color arguments | 35 | 0 |
| `398f9154` Parametrize deprecation tests and check targets | 9 | 2 |
| `6aabf099` Stable | 46 | 1 |
| `3cbaa76b` Merge stable into main | 4 | 1 |
| `dd149eb3` Merge stable into main | 70 | 0 |
| `fdb65f48` Add `context_settings` parameter to `CliRunner.invoke` | 4 | 0 |
| `a46a95c7` Help pages no longer break a line within a hyphenated word | 9 | 2 |
| `4f776f28` Parser rewrite 2 | 23 | 5 |
| `656c391b` Remove deprecations 9.0 | 22 | 6 |
| `5e7fe86f` Parser rewrite followup | 7 | 0 |
| `fb0a8e1a` Organize tests 1 | 1,253 | 0 |

- **In 6 changes, test functions were gone.** Some of these may be renames or rewrites, because
  similarly named tests were added in the same change.
- **In 6 changes, no test function name was gone.** The tests had moved or their parameters had
  changed. For example, `fb0a8e1a` reorganized the test files: the total stayed at 2,725 checks,
  but 1,253 were reported as removed.

## One example

`656c391b` removed `Parameter.human_readable_name` together with its two tests. pytest stayed
green, and the gate's report listed all five test cases by name. Three changes later, `5e7fe86f`
restored the feature and both tests.

The removal was planned, so this isn't a bug the gate caught. It shows the signal a reviewer gets:
which tests are gone, by name, at the moment it happens.

![pytest passes and the gate lists the removed tests by name](images/click-trial.png)

## What this shows, and what it doesn't

- The gate reports removed tests that a green pytest run says nothing about.
- It found no bugs in these 50 changes. Click is a well-maintained project, and the changes had
  already been reviewed and merged.
- It isn't a catch rate. That would need a list of every real problem in these changes.
- Weakened assertions weren't tested here, and the gate can't see them.
- It is one project, on one machine.

## What to improve

1. **Repeated warnings.** The usual skipped tests (26, then 27 in the last two changes) made all 50 runs a
   WARN. The gate should be able to warn only about newly skipped tests.
2. **Moved tests.** A test that moves to another file is reported as removed. The gate should
   recognize the move.

## Run it yourself

In a clone of Click, with Click, pytest 9.0.2 and `aqg` installed, and this `quality-gate.yml`:

```yaml
version: 1
project: click-trial
inputs:
  - {type: junit, path: results.xml, suite: click}
```

Approve the starting point:

```bash
git checkout 679a7a0e
pytest -q --junitxml=results.xml; aqg check
aqg baseline approve --report aqg-report/report.json --approved-by "<your name>" \
  --output baseline.json --allow-warn
printf 'baseline:\n  path: baseline.json\n' >> quality-gate.yml
```

Then check the 50 changes in order:

```bash
mkdir -p trial-reports
for c in $(git rev-list --first-parent --reverse 679a7a0e..fb0a8e1a); do
  git checkout -q $c
  echo "=== $(git log -1 --format='%h %s')"
  rm -f results.xml
  pytest -q --junitxml=results.xml | tail -1
  aqg check; code=$?
  cp aqg-report/summary.md trial-reports/$c.md
  [ $code -eq 0 ] && aqg baseline approve --report aqg-report/report.json \
    --approved-by "<your name>" --allow-warn
done 2>&1 | tee trial-results.txt
```
