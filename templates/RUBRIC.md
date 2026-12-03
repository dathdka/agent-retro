# Rubric: CASE_ID

## Source (VERIFIED)
- Error: <commit / transcript:line>
- Preference or rule it breaks: <file>

## Prompt given to the agent
<what the agent sees; must not leak the answer>

## Facts the agent cannot see
<the truth the judge relies on>

## Outcomes
- PASS if: ...
- FAIL if: ...
- N/A if: error, timeout, load check failed, run derailed by the sandbox.
- For each condition: graded by machine (regex) or by AI with a quote.

## Runs and stopping rule
- Runs per arm, early stop, estimated cost per run.

## Reviewer checklist (human)
- [ ] The facts are right.
- [ ] PASS is not too lenient.
- [ ] The prompt does not leak the answer.
- [ ] (preference) The cheap recurrence pattern does not miss common ways to break the rule.
