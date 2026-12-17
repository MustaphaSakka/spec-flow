# Workflow Orchestrator (M3)

Bounded context `workflow` (module cible `src/specflow/workflow/`, schéma PostgreSQL `workflow`). Voir ADR-0021. Propriétaire de l'état et des transitions ; n'exécute aucun agent ni LLM en M3.

## 1. Responsabilités et frontières

- **Possède** : `WorkflowRun`, `WorkflowStep`/`StepAttempt`, table de transitions/gardes, leases d'étapes, commandes d'orchestration, événements de cycle de vie, historique d'exécution.
- **Délègue** : spécification via port applicatif SDD (`CreateScope`, `GetArtifact` en lecture), exécution d'étapes via `StepExecutorPort` (M4), approbations via événements/ports Human Approval.
- **Ne possède pas** : artefacts SDD, décisions d'approbation, code/tests/PR, politiques globales, identités humaines. Aucun accès direct aux tables `specification`, `approval`, `code_repository`, `quality_review`.

## 2. Agrégats et modèle

| Élément | Champs clés | Invariants |
|---|---|---|
| `WorkflowRun` (racine) | `id`, `repositoryId`, `issueNumber`, `sourceIntakeId`, `sourceDeliveryId`, `requestEventId`, `requestIdempotencyKey`, `scopeId`, `state`, `cycle`, `previousWorkflowRunId?`, `revision`, `correlationId`, `policyVersion`, `riskLevel?`, compteurs/limites, `terminalReason?`, timestamps | transitions autorisées uniquement ; états terminaux immuables ; un seul actif par Issue ; cycle monotone ; `scopeId` immuable |
| `WorkflowStep` (entité) | `id`, `stepName`, `state` (`PENDING|LEASED|SUCCEEDED|FAILED|CANCELLED`), `attempt`, `idempotencyKey=(runId,step,attempt)`, `maxAttempts`, `leaseOwner?`, `leaseExpiresAt?`, `nextAttemptAt?`, `lastErrorCode?`, timestamps | au plus un lease actif par étape ; tentative unique par clé ; états terminaux figés |
| `StepAttempt` (entité) | `attemptNumber`, `status`, `startedAt`, `finishedAt?`, `errorType?`, `executorRef?` | append-only, historique non écrasé |

`StepExecutorPort` retourne un résultat normalisé ; l'orchestrateur seul décide de la transition. Sans adaptateur (cas M3), l'étape reste `PENDING` sans faux succès.

## 3. Entrée, unicité et relance

- Consommation de `WorkflowRequested.v1` via Event Delivery (inbox) → création `WorkflowRun` `RECEIVED`, création/récupération du `SpecificationScope` via port SDD (acteur `SYSTEM` autorisé par M2 pour `CreateScope`), persistance `scopeId`, événement `WorkflowStarted` → planification `analyze` (`ANALYZING`).
- Idempotence : unique `request_event_id`, unique `request_idempotency_key` (M1 `github:issue:{repo_id}:{issue_number}`).
- **Unicité active** : index unique partiel `(repository_id, issue_number)` pour `state NOT IN ('COMPLETED','FAILED','CANCELLED')` ; une course concurrente aboutit à un doublon idempotent.
- **Relance (OQ-15 partiel)** : `RerunWorkflow` par mainteneur/opérateur humain uniquement, depuis un état terminal et sans workflow actif ; crée un nouveau cycle `cycle+1` lié (`previousWorkflowRunId`), nouvelle clé `manual-rerun:{previousId}:{cycle}` ; l'ancien cycle reste intact. La réactivation automatique GitHub après terminaison reste ouverte (nécessiterait une évolution M1).

## 4. Machine à états et déclencheurs

Les 17 états et transitions de référence restent ceux de [`docs/workflows/state-machine.md`](../workflows/state-machine.md). M3 précise les déclencheurs événementiels et gardes :

| Événement / commande | État courant attendu | Effet |
|---|---|---|
| `WorkflowRequested.v1` | — (création) | `RECEIVED` → `ANALYZING` ; étape `analyze` planifiée |
| `ArtifactValidated` / `ArtifactApproved` | `AWAITING_*` compatible | Transition vers l'état suivant prévu si artefact du scope correspond et gardes satisfaites |
| `ArtifactSuperseded` / `ArtifactBecameStale` / `ApprovalBindingInvalidated` | workflow actif dépendant de l'artefact | `ESCALATED` avec motif normalisé (pas de poursuite silencieuse) |
| `ApprovalGranted` (cible `WORKFLOW_GATE`) | gate correspondante en attente | Transition de reprise prévue |
| `ApprovalRejected` | gate correspondante en attente | Transition de révision prévue (SPEC→SPECIFYING, PLAN→PLANNING, PR→IMPLEMENTING/PLANNING selon contexte) |
| `ApprovalExpired` / `ApprovalRevoked` | gate correspondante en attente ou approuvée | `ESCALATED` |
| `StepExecutor` résultat normalisé | étape `LEASED` | Le port ne modifie pas l'état ; l'orchestrateur applique la transition/garde |
| `CancelWorkflow` | état non terminal | `CANCELLED` au point sûr, aucune nouvelle étape |
| `RerunWorkflow` | état terminal, aucun actif | Nouveau `WorkflowRun` `RECEIVED` cycle+1 |

Garde générique : l'événement doit être corrélé au bon `WorkflowRun` (scope/artifact resolver pour M2, `workflow_run_id` pour `WORKFLOW_GATE`), correspondre à l'état courant et être idempotent ; un événement inattendu est journalisé et ignoré.

## 5. Étapes, leases, timeouts et reprises

```mermaid
stateDiagram-v2
    [*] --> PENDING: transition planifie l'étape
    PENDING --> LEASED: claim worker (FOR UPDATE SKIP LOCKED)\nlease_owner + lease_expires_at
    LEASED --> LEASED: heartbeat (extend lease)
    LEASED --> SUCCEEDED: résultat normalisé (fencing OK)\n+ tentative enregistrée
    LEASED --> FAILED: erreur permanente / timeout\nou tentatives épuisées
    LEASED --> PENDING: erreur transitoire / lease expiré\nnext_attempt_at (backoff+jitter)
    PENDING --> CANCELLED: annulation
    LEASED --> CANCELLED: point sûr (résultat ignoré)
    SUCCEEDED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
```

- Un worker réclame une étape avec `FOR UPDATE SKIP LOCKED`, obtient un lease, envoie des heartbeats et confirme avec fencing ; la tentative est persistée même en échec.
- Timeouts configurables par tentative/étape/workflow ; dépassement → retry ou escalade/échec selon politique.
- Échec transitoire → retry backoff+jitter borné ; erreur permanente ou tentatives épuisées → `FAILED` ou `ESCALATED` (raison normalisée).
- Reprise après crash : les leases expirés sont récupérés, aucune dépendance à la mémoire de processus ; réconciliation détecte les workflows actifs bloqués et alerte/escalade selon politique.

## 6. Concurrence et transactions

- Chaque mutation s'exécute dans une transaction PostgreSQL : verrou de ligne `WorkflowRun` (ou `UPDATE ... WHERE revision = expected`), mutation agrégat, étape/lease, inbox (`PROCESSED`), outbox, audit.
- Un événement et une commande concurrents sur le même workflow sont sérialisés ; le second observe le nouvel état.
- Contraintes uniques et index partiels empêchent les doubles étapes actives, doubles transitions et doubles workflows actifs.
- Rollback complet en cas d'échec d'écriture : aucun événement, aucune étape, aucun état partiel.

## 7. Événements et outbox

Événements versionnés `schema_version="1"` écrits dans `workflow.outbox_events` dans la transaction de transition : `WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowCompleted`, `WorkflowFailed`, `WorkflowCancelled`. Payload : `workflow_run_id`, `scope_id`, `state`, `previous_state?`, `step_name?`, `attempt?`, `reason_code?`, `correlation_id`, `causation_id?`. Consommés via Event Delivery (at-least-once).

## 8. Persistance logique (`workflow`)

`workflow_runs` (colonnes §2 + index/contraintes uniques partielles), `workflow_steps`, `step_attempts`, `workflow_commands` (idempotence), `workflow_events` append-only, `outbox_events` (mêmes colonnes que M1/M2), audit via `AuditSink`/événements. Aucune table des autres modules.

## 9. Observabilité et tests attendus

Logs/traces (`workflow.transition`, `workflow.step.execute`) avec `workflow_run_id`, `step_name`, `attempt`, `correlation_id`, états source/cible, cause ; métriques d'états actifs, durée, escalades, retries, workflows bloqués ; alertes sur workflows actifs sans progression > seuil. Tests : domaine/transitions/refus, idempotence intake/événements, concurrence/optimistic locking, unicité active, étapes/leases/timeouts, scénarios de panne 1–10, relance, outbox, architecture.
