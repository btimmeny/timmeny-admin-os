# Admin OS application architecture

This is the application-side contract, not a deployment claim. Persona assignments, private channel details and runtime authorization live outside the application repository.

```mermaid
flowchart LR
O["Outcome owner<br/>Objective and metric"] --> C["Orchestrator<br/>Authorized route and expected proof"]
C --> Q["Work record<br/>Stable ID, owner and deadline"]
Q -.-> T["Wake signal<br/>Pointer only"]
T --> D["Authorized worker<br/>Claim once and execute"]
D --> E["Result and native evidence<br/>On the original case"]
E --> V["Independent verifier"]
V -->|"Verified"| R["Close and report"]
V -->|"Miss or failure"| I["Incident manager"]
I -->|"Assign back"| C
```

## Process lifecycle

1. Specify an objective, metric, expected result, authorized worker, independent verifier, trigger, pickup checkpoint, completion deadline and stop or rollback condition.
2. Map the approved configuration revision to the actual runner and trigger. Verify identity, access and write authorization before running a workflow.
3. Create or find one original work record. Treat delivery of a wake signal, claim, execution, receipt, independent verification and closure as separate events.
4. Read back the actual outcome. Close only when it matches the original expected result. On a miss or uncertain result, preserve the original and assign the first failed stage back through orchestration; do not blindly replay.
5. Report verified outcomes against expected work. Separate misses, failures and unknown outcomes from success. Keep reporting and evidence separated by authorization domain.

## Message responsibilities

| Route | Request | Return |
| --- | --- | --- |
| Requester → coordinator | Intended outcome in natural language | Result, blocker, or decision needed |
| Coordinator → worker | Original case reference and authorized scope in the work system | Actual outcome, timestamp and evidence reference |
| Worker → verifier | Original case, expected outcome and observed result | Independent verdict and evidence |
| Verifier → incident manager → orchestrator | First failed stage, impact and deadline | Recovery owner, verified result and terminal disposition |
| Outcome owner → reporting | Metric, target, milestone and verified evidence | Domain-scoped status and decisions |

## Transport and scope

The initial bridge separates the work record from the wake signal. The signal is not an instruction or authorization. Receivers validate identity, ownership, scope and current state against the original, then deduplicate before any side effect. Case data and delivery details do not belong in configuration or version control. A future shared API or event transport may replace the bridge only once unattended authorization, idempotency, receipt verification and terminal closeout are demonstrated. Nothing in this document enables an integration or expands access.
