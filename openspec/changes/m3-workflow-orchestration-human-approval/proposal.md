# Proposal — M3 : Workflow Orchestration & Human Approval

## Why

M1 produit `WorkflowRequested.v1` dans son outbox sans consommateur ; M2 produit huit événements de cycle de vie d'artefacts dans son outbox sans dispatcheur et expose un port `ApprovalGateway` sans implémentation réelle. Aucun état de workflow n'existe encore, aucune stratégie commune ne garantit la consommation fiable de ces outbox, et les validations humaines ne sont ni persistées, ni expirées, ni révoquées.

M3 pose les fondations de l'**orchestration déterministe** et de la **gestion des validations humaines** : consommation fiable et idempotente des événements M1/M2, machine à états durable, étapes avec leases/reprises, et bounded context `Human Approval` indépendant du SDD Engine et de l'orchestrateur. Aucun agent IA, LLM, exécution de code ou création de PR n'est implémenté.

## What Changes

- Créer le support transverse **`Event Delivery`** : relais d'outbox (M1, M2, M3) vers inbox transactionnelle par consommateur, envelope d'événement normalisée, leases avec fencing, retry exponentiel avec jitter, Dead Letter Queue, recovery et reconciliation, métriques/alertes. Garantie at-least-once et effets métier idempotents — jamais de promesse exactly-once.
- Étendre le bounded context **`Workflow Orchestrator`** (`workflow`) : consommation idempotente de `WorkflowRequested.v1`, création de `WorkflowRun` et liaison au `SpecificationScope`, machine à états déterministe (17 états M0), étapes/attempts/leases, timeouts et blocages, concurrence par Issue (un seul workflow actif), relance explicite après échec/annulation/terminaison sous forme de nouveau cycle, événements outbox et audit.
- Définir le bounded context **`Human Approval`** (`human_approval`) : demandes liées à une cible exacte (`ArtifactRef` ou gate de workflow), décisions `APPROVED`/`REJECTED`, expiration planifiée, révocation, authenticité/autorisation via ports d'identité et de politique, historique/audit, événements `ApprovalRequested`/`ApprovalGranted`/`ApprovalRejected`/`ApprovalExpired`/`ApprovalRevoked`.
- Définir les contrats d'intégration M1↔M3, M2↔M3, Workflow↔Human Approval et le pont SDD↔Human Approval sans dépendance directe entre domaines : adaptation des deux outbox hétérogènes, résolution de corrélation des événements M2 avec cache local, consommation des décisions via les commandes de M2.
- **Extension additive M2 acceptée (ADR-0024, exception autorisée à la non-modification fonctionnelle de M2)** : commande `ExpireApprovalBinding` pour préserver la sémantique `EXPIRED` lors d'une expiration post-approbation, avec distinction stricte `EXPIRED`/`REVOKED`, commandes/schémas/payloads existants inchangés et tests de non-régression définis.
- Définir la persistance PostgreSQL (`eventing`, `workflow`, `human_approval`), l'observabilité (logs, traces OTel, métriques de lag/retry/DLQ, alertes) et les scénarios de panne/reprise.
- Recommander un découpage de M3 en deux incréments livrables dans la même proposition : **M3.1 Event Delivery + Workflow Orchestrator**, puis **M3.2 Human Approval + intégration SDD/workflow**.

**Hors périmètre M3** : agents IA, appels LLM, exécution de code/tests, Pull Requests, API HTTP/UI publiques (contrats applicatifs et workers uniquement), archivage M1/M2, et toute modification fonctionnelle de M1/M2.

## Capabilities

### New Capabilities

- `event-delivery`: consommation fiable des outbox M1/M2/M3 via inbox transactionnelle, leases, retry, DLQ, recovery, reconciliation et observabilité.

### Modified Capabilities

- `workflow-orchestration`: exigences détaillées d'orchestration M3 (intake `WorkflowRequested.v1`, unicité active par Issue, étapes/leases avec jeton de fencing, transitions déclenchées par événements SDD/approbation sans contrôle LLM, corrélation M2 mise en cache, relance, reprise, outbox, audit).
- `human-approval`: exigences détaillées M3 (bounded context indépendant, cycle de vie des demandes, décisions, expiration/révocation, identité/autorisation par ports, politiques versionnées, historique/audit, événements et intégration SDD via port sans couplage).
- `specification-management`: extension additive M3 `ExpireApprovalBinding` (ADR-0024 acceptée, exception autorisée ; prérequis explicite de M3.2) pour l'expiration explicite d'une liaison `VALID` en statut `EXPIRED` avec événement `ApprovalBindingInvalidated(status=EXPIRED)`.

## Impact

- OpenSpec : nouvelle proposition `m3-workflow-orchestration-human-approval` ; nouveau delta `event-delivery` ; deltas ajoutés à `workflow-orchestration` et `human-approval`.
- Documentation : nouveaux `docs/architecture/event-delivery.md`, `docs/architecture/workflow-orchestrator.md`, `docs/architecture/human-approval.md` ; mises à jour bounded contexts, langage ubiquitaire, modèle de domaine, overview/C4, open-questions, requirements, roadmap, README, ADR-0020 à ADR-0024.
- Aucun code, aucune migration, aucun endpoint, aucun worker ne sont créés pendant ce cadrage ; aucun fichier M1/M2 n'est modifié.
- Dépendances : contrats et outbox M1 (`WorkflowRequested.v1`) et M2 (`Artifact*`, `ApprovalGateway`) consommés tels quels ; prérequis ouverts OQ-03, OQ-04, OQ-05, OQ-06, OQ-17 à OQ-20.
