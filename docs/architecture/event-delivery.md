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
        INBOX["InboxWorker / InboxWorkerStore\ninbox_messages"]
        DLQ["dead_letters + replay_commands\n+ eventing.audit_log"]
        SWEEP["MaintenanceRunner\nEventDeliveryMaintenanceService"]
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

Tables du schéma `eventing` (migration `0003_m3_1_eventing_workflow`) : `inbox_messages` (inbox par consommateur, unicité `(consumer_name, source_module, source_event_id)`), `dead_letters` (DLQ), `relay_attempts` (backoff/plafond du relais), `subscriptions` (souscriptions), `replay_commands` (idempotence des rejeux liée à `(dead_letter_id, actor_id)`), `audit_log` (audit append-only des rejeux et refus). Aucune table des schémas `github_integration` ou `specification` n'est possédée par Event Delivery ; les outbox productrices sont lues via `OutboxSourcePort` sur la connexion du relais.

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

Règles : le payload source n'est jamais réécrit. `idempotencyKey` M1 vient de `payload.idempotencyKey` ; pour M2 elle vaut `specification:{eventId}` (les handlers ajoutent leurs clés métier). `correlationId` M1 vient de `payload.correlationId` ; pour M2, `scope_id` est extrait en priorité s'il est présent (`ArtifactVersionCreated`, `ExternalReferenceLinked`) dans l'enveloppe, sans modifier le payload. Si le scope n'est pas fourni, le consommateur résout `artifact_id → scope_id` via le port de lecture SDD (`GetArtifact`) et met en cache le mapping dans `workflow.artifact_scope_index` (une lecture par artefact). Un événement M2 portant explicitement `scope_id` n'appelle jamais `GetArtifact`. Les événements M3 incluent `correlation_id`/`causation_id` dans leur payload.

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
    Note over Relay,Inbox: Une seule transaction PostgreSQL (connexion partagée par les adaptateurs) : aucun commit autonome

    Worker->>Inbox: claim_due (FOR UPDATE SKIP LOCKED) → PROCESSING, lease_epoch++, lease_owner, expires
    Worker->>Worker: heartbeat (extend lease_expires_at, jamais lease_epoch)
    Worker->>Inbox: vérifier payload/schema
    Worker->>Biz: effets métier + événements sortants (même transaction)
    Worker->>Inbox: mark_processed WHERE id AND status=PROCESSING AND lease_owner AND lease_epoch (dernière instruction)
    alt aucune ligne mise à jour
        Worker->>Worker: LeaseLostError → rollback de toute la transaction (métier + outbox + inbox)
    end
    Note over Worker,Biz: Transaction de traitement atomique (métier + inbox + outbox + audit)
    alt erreur transitoire
        Worker->>Inbox: reschedule(next_attempt_at, attempts+1)
    else erreur permanente ou épuisement
        Worker->>Inbox: DEAD_LETTERED + dead_letters
    end
```

- **At-least-once** : un événement peut être remis/traité plusieurs fois ; les effets sont idempotents (unique inbox, clés métier, transitions conditionnelles, contraintes uniques). Toute purge est désactivée par défaut jusqu'à validation de la politique de rétention (OQ-06 : aucune durée arbitraire définie en M3).
- **Preuve de la transaction de remise** : le relais lit un lot d'outbox via l'adaptateur producteur avec `FOR UPDATE SKIP LOCKED`, insère les entrées d'inbox (`ON CONFLICT DO NOTHING`) et met à jour `published_at` dans une **seule transaction PostgreSQL** via une connexion partagée par les adaptateurs (le producteur ne commit jamais seul). Crash avant commit → rollback complet (ni inbox ni `published_at`), remise rejouée ; crash après commit → les deux visibles ensemble ; rejeu après réponse incertaine → conflits uniques ignorés, `mark_published` idempotent. Les lignes M1/M2 existantes avec `published_at IS NULL` constituent un backlog à rattraper ; M1 n'ayant pas d'index sur `published_at`, le relais lit par lots bornés (index additif optionnel hors M3).
- **Fencing (jeton monotone)** : chaque claim incrémente `lease_epoch` ; le worker exécute ses effets métier dans une transaction qui se termine par `UPDATE eventing.inbox_messages SET status='PROCESSED' ... WHERE id=:id AND status='PROCESSING' AND lease_owner=:owner AND lease_epoch=:epoch`. Si le lease a été repris (epoch supérieur), aucune ligne n'est modifiée : le worker lève `LeaseLostError` et rollback l'ensemble (agrégats, outbox, inbox). Si le worker détient encore le verrou de ligne inbox, un claim concurrent attend la fin de la transaction. Preuve : aucun effet métier n'est visible sans confirmation conditionnelle réussie. Le heartbeat prolonge uniquement `lease_expires_at`.
- **Validation** : type/version supportés et payload validés avant tout effet ; événement invalide/incompatible → DLQ (permanent), flux non bloqué.
- **Retry** : backoff exponentiel plafonné + jitter ; `next_attempt_at` persisté ; nombre maximal configurable par consommateur.
- **Relais et échecs** : avant chaque remise, le relais vérifie `relay_attempt_is_due()` et les sources filtrantes écartent les événements dont `next_attempt_at` est futur ou dont `attempts >= max_attempts`. Une erreur transitoire incrémente `relay_attempts.attempts` et fixe `next_attempt_at` (backoff). Une erreur permanente ou l'épuisement de `max_attempts` transfère l'événement vers l'inbox en statut `DEAD_LETTERED` + `dead_letters` pour les consommateurs abonnés, marque `published_at` dans la même transaction terminale (ou marque publié s'il n'y a aucun abonné) et alerte via `relay_attempts_exhausted`.
- **Rejeu DLQ** : commande opérateur autorisée, idempotente et auditée ; chaque clé d'idempotence est liée à `(dead_letter_id, actor_id)` — une réutilisation pour une autre DLQ ou un autre acteur lève un conflit explicite. Les refus d'acteur non autorisé sont persistés dans `eventing.audit_log` (`dead_letter_replay_rejected`) et repassent par validation/handler après rejeu autorisé (`dead_letter_replayed`).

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

- Sweeper au démarrage et périodique : `MaintenanceRunner` (`src/specflow/workflow/bootstrap/maintenance.py`), démarré par le runtime avec intervalles configurables et arrêt propre, sérialise les cycles (verrou non bloquant) et déclenche relais, consommation inbox, recovery des leases expirés, exécution d’étapes et réconciliation. Un crash ou une erreur d’opération est journalisé sans arrêter la boucle.
- Réconciliation : requêtes/worker détectant outbox non publiée > seuil, inbox `PENDING` en retard, `PROCESSING` bloqué, leases expirés non repris, DLQ non traitée, workflows actifs sans progression, approbations échues non expirées. Les réparations automatiques sont limitées aux reprises idempotentes ; le reste produit alertes/rapports.

## 8. Observabilité

Logs structurés (`event_id`, `source_module`, `event_type`, `consumer`, `attempt`, `lease_owner`, `correlation_id`, `outcome`), **traces OpenTelemetry techniques** via `opentelemetry-api` (`event.relay`, `event.inbox.claim`, `event.consume`) portant `correlation_id`, `event_id`, `lease_epoch`, `outcome`, et métriques (`outbox_unpublished_count`, `oldest_unpublished_age_seconds`, `inbox_pending_count`, `inbox_processing_expired_leases`, `inbox_retries_total`, `inbox_dead_letters_total`, `workflow_step_leases_recovered_total`, `workflows_duration_exceeded_total`, `maintenance_cycles_total`) et alertes sur seuils (outbox en retard, DLQ, inbox bloquée). Aucun secret ni payload sensible n'est journalisé ni attaché aux spans. Les spans OTel sont réservés à l'observabilité **technique** ; l'observabilité IA (prompts, traces LLM, évaluations) reste séparée et rattachée à Langfuse lors des jalons d'agents (aucune dépendance Langfuse en M3.1).

## 9. Rétention et exploitation (OQ-06 — décision préalable à la production)

**Aucune durée de rétention n'est fixée par M3.** La rétention reste une décision ouverte préalable à la mise en production. **Toute purge automatique est interdite tant que la politique de rétention n'est pas validée.**

Informations nécessaires pour arbitrer les durées :
- volumes actuels et taux de croissance par table (`outbox_events`, `inbox_messages`, `dead_letters`, `relay_attempts`, workflow, approbations, audit) ;
- fenêtre maximale de rejeu/relance/indisponibilité du relais et dérive d'horloge tolérée ;
- obligations d'audit, de conformité et durées légales ; classification des données et PII (identités d'approbateurs) ;
- coût de stockage, capacités d'archivage et de restauration (RPO/RTO), SLA de traitement des DLQ ;
- propriétaire, outil, périodicité et procédure de validation de toute purge/archivage.

Contraintes minimales (indépendantes des durées) :

| Élément | Décision minimale requise | Invariant |
|---|---|---|
| Outbox publiées M1/M2/M3 | Fenêtre de rétention ≥ fenêtre maximale de rejeu/relance + marge de dérive d'horloge | Ne jamais purger une ligne `published_at IS NULL` |
| Inbox `PROCESSED` | Rétention ≥ rétention outbox publiée + marge doublons tardifs | Ne jamais purger `PENDING`/`PROCESSING` ; conserver assez longtemps pour dédupliquer tout rejeu |
| `dead_letters` | Non résolues conservées jusqu'à triage ; résolues selon SLA | Rejeu audité, payload conservé pour diagnostic |
| `relay_attempts` | Purge après publication ou fenêtre définie | Aucun impact sur dedupe |
| Workflow (runs/steps/attempts/events) | Rétention alignée audit/conformité ; jamais de suppression d'un workflow actif | Historique des cycles terminés consultable sur la durée définie |
| Approvals (requests/decisions/history) | Rétention alignée audit/conformité ; identités minimales (PII) | Décisions et révocations traçables ; aucune suppression non auditée |
| Logs / traces / métriques | Durée plus courte que l'audit | Expurgation des secrets/PII |
| Archivage / sauvegardes | Propriétaire, outil, périodicité, restauration testée | Restauration cohérente inbox/outbox/workflow/approval |

## 10. Tests attendus

Tests unitaires (enveloppe, classification, backoff seedé, fencing), intégration PostgreSQL Testcontainers (unicité inbox, concurrence de claim, rollback, leases, DLQ/rejeu, recovery, réconciliation, scénarios 1–10), architecture (domaine pur, adaptateurs producteurs isolés, aucun accès SQL croisé).
