# Event Delivery — Consommation fiable des outbox (M3)

Stratégie commune de consommation des événements M1 (`github_integration`), M2 (`specification`) et M3 (`workflow`, `human_approval`). Voir ADR-0020.

## 1. Responsabilités

**Possède** : enveloppe normalisée, relais d'outbox, inbox par consommateur, leases/fencing, retry/backoff, Dead Letter Queue, recovery, reconciliation, métriques/traces de consommation.

**Ne possède pas** : la sémantique métier des événements, les agrégats workflow/approbation/artefacts, les tables d'outbox des producteurs (chaque producteur les possède et expose un `OutboxSourcePort`), les décisions d'approbation.

## 2. État réel des outbox M1 et M2

| Aspect | M1 `github_integration` | M2 `specification` |
|---|---|---|
| Table(s) | `github_integration.outbox_events` uniquement | `specification.outbox_events` **et** `specification.sdd_events` (append-only), écrits ensemble |
| Événements | `WorkflowRequested.v1` | 8 événements `schema_version="1"` (`ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked`) |
| Payload | camelCase, avec `idempotencyKey` et `correlationId` | snake_case ; `artifact_ref` imbriqué ; souvent sans `scope_id`/`correlation_id` |
| Dispatcheur | absent (`published_at`, `attempts` non utilisés) | absent (`published_at`, `attempts` non utilisés) |
| Source de livraison | `outbox_events` | `outbox_events` **uniquement** (`sdd_events` = journal d'audit) |

Aucune modification fonctionnelle de M1/M2 n'est requise : les colonnes `published_at`/`attempts` existantes sont exploitées par le relais ; les différences sont absorbées par les adaptateurs producteurs.

## 3. Architecture

```mermaid
flowchart LR
    subgraph Producers["Modules producteurs"]
        M1["github_integration\noutbox_events"]
        M2["specification\noutbox_events (+ sdd_events audit)"]
        M3["workflow / human_approval\noutbox_events"]
    end

    subgraph ED["Module event_delivery (schéma eventing)"]
        RELAY["OutboxRelay\nremise transactionnelle"]
        INBOX["InboxService\ninbox_messages"]
        DLQ["DeadLetterService\ndead_letters"]
        SWEEP["Recovery / Reconciliation\nsweeper + requêtes"]
    end

    subgraph Consumers["Consommateurs (handlers métier)"]
        WF["workflow\nWorkflowRequested, Artifact*, Approval* (gates)"]
        BRIDGE["pont SDD\nApproval* (ARTIFACT)"]
    end

    subgraph PG["PostgreSQL (source de vérité)"]
        OUTBOX[("outbox_events des modules")]
        INBOXDB[("eventing.inbox_messages\nrelay_attempts / dead_letters")]
        BIZ[("schemas workflow / approval / specification")]
    end

    M1 --> OUTBOX
    M2 --> OUTBOX
    M3 --> OUTBOX
    RELAY -->|"OutboxSourcePort\n(adaptateur producteur)"| OUTBOX
    RELAY -->|"insertion idempotente\n(handoff)"| INBOX
    INBOX --> INBOXDB
    WF -->|"claim / lease / mark"| INBOX
    BRIDGE --> INBOX
    WF -->|"effets + inbox\nmême transaction"| BIZ
    BRIDGE -->|"commandes SDD\nmême transaction"| BIZ
    DLQ --> INBOXDB
    SWEEP --> INBOXDB
    SWEEP --> OUTBOX
```

## 4. Enveloppe normalisée `EventEnvelope.v1`

```json
{
  "envelopeVersion": "1",
  "sourceModule": "github_integration | specification | workflow | human_approval",
  "eventId": "uuid de la ligne d'outbox source",
  "eventType": "WorkflowRequested | ArtifactApproved | ...",
  "schemaVersion": "1",
  "occurredAt": "2026-12-17T15:00:00Z",
  "aggregateType": "issue_intake | artifact | workflow_run | approval_request",
  "aggregateId": "uuid",
  "idempotencyKey": "clé stable",
  "correlationId": "corrélation résolue",
  "causationId": "eventId parent (optionnel)",
  "payload": { "…payload source inchangé…" }
}
```

Règles : le payload source n'est jamais réécrit. `idempotencyKey` M1 vient de `payload.idempotencyKey` ; pour M2 elle vaut `specification:{eventId}` (les handlers ajoutent leurs clés métier). `correlationId` M1 vient de `payload.correlationId` ; pour M2, fallback `eventId` puis résolution de corrélation métier côté consommateur via le port de lecture SDD (`GetArtifact` → `scopeId` → `WorkflowRun`).

## 5. Cycle de consommation et frontières transactionnelles

```mermaid
sequenceDiagram
    autonumber
    participant Relay as OutboxRelay
    participant Producer as Outbox producteur
    participant Inbox as eventing.inbox_messages
    participant Worker as Worker consommateur
    participant Biz as Agrégat métier + outbox consommateur

    Relay->>Producer: claim_pending (FOR UPDATE SKIP LOCKED)
    Relay->>Inbox: insert (consumer, source, event_id) ON CONFLICT DO NOTHING
    Relay->>Producer: mark_published
    Note over Relay,Inbox: Transaction de remise atomique (outbox + inbox)

    Worker->>Inbox: claim_due (FOR UPDATE SKIP LOCKED) → PROCESSING + lease_owner/expires
    Worker->>Worker: heartbeat (extend lease)
    Worker->>Inbox: vérifier lease + payload/schema
    Worker->>Biz: effets métier + événements sortants
    Worker->>Inbox: mark_processed WHERE lease_owner=worker
    Note over Worker,Biz: Transaction de traitement atomique (métier + inbox + outbox + audit)
    alt erreur transitoire
        Worker->>Inbox: reschedule(next_attempt_at, attempts+1)
    else erreur permanente ou épuisement
        Worker->>Inbox: DEAD_LETTERED + dead_letters
    end
```

- **At-least-once** : un événement peut être remis/traité plusieurs fois ; les effets sont idempotents (unique inbox, clés métier, transitions conditionnelles, contraintes uniques).
- **Fencing** : le worker ne peut confirmer que si `lease_owner` correspond encore ; sinon la transaction métier est annulée. Le heartbeat prolonge le lease pendant un traitement long.
- **Validation** : type/version supportés et payload validés avant tout effet ; événement invalide/incompatible → DLQ (permanent), flux non bloqué.
- **Retry** : backoff exponentiel plafonné + jitter ; `next_attempt_at` persisté ; nombre maximal configurable par consommateur.
- **Rejeu DLQ** : commande opérateur autorisée, idempotente et auditée ; repasse par validation/handler.

## 6. Scénarios de panne et comportement attendu

| # | Scénario | Comportement | Garantie |
|---|---|---|---|
| 1 | Crash avant prise en charge | Outbox non publiée ou inbox non réclamée ; reprise au redémarrage | Aucun effet ; livraison ultérieure |
| 2 | Crash après récupération avant traitement | Lease `PROCESSING` non renouvelé, expire, reclaim | Aucun effet ; retry |
| 3 | Crash pendant le traitement | Transaction métier + inbox annulée ; lease expiré → retry | Aucun effet partiel ; idempotence |
| 4 | Crash après validation métier avant confirmation | Effets + outbox + `PROCESSED` dans la même transaction : tout ou rien | Pas de double effet |
| 5 | Expiration du lease pendant traitement | Le message est repris par un autre worker ; le premier échoue au fencing | Un seul traitement confirme |
| 6 | Livraison simultanée par plusieurs workers | Inbox unique + claim `SKIP LOCKED` : un seul lease actif | Pas de traitement parallèle non maîtrisé |
| 7 | Événement invalide / version de schéma incompatible | DLQ sans effet métier, alerte, flux poursuivi | Isolation, pas de blocage |
| 8 | Défaillance temporaire PostgreSQL | Transactions rollback, retry backoff+jitter | Recovery sans perte |
| 9 | Échec permanent d'un traitement | DLQ immédiate ou après tentatives épuisées ; rejeu possible | Pas de boucle infinie |
| 10 | Redémarrage avec traitements en cours | État uniquement en base ; sweeper reprend outbox non publiée et leases expirés | Aucune dépendance mémoire |

## 7. Recovery et réconciliation

- Sweeper au démarrage et périodique : relance la remise des outbox non publiées, reprend les `PENDING` échus, récupère les `PROCESSING` dont le lease est expiré.
- Réconciliation : requêtes/worker détectant outbox non publiée > seuil, inbox `PENDING` en retard, `PROCESSING` bloqué, leases expirés non repris, DLQ non traitée, workflows actifs sans progression, approbations échues non expirées. Les réparations automatiques sont limitées aux reprises idempotentes ; le reste produit alertes/rapports.

## 8. Observabilité

Logs structurés (`event_id`, `source_module`, `event_type`, `consumer`, `attempt`, `lease_owner`, `correlation_id`, `outcome`), spans OpenTelemetry (`event.relay`, `event.inbox.claim`, `event.consume`), métriques (`outbox_unpublished_count`, `oldest_unpublished_age_seconds`, `inbox_pending_count`, `inbox_processing_oldest_age`, `inbox_retries_total`, `inbox_dead_letters_total`, `lease_expired_total`) et alertes sur seuils (outbox en retard, DLQ, inbox bloquée). Aucun secret ni payload sensible journalisé.

## 9. Tests attendus

Tests unitaires (enveloppe, classification, backoff seedé, fencing), intégration PostgreSQL Testcontainers (unicité inbox, concurrence de claim, rollback, leases, DLQ/rejeu, recovery, réconciliation, scénarios 1–10), architecture (domaine pur, adaptateurs producteurs isolés, aucun accès SQL croisé).
