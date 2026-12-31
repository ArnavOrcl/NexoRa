# NexoRA

NexoRA is a banking data migration prototype for fictional HBFDI Bank. It checks that customer records, account balances, and transaction history retain their meaning when they move to a new database. The planned integration uses legacy MySQL as the source and Oracle Database for staging. The current demo uses fictional Python records and an in-memory SQLite staging database, with a simulated cutover decision.

## Why the migration needs reconciliation

A withdrawal may appear in the legacy system as `300` rupees with a separate `DEBIT` label. The demo combines those two fields into `-30000` paise. It preserves the transaction ID and the linked account ID. A payment can also be attached to the wrong account or an account to the wrong customer while overall totals still match. NexoRA compares individual staged records and their relationships with the expected values.

![Banking migration examples covering transaction direction, money units, account types, date formats, and load order](assets/problem.png)

The diagram illustrates several conversion problems. The current demo implements the amount and direction conversion. Account-type and date conversions are planned.

## Migration workflow

The demo loads customers, accounts, and transactions in dependency order. Reconciliation blocks the simulated cutover when a required check fails. If staging is missing account `A001` and its transaction `T001`, the reviewer can approve a targeted retry. It restores the account first, then the transaction, and runs reconciliation again. A wrong account owner remains blocked for review.

![Migration workflow from source inspection to staging, reconciliation, and approved recovery](assets/workflow-diagram.png)

The workflow diagram shows the intended MySQL-to-Oracle process. The local demo exercises loading, reconciliation, and the recovery branch with SQLite.

## Architecture

The HTML review page and the command line use the same Python workflow. When enabled, the recovery agent asks a local Ollama model to choose which evidence to inspect. Its tools return reconciliation discrepancies, submitted account IDs, and source account relationships. It can make up to three read-only calls and must cite the returned evidence. Python determines whether a retry is eligible, and a reviewer approves it before execution.

![NexoRA architecture showing the review dashboard, agent workflow, model, and database tools](assets/archite.png)

| Layer | Technology |
|---|---|
| Demo application | Python 3.12 and the standard library |
| Review page | HTML and CSS served on `127.0.0.1:8000` |
| Demo staging | In-memory SQLite with foreign-key checks |
| Optional local model | Ollama with `qwen3:4b` on `127.0.0.1:11434` |
| Planned database integration | Legacy MySQL source and Oracle Database staging |

## Run locally

Use the project-local Python 3.12 environment at `.venv`. From the repository root in PowerShell, run the clean scenario or start the review page:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora
& '.\.venv\Scripts\python.exe' -B -m nexora.review
```

Open the [local review page](http://127.0.0.1:8000) and select **Clean migration**, **Wrong account owner**, or **Missing account**. In the missing-account scenario, **Approve retry in demo** replays the fixed scenario, applies the approved retry, and shows the initial and final results together. Press Ctrl+C to stop the server.

### Optional local AI

With Ollama running locally and `qwen3:4b` installed, add `--ai` to the command you want to use:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --scenario missing-account --ai
& '.\.venv\Scripts\python.exe' -B -m nexora.review --ai
```

Both live scenarios were verified with `qwen3:4b`. For the missing-account scenario, the investigation linked `A001` to `T001` and the workflow recommended an approved retry. For the wrong-owner scenario, the investigation confirmed the difference between expected customer `C001` and staged customer `C002`, and the workflow kept cutover blocked without offering a retry. If the model is unavailable, the demo shows the reconciliation findings and any rule-based recommendation. The demo uses fictional data and requires no database credentials.

### Run the investigation tests

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -v
```
