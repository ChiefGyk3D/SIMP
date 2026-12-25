# SIMP | Social Interaction & Messaging Platform

**Architecture proposal · December 25, 2026 · Proposed license Apache-2.0**

SIMP is a self-hosted messaging automation project for creators and communities. Its first job is to help someone find a creator's socials, livestreams, repositories, and community spaces in one interaction. Creators own their configuration, credentials, and operational data. SIMP should work without a hosted SIMP account, a per-contact subscription, an AI service, or [Reach Around](https://github.com/ChiefGyk3D/Reach-Around).

This document proposes interfaces, configuration, and release milestones. The examples are design fixtures for development. They do not describe a released product.

## Decisions at a glance

| Question | Decision |
|---|---|
| Where does SIMP remember what happened? | PostgreSQL stores events, workflow progress, consent, and pending deliveries. SQLite supports a single-process installation. |
| What happens when the homelab is offline? | An optional receiver in a separate failure domain buffers new events. The local database preserves work already accepted. |
| Can people still get replies during an outage? | Only if the processing and delivery services are also online elsewhere. The relay buffers incoming events only. |
| How do we prevent repeat messages? | Deduplicate incoming events, enforce workflow business rules, and reconcile uncertain deliveries before retrying. |
| What should ship first? | A simulator, durable workflow execution, and one Instagram keyword reply that survives a restart. |
| How does Reach Around fit? | SIMP can use one stable link to the creator page immediately. A versioned public link manifest can provide individual links later. |

## 1. Start with the creator experience

Someone sends **SOCIALS** to the creator's Instagram professional account. SIMP matches the exact keyword, checks the account's permissions and the recipient's preferences, then sends one useful reply.

> Hey, Moshe here! 🐧 Thanks for reaching out. You can find my streams, GitHub projects, Discord, Matrix, and the rest of my socials here.
>
> {{ links.home }}

A stable creator page keeps previously sent messages useful when individual social links change. Other keywords can point directly to a specific resource. For example, **HOMELAB** could return Clouds Against Humanity, while **COMMUNITY** could return the Discord and Matrix landing page.

### Instagram constraints

- Start with inbound messages. Meta documents a standard 24-hour messaging window for eligible user-initiated conversations. Calculate deadlines from the qualifying interaction time, even when a webhook arrives late.
- Treat a private reply to a comment as a distinct action with its own eligibility rules. A comment alone must never grant a general DM window.
- Keep automatic follow-to-DM disabled by default. Manychat documents a Meta-controlled beta. Eligibility through Manychat does not establish that a separately registered SIMP app can receive the event or initiate the message.
- If official access becomes available, support a once-per-contact greeting, a **Show me your socials** interaction, and a link reply. Check the applicable platform rules again before each send. Never infer a person's identity from a follower-count increase.

See the [platform references](#12-references) before enabling a new message type.

## 2. Components and deployment

Use one repository and a modular Python application. Run the same application in different roles as load grows.

| Role | Responsibilities |
|---|---|
| **Core** | Management API, CLI, dashboard, configuration validation, account connections, and workflow definitions |
| **Worker** | Ingestion, normalization, durable workflow transitions, timers, policy checks, outbound delivery, and reconciliation |
| **Relay** | Optional public webhook receiver, provider verification, bounded storage, and authenticated pull access |

Core and Worker share the local database and can run in one process. The relay runs independently. It needs verification material and queue access. Keep outbound social API credentials in the local deployment.

```mermaid
flowchart TD
    P[Social platforms] -->|Webhook| R[Public relay]
    R --> Q[Durable queue]
    subgraph Local["Self-hosted network"]
      I[Event consumer] --> D[(PostgreSQL)]
      D --> W[Workflow worker]
      W -->|Commit step and outbox| D
      D --> S[Delivery worker]
      A[Private dashboard and CLI] --> C[Core API]
      C --> D
    end
    I -->|Pull and acknowledge| Q
    S -->|Authorized reply| P
    L[Reach Around public links] --> C
```

| Deployment | How it receives events | Failure behavior |
|---|---|---|
| Lite | Single container, persistent SQLite volume, and direct webhook route | Accepted work survives restarts. New events depend on provider retries or supported history. |
| Local production | Core, Worker, and PostgreSQL with a public webhook endpoint | Handles worker outages while ingress and storage remain online. A site outage interrupts intake. |
| Hybrid homelab | Independent relay and outbound local pull consumer | Buffers through a site outage up to retention and capacity limits. |
| Hosted | Core, Worker, and database on a VPS or managed infrastructure | Home connectivity is irrelevant. The hosted deployment still needs backups and monitoring. |

**Recommended homelab deployment.** Run Core, Worker, and PostgreSQL on Proxmox. Keep administration behind Twingate with JumpCloud OIDC. Supply credentials through Doppler or mounted secrets. Use a Cloudflare Worker with Queues or a small VPS with a persistent database as the relay. Design OAuth callback routing separately where required. The homelab needs no public webhook port in pull mode.

## 3. What happens during an outage

The first durable copy determines what can be recovered. The relay acknowledges the provider after storing the event. The local consumer acknowledges the relay after committing the event and the work needed to process it.

```mermaid
sequenceDiagram
    participant P as Platform
    participant R as Relay
    participant W as Local worker
    participant D as Database
    P->>R: Signed webhook
    R->>R: Verify and durably enqueue
    R-->>P: Success
    Note over R,W: Homelab offline for 45 minutes
    W->>R: Pull leased batch
    R-->>W: Events and lease identifiers
    W->>D: Insert events and pending work
    D-->>W: Commit
    W->>R: Acknowledge committed items
    W->>D: Resume workflows
```

If local storage fails, leave the lease unacknowledged. If the database commits but the acknowledgment is lost, the same event can arrive again. A unique database key turns that redelivery into a safe acknowledgment. For batched webhooks, persist every child event or durably quarantine invalid items before acknowledging the envelope.

### Example recovery timeline

| Time | What happens | Durable record |
|---|---|---|
| 10:00 | A user requests a list of resources | Local workflow waits for their choice |
| 10:05 | The homelab loses power | The waiting step and expiry remain on disk |
| 10:15 | The user selects the community option | The relay stores the interaction |
| 11:00 | The homelab returns | The consumer commits the interaction and acknowledges its lease |
| 11:01 | The worker correlates the selection to the waiting run | One outbound action is recorded if still eligible |
| 11:02 | The platform accepts the reply | The provider message ID and acceptance time are recorded |

### Size the relay for the recovery target

Cloudflare documents **24 hours of retention on Workers Free** and **up to 14 days on Workers Paid**. Check the actual queue configuration, operation quotas, payload size, and retry policy before deployment. A VPS relay can use a different retention period.

Allow for the outage, the time required to drain the backlog, and a safety margin. At 10 events per minute, 12 hours offline creates 7,200 events. A consumer processing 40 per minute while 10 more arrive each minute clears that backlog in about four hours. Allow at least 16 hours plus margin for this conservative budget. Measure ingestion separately from outbound message throughput.

A retained event can still be too old to answer. A queue cannot recover a webhook the provider never sent, one the relay never received, or one already purged. If a platform offers no replay or history, surface the gap prominently.

## 4. Persistence and delivery guarantees

Use the database as the source of truth. Start with a database-backed queue and transactional outbox. Introduce a separate broker only if measured throughput or latency justifies it.

| Tables | Required state and constraints |
|---|---|
| `accounts`, `contacts` | Platform, account ID, capability snapshot, credential reference, and account-scoped contact ID |
| `events` | Stable provider event key, event type, occurrence time, receipt time, processing status, and short-lived payload |
| `automations`, `workflow_versions` | Stable automation ID, immutable version, validated configuration, and enabled state |
| `workflow_runs`, `workflow_steps` | Trigger event, pinned version, current step, interaction correlation, deadlines, and completion state |
| `scheduled_jobs` | Due time, lease owner, lease expiry, attempt count, and last error category |
| `outbox`, `deliveries` | Unique logical action key, recipient, expiry, attempt history, provider message ID, and outcome |
| `subscriptions`, `contact_actions` | Consent scope, suppression status, evidence time, and once-per-contact decisions |
| `sync_checkpoints` | Provider cursor, account, stream, last committed position, and known gaps |
| `dead_letters`, `audit_logs` | Failure reason, safe replay metadata, operator changes, and administrative decisions |

Store timestamps in UTC. Use a persistent volume in every local deployment. Keep credentials out of event records and logs.

### Three independent duplicate checks

1. **Event identity.** Uniquely index the platform, connected account, and stable provider event identity. When no event ID exists, document an adapter-specific key using stable underlying object and event fields. Avoid using arrival time or message text alone.
2. **Workflow identity.** Enforce one run per automation and trigger event. A once-only greeting additionally needs a unique account, contact, and greeting rule key that survives workflow edits. Repeated explicit requests for links may remain valid.
3. **Action identity.** Uniquely index the run, step, and logical occurrence. Keep this key stable across retries. Use the provider's idempotency feature where available.

### Transaction boundaries

- **Ingest.** Store the event and pending work atomically. Return success only after commit.
- **Evaluate.** Claim a job with a bounded lease. Record the workflow transition and any outbound action in one transaction. Release the database transaction before network I/O.
- **Send.** Recheck account access, consent, expiry, rate limits, and kill switches. Persist an attempt before calling the provider. Record acceptance and the provider ID afterward. Use a separate status for confirmed delivery when the provider supplies a receipt.
- **Resolve ambiguity.** A crash after the provider accepts a message but before the local commit leaves an uncertain outcome. Reconcile using provider evidence or a supported idempotency key. Otherwise hold for review. Blind retries can duplicate DMs.

Use PostgreSQL row locking for concurrent job claims and a single writer for SQLite Lite. Reclaim expired leases on safe internal jobs. Treat an expired in-flight send as uncertain until reconciled.

```mermaid
stateDiagram-v2
    [*] --> Ready
    Ready --> Waiting: Need user input
    Waiting --> Ready: Matching interaction
    Waiting --> Expired: Deadline
    Ready --> Pending: Outbox committed
    Pending --> Suppressed: Policy blocks send
    Pending --> Sending: Eligible
    Sending --> Accepted: Provider confirms
    Sending --> Retry: Confirmed transient failure
    Retry --> Pending: Backoff elapsed
    Sending --> Unknown: Outcome ambiguous
    Unknown --> Accepted: Acceptance verified
    Unknown --> Pending: Safe retry established
    Sending --> Failed: Permanent failure
    Accepted --> [*]
```

### Startup and catch-up

1. Check schema compatibility, storage health, credentials, and the clock. Pause affected accounts on failure.
2. Recover abandoned internal jobs and isolate uncertain outbound attempts.
3. Drain buffered interactions and reconcile available provider history using durable checkpoints. Apply opt-outs before replaying outbound work. If ordering is unclear, pause that contact's sends.
4. Correlate replies with waiting runs using account, contact, conversation, and interaction identifiers. Revisit unmatched events when earlier events arrive.
5. Expire stale actions using the earliest applicable deadline. Never reset a platform window at restart.
6. Resume eligible work in bounded batches with per-account limits. Report unrecoverable gaps, expired actions, and unresolved deliveries.

```yaml
recovery:
  max_event_age: 12h
  resume_incomplete_workflows: true
  expired_action: suppress
  replay_per_account_per_minute: 30
  retry:
    max_attempts: 5
    backoff: exponential_with_jitter
    on_exhaustion: dead_letter
  unknown_send_outcome: hold_for_review
```

These are example operator defaults for outbound replies. Always process safety events such as opt-outs even when they arrive late. Honor provider retry delays and stricter limits.

## 5. Platform adapters and rules

Each adapter verifies provider requests, normalizes events, reports account capabilities, evaluates platform restrictions, sends supported actions, and optionally retrieves history. Default unknown capabilities to disabled. The dashboard should explain which permission, account feature, or integration is missing.

| Candidate integration | First use case to evaluate |
|---|---|
| Instagram | Inbound keyword DMs, then eligible comment replies and story interactions |
| Facebook Messenger | User-initiated conversations and resource menus |
| Discord and Matrix | Opt-in community onboarding and public welcome channels |
| Twitch, Kick, and YouTube | Stream events and permitted chat commands |
| Bluesky, Mastodon, and Threads | Permitted mentions and public replies |
| TikTok | Evaluate approved account events and messaging access before committing to features |

These are research targets. Validate each combination of event, action, platform, and connected account independently. An available follow event alone does not authorize a private message.

### Normalized event example

```json
{
  "schema_version": 1,
  "event_id": "provider-message-123",
  "platform": "instagram",
  "account_id": "creator-01",
  "type": "message.received",
  "actor_id": "account-scoped-contact-42",
  "conversation_id": "conversation-7",
  "occurred_at": "2026-12-25T15:15:00Z",
  "received_at": "2026-12-25T16:00:00Z",
  "content": {"text": "SOCIALS"}
}
```

The event vocabulary can grow to include `comment.created`, `story.reply`, `button.clicked`, `follow.created`, `member.joined`, `stream.started`, and `schedule.triggered`. Separate provider timestamps from local receipt timestamps. Ignore outbound echoes and prevent recursive event chains.

### Configuration as code

Use one versioned schema for YAML, the CLI, and the visual editor. Validate configuration before activation. Pin active workflow runs to their original version while always applying current permissions, opt-outs, and emergency stops.

```yaml
version: 1
templates:
  social_links: |
    Hey, Moshe here! 🐧 Thanks for reaching out.
    All my socials, streams, and community links are here.
    {{ links.home }}
  homelab_resources: |
    Here's my free homelab project.
    {{ links.homelab }}

automations:
  - id: socials-on-request
    enabled: true
    trigger: {platform: instagram, event: message.received}
    conditions:
      - keyword: SOCIALS
        match: exact
        case_sensitive: false
    actions:
      - type: reply
        template: social_links

  - id: homelab-comment
    enabled: false
    trigger: {platform: instagram, event: comment.created}
    conditions:
      - keyword: HOMELAB
        match: exact
        case_sensitive: false
    actions:
      - type: private_comment_reply
        template: homelab_resources

  - id: welcome-followers
    enabled: false
    requires: [follow_event, follow_to_dm, interactive_reply]
    trigger: {platform: instagram, event: follow.created}
    once_per_contact: true
    actions:
      - type: send_greeting
        text: "Hey, thanks for the follow! Want my socials?"
        button: {label: "Show me your socials", id: show_socials}
      - type: wait_for_interaction
        button_id: show_socials
        timeout: 12h
      - type: reply
        template: social_links
```

A wait creates a durable step, a correlation key, and an expiry. No worker sleeps while waiting. A button interaction must be verified as a qualifying interaction for that platform. Workflow authors cannot override the policy engine.

## 6. Reach Around integration

Begin with local links. SIMP can use the existing published creator page without changes to Reach Around.

```yaml
links:
  home: https://example.org/creator
  homelab: https://example.org/homelab
integrations:
  reach_around:
    enabled: false
    manifest: https://example.org/.well-known/reach-around.json
    refresh_interval: 1h
```

The proposed next step is a build-time export of explicitly public links from Reach Around's site configuration. Give each destination a stable key independent of its display name.

```json
{
  "version": 1,
  "creator": {"name": "ChiefGyk3D"},
  "links": {
    "home": "https://example.org/creator",
    "homelab": "https://example.org/homelab",
    "github": "https://github.com/ChiefGyk3D"
  }
}
```

- Accept only validated public HTTPS destinations. Restrict manifest fetching to an approved origin, cap response size, and validate the schema before replacing the cache.
- Keep a last-known-good copy for temporary failures. Honor explicit removals on successful refresh. Suppress a send if a required destination is missing and no approved fallback exists.
- Keep Reach Around responsible for public pages, link management, media kits, and click analytics. SIMP owns messaging, consent, automation state, and delivery records.
- Export aggregate counts by platform, campaign, and workflow. Use campaign-level attribution without putting contact IDs or message contents into URLs. Keep databases and credentials separate.
- Allow Hypeman and Stream Daemon to submit authenticated events through the same normalized interface, with source-specific permissions.

## 7. Implementation and repository layout

| Layer | Proposed implementation |
|---|---|
| Application | Python 3.13+, FastAPI, Pydantic, HTTPX, and Typer |
| Configuration | Strict YAML validation, versioned schemas, and restricted template variables |
| Storage | SQLAlchemy, Alembic, PostgreSQL, and SQLite Lite |
| Processing | Database jobs, leases, timers, and transactional outbox |
| Optional distributed processing | Evaluate Valkey and Dramatiq if database contention becomes measurable |
| Administration | CLI first, then SvelteKit and TypeScript backed by the same API |
| Deployment | Docker Compose or Podman, with an optional independent relay |
| Observability | Structured JSON logs, Prometheus, Grafana, and optional OpenTelemetry |

Reuse Reach Around's Python and configuration conventions. Keep deployable roles in one repository with a shared test suite.

| Proposed path | Contents |
|---|---|
| `src/simp/adapters/` | Provider adapters and capability declarations |
| `src/simp/events/`, `src/simp/webhooks/` | Event contracts, verification, and ingestion |
| `src/simp/automations/`, `src/simp/policies/` | Workflow engine, scheduling rules, and eligibility checks |
| `src/simp/database/`, `migrations/` | Models, job leases, repositories, and schema migrations |
| `src/simp/delivery/`, `src/simp/contacts/` | Outbox, delivery attempts, opt-outs, and contact state |
| `src/simp/integrations/` | Reach Around, Hypeman, and Stream Daemon |
| `src/simp/api/`, `src/simp/cli/`, `frontend/` | Operator interfaces |
| `relay/`, `deploy/` | Optional relay implementations, Compose profiles, and dashboards |
| `examples/`, `tests/`, `docs/` | YAML examples, fixtures, recovery tests, platform research, and runbooks |

## 8. Security and privacy defaults

- Verify webhook authenticity before processing. Keep the public receiver separate from administrative endpoints. Scope relay permissions to the required queue and operations.
- Offer OIDC, role-based permissions, and an independently recoverable local administrator with passkey support. Audit workflow edits, credential changes, manual retries, and exports.
- Use distinct credentials for analytics, messaging, and relay access. Restrict access to payloads, encrypt storage and backups, and alert before token expiry.
- Allow only approved template fields and actions. Do not execute user-supplied Python. Treat incoming messages as data and keep arbitrary expressions out of templates.
- Enforce global, account, and workflow pause controls immediately before delivery. Continue recording opt-outs when outbound messaging is paused.
- Keep contacts scoped to each account. Do not merge identities across networks automatically. Provide export and deletion controls. Disable external telemetry by default.

### Suggested retention starting points

| Data | Initial policy |
|---|---|
| Relay payloads | Acknowledge after local commit. Set queue expiry to the outage target within provider limits. |
| Local message text | Purge after processing. Minimize pending payloads and alert on overdue items. |
| Processed event metadata | 7 days, with duplicate keys stored separately |
| Deduplication keys | 90 days or the longest supported replay horizon, whichever is longer |
| Workflow history and failed items | 30 days, excluding unnecessary message text |
| Audit metadata | 90 days |
| Opt-outs and one-time greeting markers | Keep the minimum identifier needed to enforce the preference or rule while applicable |
| Aggregate analytics | Operator-configurable |

Apply retention to logs, queues, exports, and backup rotation as well as the primary database. Warn operators that removing a suppression marker can change future behavior.

## 9. Operations and recovery drills

The dashboard should show connection health, last successful sync, queue age, paused workflows, uncertain sends, and estimated time before buffered events expire. Separate accepted messages from confirmed deliveries. Include a simulator that shows the matched rule, policy decision, rendered reply, and next state without contacting a platform.

| Monitor | Operator response |
|---|---|
| `simp_queue_oldest_event_seconds` and `simp_events_pending` | Compare backlog age and projected drain time with retention and messaging deadlines. |
| `simp_relay_last_sync_timestamp` | Check consumer connectivity and credentials. Alert from outside the homelab so power loss is visible. |
| `simp_events_deduplicated_total` | Investigate repeated provider deliveries or lost acknowledgments. |
| `simp_workflows_waiting` and `simp_messages_expired_total` | Check correlation failures, clock drift, and slow processing. |
| `simp_unknown_deliveries` and `simp_dead_letter_count` | Review uncertain sends separately from known failures. |
| `simp_platform_token_expiry_seconds` | Renew access before an account goes offline. |

Use low-cardinality labels. Keep usernames, contact IDs, and message text out of metrics.

### Backup and restore

Back up configuration, workflow versions, and the database to encrypted off-site storage. Keep secret recovery independent of the application. Choose a backup frequency based on acceptable data loss. The relay may already have deleted events acknowledged after the latest backup.

Restore into an isolated environment with outbound delivery disabled. Verify migrations, restore the latest available suppression records, compare delivery history against provider evidence, and quarantine uncertain actions. Reconcile gaps before resuming sends. Record the actual recovery time and any data loss.

### Required tests before live delivery

| Failure injected | Expected result |
|---|---|
| Database unavailable during intake | No successful acknowledgment before durable acceptance |
| Crash after commit but before relay acknowledgment | Redelivery produces one workflow run |
| Duplicate webhook or repeated button tap | One logical reply for that step |
| Restart while waiting for a selection | The correct workflow resumes without a second greeting |
| Provider accepts a send and the worker crashes | Uncertain attempt is reconciled or held for review |
| Opt-out arrives during a backlog | Pending sends are blocked before replay |
| Platform window closes during downtime | Expired action is suppressed with a recorded reason |
| Relay retention is exceeded | Operator sees a gap and the limits of available history |
| Reach Around is offline | Approved cached or local links work without exposing invalid destinations |
| Old backup is restored | No automatic resend from stale outbox rows |

## 10. Delivery roadmap

| Proposed milestone | Exit criterion |
|---|---|
| v0.1 | Event schema, capability matrix, YAML validation, local simulator, and restart tests work with synthetic events. |
| v0.2 | An authorized Instagram inbound keyword triggers one eligible reply through a persistent outbox. Duplicate and crash tests pass. |
| v0.3 | Optional relay, offline recovery drills, Reach Around manifest, and eligible private comment replies work end to end. |
| v0.4 | Dashboard, authentication, metrics, and operator pause controls are available. |
| v0.5 | Discord and Matrix onboarding demonstrate that the engine works outside Instagram. |
| v0.6–0.8 | Add verified adapters, branching, schedules, and a visual editor that round-trips the same YAML. |
| v0.9–1.0 | Complete multi-account isolation, accessibility, migration guarantees, restore testing, and stable API documentation. |

Track follow-to-DM access independently. Do not promise a release date for a capability controlled by a provider.

## 11. First end-to-end demonstration

Run a synthetic **SOCIALS** event through the relay while the local worker is stopped. Start the worker, commit the event, and simulate a lost acknowledgment. Redeliver the same event. Verify one run, one pending action, and one simulated provider acceptance. Repeat with an expired window and an opt-out. Both should produce zero sends and an explicit suppression reason.

That demonstration validates the main reason to build the system this way. A creator can reboot a server without forgetting a conversation or sending the same welcome twice.

## 12. References

- [Reach Around repository](https://github.com/ChiefGyk3D/Reach-Around) and [site configuration](https://github.com/ChiefGyk3D/Reach-Around/blob/main/docs/config.md)
- [Meta Instagram webhook fields](https://developers.facebook.com/docs/graph-api/webhooks/reference/instagram)
- [Meta messaging rules and limits](https://developers.facebook.com/docs/messenger-platform/send-messages/) and [Instagram messaging changelog](https://developers.facebook.com/documentation/business-messaging/instagram-messaging/changelog/)
- [Meta Graph API rate limits](https://developers.facebook.com/docs/graph-api/overview/rate-limiting/)
- [Manychat Follow to DM beta and eligibility](https://help.manychat.com/en/articles/17741911-follow-to-dm-on-instagram-say-hi-to-new-followers-beta)
- [Cloudflare Queues limits](https://developers.cloudflare.com/queues/platform/limits/) and [HTTP pull consumers](https://developers.cloudflare.com/queues/configuration/pull-consumers/)
