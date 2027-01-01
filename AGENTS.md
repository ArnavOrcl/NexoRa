# NexoRA development guide

## Development approach

- Apply established engineering practices while keeping the code readable for a developer new to Python and agents. Use clear module and function names and introduce abstractions when a concrete need appears.
- Build one small working slice at a time. Before expanding the scope, show what changed, walk through one example, and review the next slice with the user. Batch related commands for approval so the user can review them together.
- Explain the input, decision, and output of each new component in plain language. Close each update with **Done** and **Planned ahead**, including any unverified work and pending approvals.
- Keep the Python environment inside the repository at `.venv`. The user handles installations. Follow the agreed command approval process and use fictional data throughout the demo.
- Keep bank-specific names, table and column names, code lists, date formats, and units in source profiles or fixtures. Shared migration, reconciliation, and agent logic should consume those settings and work with a second fictional bank without a code change.

## Agent design

- Start with one recovery agent for the failed-migration demo. It reads reconciliation results, investigates with a small set of tools, and proposes an action that cites the evidence. Add more agents or a framework when a demonstrated need justifies it.
- Keep migration, financial calculations, reconciliation, and cutover checks in ordinary Python and SQL. The workflow checks reviewer approval before executing a retry. Rerun reconciliation after the retry and record the result.
- Give every tool a clear purpose and a documented input and output schema. Use typed Python structures for internal data and validate structured results at the model boundary. Record which checks ran, which records were affected, and which evidence supports the recommendation.
- Demonstrate a clean migration and a blocked migration with a reviewer-approved retry. Verify the specific record and its financial details after the retry. Keep manual investigation available when the model is unavailable.

## References

- [Building effective AI agents — Anthropic](https://www.anthropic.com/research/building-effective-agents)
- [A Practical Guide to Building AI Agents — OpenAI](https://openai.com/business/guides-and-resources/a-practical-guide-to-building-ai-agents/)
