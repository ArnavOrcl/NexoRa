# NexoRA

NexoRA is a banking data migration prototype for fictional HBFDI Bank. It will move mock customer, account, and transaction records from legacy MySQL to Oracle Database staging, then verify balances, transaction details, and record relationships before a simulated cutover.

## Local setup

Use the project-local Python 3.12 environment at `.venv`. The first demo uses the standard library and an in-memory SQLite staging database.

Run the first demo from the project root in PowerShell:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora
```

The demo loads fictional records with foreign-key checks enabled and compares the staged records field by field. Amounts use integer paise. The staging database is discarded when the demo exits.

### Review page

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora.review
```

Open [NexoRA migration review](http://127.0.0.1:8000) and choose a scenario. The page shows the legacy amount and direction alongside the expected signed staging amount. The retry button replays the fixed missing-account demo, applies the approved retry, and shows the initial and final results together. Press Ctrl+C in PowerShell to stop the server.

The retry recommendation uses explicit Python rules and the reconciliation evidence. It offers a retry when one missing account and its dependent missing transactions explain all findings. A wrong owner stays blocked for review. The same recommendation is visible in the browser and command line.

## First demo

Load customers, accounts, and transactions in dependency order and verify the staged records. Then demonstrate a missing account that blocks cutover, an investigation that identifies the account, and a reviewer-approved retry followed by reconciliation.
