# ADR-0021 — Workflow Orchestrator déterministe et durable

- **Statut** : Accepté (M3 cadrage)
- **Date** : 2026-12-17

## Contexte

M0 a défini la machine à états et le principe d'orchestrateur propriétaire de l'état ; M1 produit `WorkflowRequested.v1` sans consommateur ; M2 produit les événements d'artefacts et attend un client pour les portes d'approbation. Il faut un module `workflow` qui crée les exécutions, consomme les événements de manière idempotente, gère les étapes, timeouts, reprises et relances, sans exécuter d'agents ni de LLM en M3.

## Décision

- Créer le module hexagonal `workflow` (schéma `workflow`) propriétaire de `WorkflowRun`, `WorkflowStep`, `StepAttempt` et des transitions ; il reste le seul à muter l'état.
- **Intake** : consommer `WorkflowRequested.v1` via Event Delivery, créer `WorkflowRun` `RECEIVED`, créer/retrouver le `SpecificationScope` via le port applicatif SDD, persister `scopeId` et `correlationId`.
- **Unicité** : contrainte unique partielle PostgreSQL `(repository_id, issue_number)` pour les états actifs ; un doublon concurrent aboutit en doublon idempotent.
- **Machine à états** : les 17 états M0, transitions et gardes explicites ; réactions aux événements M2 (`ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`) et aux événements Human Approval (`WORKFLOW_GATE` pour les gates ; `ApprovalRejected`/`ApprovalExpired`/`ApprovalRevoked` pour les cibles `ARTIFACT` en complément de `ArtifactApproved`) ; toute obsolescence/invalidation d'un artefact requis mène à `ESCALATED` ; aucune poursuite silencieuse.
- **Étapes** : états `PENDING/LEASED/SUCCEEDED/FAILED/CANCELLED`, tentatives numérotées, clé `(run, step, attempt)`, leases avec `lease_epoch` monotone vérifié au commit, heartbeat/expiration, timeouts, retries bornés avec backoff/jitter, `StepExecutorPort` délégué (aucun agent/LLM en M3 ; sans exécuteur l'étape reste en attente).
- **Concurrence et transaction** : verrou par workflow (ligne/optimiste), transition + étape + inbox + outbox + audit dans une transaction PostgreSQL ; corrélation M2 résolue via port de lecture et cache immuable `artifact_scope_index` (1 requête par artefact).
- **Relance (OQ-15 partiel)** : commande humaine autorisée `RerunWorkflow` depuis un état terminal, créant un nouveau cycle lié (`cycle+1`, `previousWorkflowRunId`) ; la réactivation automatique depuis GitHub après terminaison reste hors M3 (OQ-15).
- **Frontières** : aucun accès direct aux schémas `specification`/`approval`/`code_repository`/`quality_review` ; pas de LLM, pas d'agent, pas de création de PR en M3.

## Alternatives considérées

1. **Orchestration pilotée par les agents ou un framework de graphes** : contredit ADR-0002 et rendrait l'état non déterministe ; rejeté.
2. **Un workflow par événement sans unicité active** : risques de doubles exécutions pour une même Issue ; rejeté au profit de la contrainte partielle.
3. **Relance par mutation du workflow terminal** : altère l'historique et l'audit ; rejeté au profit d'un nouveau cycle lié.
4. **Réactions directes aux tables SDD/approval** : viole les frontières ; rejeté au profit d'événements et de ports de lecture.
5. **Implémenter les exécuteurs d'agents en M3** : hors périmètre, introduit LLM/sandbox ; rejeté.

## Conséquences

**Positives** : reprise fiable, unicité par Issue, historique complet en cycles, séparation nette orchestration/spécification/approbation, extinction des doubles effets, corrélation M2 bornée par cache.

**Négatives / risques** : complexité des leases/timeouts et de la table de déclenchement ; sans `StepExecutor` réel en M3, les étapes cognitives restent en attente (M4) ; la réactivation automatique GitHub reste bloquée par OQ-15.

## Références

- [`docs/architecture/workflow-orchestrator.md`](../architecture/workflow-orchestrator.md)
- [`docs/workflows/state-machine.md`](../workflows/state-machine.md)
- [`ADR-0002`](0002-orchestrateur-deterministe.md), [`ADR-0020`](0020-event-delivery-at-least-once-inbox-leases.md)
