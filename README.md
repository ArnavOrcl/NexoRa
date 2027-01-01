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

Open the [local review page](http://127.0.0.1:8000) and select **Wrong account owner** or **Missing account**. In the missing-account scenario, **Approve retry in demo** replays the fixed scenario, applies the approved retry, and shows the initial and final results together. Press Ctrl+C to stop the server.

### Optional local AI

The Mapping Agent runs before migration. It receives only the distinct fictional legacy account type codes and proposes a staging type or asks for review. A proposal does not write any records. To run a migration with reviewed mappings, supply one explicit approval per source code:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --propose-mapping
& '.\.venv\Scripts\python.exe' -B -m nexora --approve-mapping SAV=SAVINGS --approve-mapping CUR=CURRENT
```

The regular demo uses its predefined mappings. When explicit approvals are supplied, they must cover the observed codes. The Recovery Agent remains available after reconciliation when a run is blocked.

On the AI-enabled review page, choose a scenario and select **Suggest account mappings**. The proposal appears inline before the migration runs. Review the suggestions or type a bank-specific staging type under **Custom**, then select **Approve mappings and run**. The result shows the approved values, and any approved retry reuses them.

Use **Custom mapping** to set one transformation per attribute across a whole table, without calling Ollama. For example, map legacy account codes to staging types, choose how to read all customer birth dates, or apply a balance multiplier. The migration validates the converted values and links before loading. An approved retry uses the same rules.

With Ollama running locally and `qwen3:4b` installed, add `--ai` to the command you want to use:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --scenario missing-account --ai
& '.\.venv\Scripts\python.exe' -B -m nexora.review --ai
```

Both live scenarios were verified with `qwen3:4b`. For the missing-account scenario, the investigation linked `A001` to `T001` and the workflow recommended an approved retry. For the wrong-owner scenario, the investigation confirmed the difference between expected customer `C001` and staged customer `C002`, and the workflow kept cutover blocked without offering a retry. If the model is unavailable, the demo shows the reconciliation findings and any rule-based recommendation. The demo uses fictional data and requires no database credentials.

### Run history

The CLI and review page save completed migrations to `.nexora/run-history.sqlite3`. The directory is ignored by Git. Open **Run history** to inspect a run's mapping configuration, differences, agent evidence, retry decision, and final staged records. A retry approved from a saved browser run links back to that blocked run and shows its initial and final reconciliation results. The blocked run also links forward to its retries. Earlier entries remain available.

### Run with another source profile

Copy [the alternate fictional bank profile](examples/alternate-bank.json) to define a bank name, source table and column names, date format, account types, transaction units and direction codes, and test rows. Each canonical field in `tables` points to a column in that bank's `data`. The code does not need to know the bank's original column names.

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --source-profile examples/alternate-bank.json
& '.\.venv\Scripts\python.exe' -B -m nexora --source-profile examples/alternate-bank.json --propose-mapping
& '.\.venv\Scripts\python.exe' -B -m nexora.review --source-profile examples/alternate-bank.json --ai
```

The Mapping Agent proposes staging types for the account codes it sees in the selected profile. Reviewers still approve the rules. The Recovery Agent works with records from the same profile after a failed check. This profile format currently maps into the supported customer, account, and transaction schemas. Additional business entities or target fields need their own migration schema and verification rules.

Use the read-only discovery commands on a profile with a `data` object, before choosing its `tables` mapping:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --source-profile examples/alternate-bank.json --inspect-source
& '.\.venv\Scripts\python.exe' -B -m nexora --source-profile examples/alternate-bank.json --propose-columns
```

Inspection prints table names, row counts, and observed column types. Column proposals send only table names and column types, with the field names, to local Ollama. Review the proposed `tables` object, fill unresolved fields, and add the approved version to your source profile. Neither command loads data or changes the profile.

### MySQL and Oracle schema definitions

Both entry points support optional MySQL source reads and Oracle staging. The default demo still uses the local source and SQLite. The first-run Oracle setup and clean CLI migration were verified against a local demo instance with two customers, two accounts, and two transactions. An approved CLI retry restored `A001` and `T001` in Oracle and passed reconciliation. The browser's wrong-owner run also read its staging rows from Oracle, displayed the Recovery Agent's findings, and archived the blocked run report in Oracle. The browser's edited-mapping flow and live MySQL reads still need verification.

| File | Purpose |
|---|---|
| [MySQL legacy schema](sql/mysql/legacy_schema.sql) | Creates the three source tables and their record relationships. |
| [MySQL demo seed](sql/mysql/demo_seed.sql) | Inserts the same six fictional records used in Python. |
| [Oracle staging schema](sql/oracle/staging_schema.sql) | Creates the empty target tables with normalized types and constraints. |

| Source field | Staging field | Example |
|---|---|---|
| `legacy_customers.date_of_birth` | `stage_customers.date_of_birth` (`DATE`) | `12/05/1995` with the declared `DD/MM/YYYY` format becomes 12 May 1995. |
| `legacy_accounts.type_code` | `stage_accounts.account_type` | `SAV` becomes `SAVINGS`. |
| `legacy_accounts.balance_paise` | `stage_accounts.balance_paise` | `100000` remains `100000` under the default rules. |
| `legacy_transactions.amount_rupees` + `direction` | `stage_transactions.amount_paise` | `300` and `DEBIT` become `-30000`. |

Use [the MySQL demo profile](examples/mysql-demo.json) for these schema files, or point the mappings to the table and column names used by another fictional source. The MySQL reader uses one read-only snapshot. Oracle binds dates and amounts explicitly, loads in dependency order, and scopes records to a generated Oracle staging run ID. Retries preserve matching rows and raise an error on conflicts.

To try a different source, use [Cedar's MySQL schema](sql/mysql/cedar_schema.sql), [seed data](sql/mysql/cedar_seed.sql), and [source profile](examples/cedar-mysql.json). Cedar uses different source table and column names, `MM/DD/YYYY` birth dates, custom account types, and transaction amounts already stored in paise. Use the same Oracle staging schema for both demos.

[The Harbor profile](examples/alternate-bank.json) demonstrates different product categories, euros and cents, and dates like `1991.07.18`. The Mapping Agent uses the profile's `account_type_mapping` values and optional `account_type_descriptions` as its allowed suggestions. A profile can declare a full-year date pattern such as `%Y.%m.%d` or use one of the older format labels.

Declare the currency code, minor unit, and balance multiplier in `currency`. Set the transaction multiplier with `transaction.minor_units_per_source_unit`. Use integer values or quoted decimals for monetary values in JSON. NexoRA rejects values that cannot be represented exactly in the declared minor unit. The existing physical staging columns `balance_paise` and `amount_paise` retain their names for schema compatibility and hold the configured minor units. The run report records the currency and unit.

To prepare live verification, install `mysql-connector-python` and `oracledb` into the project `.venv` using your approved package source. For MySQL, run the source schema and seed scripts in an approved demo database. For Oracle, add `--setup-staging` to the first run. It creates the missing tables from the bundled staging script, then the run continues into the load. The Oracle demo user needs `CREATE TABLE` and a tablespace quota for this setup step.

| Connector | Local environment settings |
|---|---|
| MySQL | `NEXORA_MYSQL_HOST`, `NEXORA_MYSQL_PORT` (default `3306`), `NEXORA_MYSQL_DATABASE`, `NEXORA_MYSQL_USER`, `NEXORA_MYSQL_PASSWORD` |
| Oracle | `NEXORA_ORACLE_DSN` (for example, `localhost:1521/DEMO`), `NEXORA_ORACLE_USER`, `NEXORA_ORACLE_PASSWORD` |

The MySQL user needs read access to the selected source tables. The Oracle user needs read and write access to the demo staging tables. Copy [.env.example](.env.example) to `.env`, then fill in the local settings. NexoRA reads that file automatically, and process environment values override it. `.env` stores credentials as local plaintext and is ignored by Git. Run the CLI with the connector options:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora --source-profile examples/mysql-demo.json --mysql-source --oracle-staging --setup-staging
& '.\.venv\Scripts\python.exe' -B -m nexora --source-profile examples/mysql-demo.json --mysql-source --oracle-staging --scenario missing-account --approve-retry
```

For separate connector checks, use `--mysql-source` alone to read MySQL and stage locally, or `--oracle-staging` alone to stage the fictional demo source in Oracle. The live Oracle CLI saves its staging run ID in the local run history.

`--setup-staging` is safe to repeat against the same demo schema. It validates existing staging tables and creates any missing tables. An incompatible table causes setup to stop without dropping it. Oracle commits DDL separately from the migration load, so a later setup run can resume after partially completed provisioning.

To approve mappings and run against Oracle from the browser, start the preview in the terminal holding the Oracle settings:

```powershell
& '.\.venv\Scripts\python.exe' -B -m nexora.review --ai --oracle-staging --setup-staging
```

Select **Preview migration** to use the profile defaults, or start with **Suggest account mappings** or **Custom mapping** to edit rules first. The preview shows the target tables, row counts, sample converted rows, and the loader SQL. Click **Approve and stage in Oracle** to start setup and write the reviewed rows. Each preview can be approved once and expires after 15 minutes or when the server restarts.

The results show the Oracle staging run ID and the staged rows read back from Oracle. The browser archives each completed Oracle run's outcome, rules, findings, and staged rows in `STAGE_RUN_REPORTS`. Use the same Oracle run ID to look up the report and its rows. Add `--source-profile examples/cedar-mysql.json --mysql-source` when a MySQL demo source is available.

For the **Wrong account owner** scenario, start the review page with `--ai`. The Recovery Agent can propose an owner change using the reconciliation and source relationship evidence. NexoRA verifies the proposal against that evidence before it shows **Approve correction and apply**. If the agent provides no verified proposal, the run stays blocked for manual review.

Approval applies a conditional update and reruns reconciliation. In SQLite mode, NexoRA reloads the saved staging snapshot and saves the corrected copy as a linked run. In Oracle mode, it checks the original staged rows and archives the correction in `STAGE_OWNER_CORRECTIONS` in the same transaction. Restart with `--setup-staging` to create the correction table in an existing demo schema.

Every NexoRA Oracle table has a `LAST_UPDATED_AT` column. NexoRA stamps inserts and updates with Oracle's clock. The staging viewer displays each row's timestamp in UTC. Run `--setup-staging` to add missing timestamp columns to an existing schema. Existing rows without a recorded change time show **Unknown** until NexoRA updates them. Queries or edits made directly outside NexoRA do not update the timestamp automatically.

In MySQL Workbench, check the connection's **Hostname**, **Port**, and **Default Schema**. In Oracle SQL Developer, check the **Basic** connection's **Hostname**, **Port**, and **Service name**, then use `host:port/service_name` for the Oracle DSN. If the approved connections or schemas do not exist yet, request dedicated test databases before running the scripts. Client applications and Python drivers connect to database servers that are already available.

### Run the tests

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -v
```
