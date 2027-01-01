# NexoRA

NexoRA is a banking data migration prototype for fictional HBFDI Bank. It checks that customer records, account balances, and transaction history retain their meaning when they move to a new database. The planned integration uses legacy MySQL as the source and Oracle Database for staging. The current demo uses fictional Python records and an in-memory SQLite staging database, with a simulated cutover decision.

## Why the migration needs reconciliation

A withdrawal may appear in the legacy system as `300` rupees with a separate `DEBIT` label. The demo combines those two fields into `-30000` paise. It preserves the transaction ID and the linked account ID. A payment can also be attached to the wrong account or an account to the wrong customer while overall totals still match. NexoRA compares individual staged records and their relationships with the expected values.

![Banking migration examples covering transaction direction, money units, account types, date formats, and load order](assets/problem.png)

The demo converts legacy transaction amounts and directions into signed paise and maps account codes `SAV` and `CUR` to `SAVINGS` and `CURRENT`. It converts customer birth dates using the declared legacy format `DD/MM/YYYY`, so `12/05/1995` becomes `1995-05-12`. Reconciliation checks the converted type and date. Unknown account codes and invalid dates stop conversion for review.

The source reader returns unconverted records and the source date format. Each migration reads one snapshot, converts it to the expected staging records, and uses that result for reconciliation and any approved retry. The current reader supplies mock data. A future MySQL reader can supply the same input without changing the conversion rules.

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

The Mapping Agent runs before migration. It receives only the distinct fictional legacy account type codes and proposes a staging type or asks for review. A proposal does not write any records. To run a migration with reviewed mappings, supply one explicit approval per source code:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --propose-mapping
& '.\.venv\Scripts\python.exe' -B -m nexora --approve-mapping SAV=SAVINGS --approve-mapping CUR=CURRENT
```

The regular demo uses its predefined mappings. When explicit approvals are supplied, they must cover the observed codes. The Recovery Agent remains available after reconciliation when a run is blocked.

On the AI-enabled review page, choose a scenario and select **Suggest account mappings**. The proposal appears inline before the migration runs. Review or adjust the staging types, then select **Approve mappings and run**. The result shows the approved values, and any approved retry reuses them.

Use **Custom mapping** to set one transformation per attribute across a whole table, without calling Ollama. For example, map legacy account codes to staging types, choose how to read all customer birth dates, or apply a balance multiplier. The migration validates the converted values and links before loading. An approved retry uses the same rules.

With Ollama running locally and `qwen3:4b` installed, add `--ai` to the command you want to use:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --scenario missing-account --ai
& '.\.venv\Scripts\python.exe' -B -m nexora.review --ai
```

Both live scenarios were verified with `qwen3:4b`. For the missing-account scenario, the investigation linked `A001` to `T001` and the workflow recommended an approved retry. For the wrong-owner scenario, the investigation confirmed the difference between expected customer `C001` and staged customer `C002`, and the workflow kept cutover blocked without offering a retry. If the model is unavailable, the demo shows the reconciliation findings and any rule-based recommendation. The demo uses fictional data and requires no database credentials.

### Run history

The CLI and review page save completed migrations to `.nexora/run-history.sqlite3`. The directory is ignored by Git. Open **Run history** to inspect a run's mapping configuration, differences, agent evidence, retry decision, and final staged records. A retry approved from a saved browser run links back to that blocked run and shows its initial and final reconciliation results. The blocked run also links forward to its retries. Earlier entries remain available.

### Run the tests

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -v
```
