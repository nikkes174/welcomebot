## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- When graphify-out/graph.json exists, use the graph before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. For a precise structural lookup, run a terse `file:line` command — `graphify def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks with rg, so do not grep again to confirm. Use `graphify query "<question>"` for a broad question about how a feature spans files. Read raw files only for the lines these commands point to. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.


# Persistent Agent Instructions (English)

The existing `## graphify` section above is authoritative and must be kept
verbatim. These sections extend it with the project-specific operating rules.

## 1. Project Overview

Welcomebot is a commercial Telegram bot for the SHURA.FITS project. It sells
authored training protocols, delivers paid materials, and manages access to
private Telegram groups.

The current repository provides:

- Telegram Bot API integration through `aiogram` 3.x.
- Individual products: BACK PROTOCOL, DELTS PROTOCOL, and ARMS PROTOCOL.
- A full bundle product covering the individual protocols.
- YooKassa payment creation and payment-status verification.
- Persistent material delivery with redelivery support.
- Private-group access and join-request handling.
- An administrator panel for protocol materials and prices.
- Persistent abandoned-purchase reminders with a single polling worker.
- SQLite storage for products, orders, purchases, deliveries, invite links,
  and reminder state.

Technology and runtime facts observed in the repository:

- Python 3.12 is the container runtime.
- `aiogram`, `python-dotenv`, and `yookassa` are the application dependencies
  declared in `requirements.txt`.
- `asyncio` is used for orchestration; blocking SQLite and SDK calls are moved
  to worker threads where needed.
- SQLite files are stored under the configured `DATA_DIR` (normally `/app/data`)
  and are mounted by the Compose volume.
- `bot.py` is the executable entry point and starts Telegram polling.
- `compose.yaml` defines the `bot` service and the persistent `welcomebot_data`
  volume.
- There is no standalone migration directory or migration CLI. The current
  schema is initialized and compatibility-adjusted by the existing
  `initialize_protocol_storage()` and `initialize_payment_storage()` routines.

### Repository responsibility map

- `bot.py`: application entry point, router registration, startup checks, and
  lifecycle management for payment and reminder workers.
- `config.py`: environment loading, paths, Telegram/YooKassa configuration,
  group identifiers, legal links, and reminder settings.
- `handlers/user.py`: user-facing protocol selection, purchase flow, payment
  confirmation navigation, material redelivery, and reminder consent actions.
- `handlers/handlers_texts.py`: user-facing product-card templates and
  purchase-reminder copy.
- `handlers/admin.py`: administrator authorization, price editing, material
  upload sessions, previews, and protocol-management callbacks.
- `handlers/group_access.py`: the `my_groups` callback and paid private-group
  join-request checks.
- `handlers/join_request.py`: the separate channel join-request approval flow;
  it records approved user IDs through `service/access.py`.
- `keyboards.py`: shared inline keyboard builders and callback contracts.
- `service/payment.py`: `PaymentService`, YooKassa calls, idempotent order
  continuation, payment verification, delivery orchestration, and recovery.
- `service/payment_storage.py`: SQLite persistence for payment orders,
  protocol purchases, material deliveries, and group invite links.
- `service/protocol_storage.py`: SQLite persistence for protocol products,
  prices, material snapshots, and material file identities.
- `service/protocol_materials.py`: material normalization, identity resolution,
  bundle deduplication, and Telegram material sending.
- `service/group_access.py`: purchase-derived group mapping, invite-link
  creation/reuse, and Telegram permission checks.
- `service/access.py`: legacy JSON persistence for channel join-request user
  IDs; it is separate from purchase entitlements.
- `service/states.py`: aiogram FSM state declarations for administrator
  uploads and price editing.
- `docs/private-groups.md` and `docs/docker-data-migration.md`: operational
  guidance for group access and preserving persistent Docker data.
- `service/scheduled_messages.py` and
  `service/scheduled_messages_storage.py`: the persistent reminder poller,
  consent state, scheduling, claiming, cancellation, and delivery outcomes.
- `service/file_storage.py` and `service/subscription.py`: legacy guide-file
  persistence/migration and channel-subscription checks.
- `tests/test_protocol_admin.py`, `tests/test_protocol_payments.py`,
  `tests/test_group_access.py`, and `tests/test_scheduled_messages.py`:
  `unittest` regression coverage for administration, payments, group access,
  material delivery/deduplication, and scheduled reminders.
- `data/`, `media/`, `storage.json`, SQLite files, and other runtime artifacts
  are local or deployment data and must not be treated as source modules.

### Persistent data model and startup

The protocol, payment, and reminder repositories use the same SQLite database
path: `PROTOCOL_DB_PATH`, defaulting to `DATA_DIR/protocols.sqlite3`.

- `protocols` stores product codes, prices, and each product's material JSON.
  Bundle contents are composed from the three individual protocols.
- `payment_orders` stores the backend-calculated amount, provider identifiers,
  payment status, and order material snapshots.
- `protocol_purchases` is the persisted source of truth for protocol access.
- `material_deliveries` stores delivery items, status, and `next_item` progress
  so unfinished deliveries can be resumed.
- `group_invite_links` stores reusable invite links for configured groups.
- `scheduled_messages` stores reminder jobs, status, attempts, timestamps, and
  claim state such as `claimed_at`.
- `marketing_consents` stores each user's explicit allow/deny decision and its
  decision/update timestamps. Missing consent is not consent.
- The legacy channel join-request helper stores approved Telegram IDs in a
  separate working-directory `access.json`; it is not the paid-protocol
  entitlement store.
- The guide file is stored as JSON at `STORAGE_FILE` (default
  `DATA_DIR/storage.json`); startup can copy the legacy repository-root
  `storage.json` into that location without overwriting an existing target.

Startup initializes protocol storage in `bot.py`, payment storage in
`PaymentService.start()`, and reminder storage in
`ScheduledMessageProcessor.start()`. There is no standalone schema-migration
command or migration framework; do not recreate the database to apply changes.

## 2. General Development Rules

- Read the user's requirements and inspect the existing architecture before
  implementing a change.
- Use the current Graphify instructions and the current local graph for
  architecture and dependency analysis.
- Identify all components that can be affected by a change before editing.
- Keep changes limited to the requested behavior; do not perform unrelated
  refactors.
- Reuse existing services, repositories, handlers, and keyboard builders.
- Do not duplicate business rules already implemented elsewhere.
- Follow the current module boundaries, naming, and asynchronous style.
- Do not add application dependencies without a documented technical reason.
- Do not leave temporary stubs or unfinished TODOs in place of required work.
- Do not hide failures with broad or unjustified exception handling.
- Keep configurable values in configuration or the existing administration
  flow instead of hardcoding them in handlers.

## 3. Task Execution Workflow

For a significant task, follow this order:

1. Read the requirements and inspect the working tree.
2. Check that the Graphify graph is present and current.
3. Analyze the relevant architecture, dependencies, and data flow.
4. List the files and components that may be affected.
5. Make a concise technical plan.
6. Review boundary cases, concurrency, persistence, and failure behavior.
7. Implement the smallest complete change.
8. Add or update focused tests.
9. Run the available checks and the full test suite when practical.
10. Review the final diff, secrets, and generated artifacts.
11. Run `graphify update .` after source-code changes and verify the result;
    hook registration alone is not evidence that the graph was updated.
12. Commit and push only the intended changes when requested and safe.
13. Provide a concise final report in Russian.

For a small, localized fix, the workflow may be shortened, but architecture,
tests, diff review, and truthful reporting remain mandatory.

## 4. Architecture and Code Quality

- Keep business logic, Telegram handlers, persistence, and external API calls
  in their existing layers.
- Do not move complex business logic into Telegram handlers when a service
  layer already exists.
- Avoid cyclic imports and preserve the current import direction.
- Prefer single-responsibility functions and moderate abstractions.
- Add type annotations to new code where they improve clarity.
- Remain compatible with Python 3.12 and the declared dependency versions.
- Do not perform blocking I/O directly in asynchronous handlers; use the
  existing thread/offloading patterns.
- Handle external-service failures explicitly and preserve safe state.
- Maintain backward compatibility for stored orders, purchases, callbacks,
  and user access.

## 5. Database and Migrations

- Treat SQLite as persistent application data, not disposable test output.
- Use the existing initialization and compatibility logic for schema changes;
  do not introduce a new migration framework without explicit authorization.
- Never delete existing production data or recreate the production database.
- Use transactions for related reads and writes and make critical checks
  atomic.
- Prefer SQLite constraints and indexes for invariants that must hold under
  concurrency instead of relying only on Python checks.
- Account for SQLite's serialized write behavior and busy-timeout limits.
- Preserve existing orders, payments, purchased protocols, delivery state, and
  invite links across restarts.
- There is currently no standalone migration command. Schema setup runs from
  `initialize_protocol_storage()` and `initialize_payment_storage()` during
  application startup; tests use isolated temporary databases.

## 6. Payment System and YooKassa

The payment path is critical and is centered on `PaymentService` plus
`service/payment_storage.py`.

- Determine order prices on the backend; never trust a user-supplied amount.
- Keep the amount snapshot of an existing order stable when product prices
  change.
- Verify the YooKassa payment identifier, amount, currency, metadata, and
  buyer/order identity before granting access.
- Do not treat a Telegram return URL visit as payment confirmation.
- Use the existing idempotency keys and safe order-reuse behavior.
- Repeated provider notifications or status checks must not redeliver or
  re-grant a purchase.
- Keep overlapping active orders for an individual protocol and the full
  bundle disallowed through the existing atomic checks.
- Never create a new payment merely to inspect an existing payment status.
- Do not deliver paid materials before trusted payment confirmation.
- Do not change the YooKassa integration unless the requested task requires it.
- Use integer/decimal-safe monetary representations, never binary floats.
- Never log Telegram tokens, YooKassa secrets, payment credentials, or full
  sensitive provider payloads.

## 7. Product and Protocol Management

The supported products are BACK PROTOCOL, DELTS PROTOCOL, ARMS PROTOCOL, and
the full bundle.

- Manage prices and materials through the existing administrator flow.
- Do not hardcode product prices in user handlers.
- Keep bundle access consistent with its individual protocols.
- Do not grant a second purchase when current business rules say the user
  already owns the product.
- Check that required materials exist before payment creation or delivery.
- Preserve access to already purchased materials after application restarts.
- Keep product codes, order IDs, payment IDs, and Telegram IDs distinct.
- Use persisted purchase records as the source of truth for user entitlements.

## 8. Material Delivery

- Deliver materials only after confirmed payment or another explicit existing
  authorization path, such as an allowed redelivery.
- Keep delivery state and locking in the existing payment/delivery services.
- Avoid uncontrolled duplicate sends and preserve the undelivered suffix on
  partial failures.
- Handle partial Telegram failures safely and make recovery observable.
- Do not mark a delivery complete before the required operations succeed.
- Never expose commercial protocol materials in public repository directories.
- Do not alter the delivery pipeline without checking payment, storage, and
  group-access callers together.

## 9. Telegram Group Access

- Grant private-group access only from persisted purchase entitlements.
- Verify the Telegram user ID and the protocol-to-group mapping on every
  protected action.
- Treat callback data and forwarded invite links as navigation data, not proof
  of entitlement.
- Never expose permanent invite links to users without the matching purchase.
- Ensure the full bundle grants only the access allowed by current business
  rules, and an individual purchase grants only its own group access.
- Handle join requests and Telegram API limitations without bypassing checks.
- Do not remove or block users unless existing business logic explicitly calls
  for it.

## 10. Background Tasks and Reminders

- Persist background-task state when it must survive a process restart.
- Keep one controlled polling worker and prevent duplicate active jobs.
- Do not create multiple reminders for the same user/event.
- Recheck consent, product availability, purchase access, and current payment
  status immediately before sending a reminder.
- Do not remind users about already purchased products.
- Treat canceled, unresolved, and completed orders according to their explicit
  state; do not turn uncertainty into a send.
- Never block the main Telegram polling loop with a per-user sleep.
- Bound retries and suppress automatic retries when an external send outcome is
  uncertain.
- Respect Telegram rate limits and preserve the persisted cooldown invariant.

## 11. Telegram UI and User Experience

- Preserve the SHURA.FITS visual style, existing copy, emoji, menu order, and
  callback contracts unless the task explicitly changes them.
- Reuse the keyboard builders in `keyboards.py` and preserve configured
  button styles and custom emoji IDs.
- Do not add duplicate consent or payment buttons.
- Keep navigation from product cards, payment confirmation, redelivery, and
  group menus coherent.
- Handle stale callbacks safely and show users a useful, non-internal error.
- Preserve the existing legal links and obtain configurable links from
  `config.py`.

## 12. Admin Panel

- Enforce administrator authorization in handlers; hidden buttons are not an
  authorization mechanism.
- Preserve the existing multiple-admin configuration.
- Validate prices, protocol codes, upload sessions, and material parameters
  before persistence.
- Do not expose secrets or unrestricted database controls through the panel.
- Preserve admin changes after restart and do not remove unrelated admin
  capabilities.

## 13. Security and Configuration

- Keep all secrets outside source code and do not commit `.env` files,
  Telegram tokens, YooKassa keys, production databases, personal data, or
  commercial materials.
- Do not print secrets in commands, logs, test output, or final reports.
- Validate user input and use parameterized SQL.
- Recheck authorization at every protected action.
- Do not weaken security controls to simplify an implementation.
- When adding an environment variable, document only a safe placeholder in
  `.env.example`; never add a real value.
- Keep `.gitignore` and `.dockerignore` aligned so secrets, runtime data,
  caches, logs, virtual environments, temporary files, and Graphify outputs
  cannot enter GitHub or the Docker build context.

## 14. Testing Requirements

Every significant change must include focused regression coverage. Exercise,
as applicable:

- order creation, successful/canceled/unknown payment states, and repeated
  provider notifications;
- amount, currency, identity, and overlapping-order validation;
- material redelivery, partial delivery failure, and duplicate protection;
- purchased and unpaid group-access decisions;
- reminder cancellation, restart recovery, consent, cooldown, and concurrency;
- administrative authorization and persisted price/material changes;
- persistence across a restart.

Tests must use mocks and temporary databases. Never use production tokens,
real payments, production databases, user data, or commercial materials.
Never delete or weaken an existing test merely to make a suite pass, and never
claim a check passed unless it actually ran.

## 15. Graphify Integration

- Before architectural or dependency analysis, use the current local
  `graphify-out/graph.json` when it exists; use Graphify's terse structural
  lookups or scoped queries before broad raw searches.
- Keep the existing `## graphify` section above unchanged and follow its
  exclusion and traversal rules.
- Verify important graph findings against the pointed source lines and tests;
  the graph is not a substitute for review or testing.
- Run `graphify update .` after source changes and inspect its result. A Git
  hook, if one is installed, is only a convenience and is not proof that the
  graph is current.
- Keep secrets, user data, SQLite files, downloaded protocol materials,
  virtual environments, caches, logs, `.git`, temporary files, and local
  Graphify working artifacts excluded from indexing.
- Do not use Graphify Cloud unless the user explicitly requests it.
- Do not add Graphify to application runtime dependencies or production Docker
  images.
- Do not change the repository's Graphify storage policy or disable hooks
  without an explicit reason.

## 16. Docker and Deployment

- Preserve the existing Dockerfile, Compose service, and persistent data
  volume unless the task explicitly requires a deployment change.
- Do not remove Docker volumes or run `docker compose down -v`.
- Do not recreate the database while updating containers.
- Do not run multiple polling instances with the same Telegram bot token.
- Do not deploy to production automatically without an explicit request.
- Keep Graphify, agent tooling, secrets, local databases, caches, logs, and
  protocol materials out of the Docker build context.
- The normal deployment entry point is `python bot.py`; the Compose entry point
  is `docker compose up --build` with secrets supplied through the environment.

## 17. Git Workflow

- Check `git status` and the current branch before editing.
- Preserve unrelated uncommitted user changes and do not use
  `git reset --hard`, force push, or history rewriting without permission.
- Review the complete diff and check for secrets before committing.
- Add only files belonging to the requested task.
- Use an informative commit message and report commit/push failures honestly.
- Push only after implementation, tests, Graphify validation, and diff review
  are complete and the target branch is clear.

## 18. Definition of Done

A task is complete only when the requested behavior is implemented, related
components and edge cases are checked, tests have run, the final diff contains
no secrets or unrelated changes, and the Graphify state is current when source
code changed. Required commits and pushes must have actually succeeded. No
production data, production environment, or unrelated business logic may have
been changed.

## 19. Final Report

After each task, provide a concise structured report in Russian containing:

- what was implemented;
- changed files and relevant architectural decisions;
- migrations, or an explicit statement that no migration command exists or
  was needed;
- tests and their real results;
- Graphify version, graph freshness/update status, and any integrity warnings;
- discovered limitations or risks;
- commit hash and push status;
- production update commands only when they are relevant and explicitly safe.

Do not claim actions that were not performed.

## Project Commands

The commands currently supported by this repository are:

```bash
# Local application
python bot.py

# Containerized application
docker compose up --build

# Full automated test suite (Linux/macOS virtual environment)
.venv/bin/python -m unittest discover -s tests -v

# Full automated test suite (Windows PowerShell, Python 3.12)
py -3.12 -m unittest discover -s tests -v

# Local architecture graph (code-only, no Graphify Cloud)
graphify extract . --code-only --force
graphify cluster-only . --no-label
graphify export html

# Incremental graph refresh after source changes
graphify update .
```

There is no separate migration command in this repository. Startup schema
initialization is performed by the existing storage initialization functions;
database schema changes must follow the database rules above.
