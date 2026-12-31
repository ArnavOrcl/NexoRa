# NexoRA

NexoRA is a banking data migration prototype for fictional HBFDI Bank. It will move mock customer, account, and transaction records from legacy MySQL to Oracle Database staging, then verify balances, transaction details, and record relationships before a simulated cutover.

## Local setup

Use the approved Python interpreter to create a virtual environment at `.venv` inside this project. Use that environment's Python for development and keep any project dependencies inside it. The Python path is pending confirmation.

## First demo

Load customers, accounts, and transactions in dependency order and verify the staged records. Then demonstrate a missing account that blocks cutover, an investigation that identifies the account, and a reviewer-approved retry followed by reconciliation.
