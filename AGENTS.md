# MKTrace / MKCal Codex Rules

## Scope

This repository is a sanitized source snapshot for MKTrace and the simulator-only
MKCal vertical slice. Preserve existing behavior and make the smallest compatible
change needed for the user's request.

## Safety

- Use fake/simulator instruments for development and automated tests.
- Do not connect to or mutate a real VNA, E-Cal, VISA, SCPI endpoint, or network
  discovery target without a new explicit user instruction for that exact action.
- Do not add customer/company measurement data, credentials, API keys, hardware
  validation captures, local settings, or CalSet contents to Git.
- Never overwrite, rename, move, or delete a user's original Trace file.
- Treat `validation_data/` as public synthetic test fixtures only.

## Verification

Run focused tests first, then the complete safe suite:

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s tests
```

Before reporting completion, run an in-memory compile/import check and inspect
`git diff` plus `git status`.
