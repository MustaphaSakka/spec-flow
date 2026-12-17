# Bounded Contexts

SpecFlow est modélisé en **Domain-Driven Design**. Le domaine est découpé en huit bounded contexts métier/support et deux contextes transverses. Chaque bounded context correspond à un module du monolithe et à une capacité OpenSpec.

## Vue d'ensemble

| Bounded context | Classification | Capacité OpenSpec | Responsabilité principale |
|---|---|---|---|
| **Workflow** | Core domain | `workflow-orchestration` | Orchestrateur déterministe M3 : cycle de vie d'un workflow Issue → PR, machine à états, étapes/leases, reprise, relance |
| **Specification** | Core domain | `specification-management` | Production SDD Engine : catalogue et artefacts canoniques, cycle de vie, validation multi-niveaux, traçabilité, liaisons d'approbation |
| **Agent Execution** | Supporting | `agent-execution` | Invocation contrôlée des agents, outils, sorties structurées, traçabilité |
| **Human Approval** | Supporting | `human-approval` | Bounded context autonome : demandes typées, décisions humaines, expiration, révocation, politiques/identité par ports |
| **Code Repository** | Supporting | `code-repository` | Intégration GitHub, espaces de travail isolés, branches, PR |
| **Quality & Review** | Supporting | `quality-review` | Preuves de tests, revue, portes qualité, traçabilité des exigences |
| **GitHub Integration** | Supporting (entrant) | `github-integration` | Réception sécurisée des webhooks GitHub, activation des Issues, normalisation, préparation `WorkflowRequested` |
| **Event Delivery** | Supporting transverse | `event-delivery` | Relais outbox M1/M2/M3, inbox transactionnelle, leases/fencing, retry, DLQ, recovery, reconciliation |
| **Governance** | Supporting transverse | `governance-security` | Politiques d'outils, classification de risque, décisions de politique, audit |
| **Observability & Evaluation** | Supporting transverse | `observability-evaluation` | Traces, métriques, coûts, versionnement des prompts, évaluation |

**Core domain** : le Workflow et la Specification portent la valeur différenciante de SpecFlow (orchestration déterministe et pilotage par la spécification) et concentrent l'effort de modélisation. Les autres contextes sont des fournisseurs nécessaires, plus standardisables.

## Context Map

```mermaid
flowchart LR
    subgraph Core["Core Domain"]
        WF["Workflow"]
        SPEC["Specification\n(Production SDD Engine)"]
    end
    subgraph Supporting["Supporting"]
        AE["Agent Execution"]
        HA["Human Approval"]
        CR["Code Repository"]
        QR["Quality &amp; Review"]
        GI["GitHub Integration"]
        ED["Event Delivery"]
    end
    subgraph Transverse["Transverse"]
        GOV["Governance"]
        OBS["Observability &amp; Evaluation"]
    end

    WF -->|"ports (customer-supplier)<br/>Core → Supporting"| AE
    WF -->|"ports (customer-supplier)"| SPEC
    SPEC -.->|"événements Artifact* (outbox, M3+)"| WF
    WF -->|"ports (customer-supplier)"| HA
    WF -->|"ports (customer-supplier)"| CR
    WF -->|"ports (customer-supplier)"| QR
    WF -->|"Port PolicyEvaluator"| GOV
    SPEC -->|"références par IDs/hashes"| HA
    AE -->|"PolicyDecision"| GOV
    HA -->|"vérifie PolicyRule"| GOV
    QR -->|"PolicyDecision (portes)"| GOV
    CR -->|"vérifie politique d'écriture"| GOV
    GI -->|"vérifie registre / politique"| GOV
    GI -.->|"WorkflowRequested.v1 (outbox)"| ED
    SPEC -.->|"Artifact* / Approval* (outbox)"| ED
    ED -->|"inbox idempotente (at-least-once)"| WF
    ED -->|"inbox décisions / pont"| HA
    ED -.->|"pont Approval* ARTIFACT"| SPEC

    WF -.->|"traces / événements<br/>(OpenTelemetry, outbox)"| OBS
    AE -.->|"traces / coûts"| OBS
    GOV -.->|"décisions auditées"| OBS
```

**Légende des relations :**
- **Customer-supplier** : `Workflow` est client des services applicatifs publiés par les autres contextes ; chaque contexte fournisseur publie un contrat stable et ne connaît pas l'état interne du workflow.
- **Published language (événements)** : les faits métier (`ArtifactApproved`, `TestsExecuted`, etc.) circulent via des événements versionnés et nommés ; les consommateurs sont découplés.
- **Shared kernel minimal** : uniquement des types d'identifiants (`WorkflowRunId`, `ArtifactId`, `ApprovalId`), l'horodatage (`Clock`) et des enums de risque. Aucune entité partagée.
- **Governance** est consulté via une interface de politique pure (`PolicyEvaluator`) ; l'audit est alimenté par des événements de tous les contextes.

## Détail des contextes

### 1. Workflow — Workflow Orchestrator (Core, M3)

- **Problème** : garantir qu'un changement progresse de manière fiable et prévisible, avec suspension/reprise, sans qu'un agent ou un LLM ne décide de son propre enchaînement.
- **Possède** : `WorkflowRun` (états, cycles, scope lié, compteurs, limites), `WorkflowStep`/`StepAttempt` (leases, tentatives, timeouts), la table de transitions et gardes, les commandes d'orchestration (`CancelWorkflow`, `RerunWorkflow`), les événements de cycle de vie et l'historique.
- **Ne possède pas** : le contenu/génération des artefacts, les décisions d'approbation, l'identité des humains, les résultats de tests, le code/PR, les données GitHub.
- **Frontières** : seul propriétaire de l'état ; consomme `WorkflowRequested.v1`, les événements SDD `Artifact*` et les événements Human Approval de type `WORKFLOW_GATE` via inbox ; délègue l'exécution des étapes à `StepExecutorPort` (M4) ; aucun LLM/agent/PR en M3.
- **Événements clés** : `WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowCompleted`, `WorkflowFailed`, `WorkflowCancelled`.
- **Détails** : [`workflow-orchestrator.md`](../architecture/workflow-orchestrator.md), [`event-delivery.md`](../architecture/event-delivery.md), ADR-0021.

### 2. Specification (Core — Production SDD Engine)

- **Problème** : porter la source de vérité documentaire du SDD (indépendante d'OpenSpec) avec un modèle canonique, un cycle de vie déterministe, une validation multi-niveaux et une traçabilité vérifiable exigence → preuve.
- **Possède** : le catalogue versionné d'artefacts et profils (`PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`), les `Artifact`/`ArtifactVersion` immuables et leur cycle `DRAFT → VALIDATED → APPROVED → SUPERSEDED`, le format canonique et les hashes, les `ValidationReport`, les `ApprovalBinding` (référence aux décisions humaines/politiques), le graphe `TraceLink`/`ExternalReference`, la fraîcheur/obsolescence (`STALE`).
- **Ne possède pas** : l'authentification et les décisions humaines (`Human Approval`), l'état et les transitions de workflow (`Workflow`), les politiques globales/audit chaîné (`Governance`), le code/branches/PR (`Code Repository`), les tests/preuves (`Quality & Review`), l'analyse sémantique LLM (adaptateur via port, consultatif uniquement).
- **Frontières** : les agents utilisent des services applicatifs explicites avec acteur/provenance/idempotence et ne modifient jamais directement la persistance ; l'approbation d'un artefact est distincte de la validation d'une transition de workflow ; le moteur émet des événements versionnés (outbox) sans toucher `WorkflowRun`.
- **Événements clés** : `ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked`.
- **Détails** : [`sdd-engine.md`](../architecture/sdd-engine.md), [`sdd-artifacts.md`](../specifications/sdd-artifacts.md), ADR-0015 à ADR-0019.

### 3. Agent Execution (Supporting)

- **Problème** : exécuter des tâches cognitives LLM avec des contrats, des outils bornés et une traçabilité complète.
- **Possède** : `AgentInvocation`, les `ToolCall`, les politiques d'outils effectives, les sorties structurées candidates, la télémétrie d'invocation.
- **Ne possède pas** : les transitions d'état, la décision de lancer une étape, l'approbation, l'écriture GitHub directe.
- **Événements clés** : `AgentInvocationRequested`, `AgentInvocationCompleted`, `AgentInvocationFailed`, `ToolCallDenied`.

### 4. Human Approval (Supporting, M3)

- **Problème** : recueillir des décisions humaines contestables et vérifiables, liées à une cible exacte (version d'artefact ou porte de workflow), avec expiration, révocation et séparation des statuts.
- **Possède** : `ApprovalRequest` (cible `ARTIFACT` ou `WORKFLOW_GATE`, politique versionnée, échéance), `ApprovalDecision`, `ApprovalHistoryEntry`, expiration planifiée, révocation, autorisations d'approbateurs via ports.
- **Ne possède pas** : l'identité réelle des humains (port d'identité externe), les seuils de risque globaux (Governance/port de politique), l'état du workflow (Workflow), le statut/décision de conformité d'un artefact (Specification Management).
- **Frontières** : adaptateur `ApprovalGateway` pour le SDD Engine et pont événementiel idempotent vers ses commandes existantes ; aucune écriture dans les schémas `specification`/`workflow` ; agents jamais approbateurs ; OQ-04/OQ-05 non tranchées (ports + adaptateurs de test/config).
- **Événements clés** : `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked`.
- **Détails** : [`human-approval.md`](../architecture/human-approval.md), ADR-0022.

### 5. Code Repository (Supporting)

- **Problème** : interagir avec GitHub sans jamais exposer le dépôt à des écritures non contrôlées.
- **Possède** : `RepositoryWorkspace` (espace isolé, branche, commit), `PullRequestRecord`, la réconciliation GitHub, le nettoyage.
- **Ne possède pas** : le contenu sémantique du changement (Spécification/Qualité), la décision de créer une PR (Workflow).
- **Événements clés** : `WorkspacePrepared`, `CommitRecorded`, `WorkspaceCleaned`, `PullRequestCreated`, `PullRequestReconciled`.

### 6. Quality & Review (Supporting)

- **Problème** : produire des preuves vérifiables que le changement respecte la spécification et les standards du dépôt.
- **Possède** : `EvidenceBundle` (exécutions de tests, couverture, environnement, commit), `ReviewReport` (constats localisés, conclusion), l'évaluation des portes qualité.
- **Ne possède pas** : la politique des seuils (Governance), la création de PR, la fusion.
- **Événements clés** : `TestsExecuted`, `EvidenceRecorded`, `ReviewCompleted`, `QualityGateEvaluated`, `QualityGateFailed`.

### 7. GitHub Integration (Supporting, M1)

- **Problème** : recevoir de manière fiable et sécurisée les événements GitHub issus d'Issues, décider de leur activation et préparer la création d'un workflow sans dépendre de l'orchestrateur.
- **Possède** : `WebhookDelivery` (idempotence des livraisons), `IssueIntake` (snapshot normalisé et décision d'activation), `RegisteredRepository` (registre de dépôts configuré), l'évaluation de la politique d'activation et l'écriture du contrat `WorkflowRequested.v1` dans son outbox.
- **Ne possède pas** : l'état du workflow (`WorkflowRun`), la création de celui-ci, l'accès sortant à l'API GitHub, l'authentification des humains.
- **Frontières** : traite tout contenu GitHub comme non fiable ; ne crée aucun `WorkflowRun` en M1 ; communique avec `Workflow` uniquement par l'événement durable `WorkflowRequested.v1` (consommé à partir de M2). Voir ADR-0012 et ADR-0013.
- **Événements clés** : `IssueIntakeRecorded`, `WorkflowRequested` (outbox), `WebhookDeliveryRejected`.
- **Capacité OpenSpec** : `github-integration`.

### 8. Governance (Transverse)

- **Problème** : centraliser les politiques de risque, d'outils et de portes pour garantir un comportement homogène et auditable.
- **Possède** : définitions de politiques versionnées, classification de risque, `PolicyDecision`, journal d'audit append-only, classification des données.
- **Ne possède pas** : l'exécution des actions gardées, ni le déroulement du workflow.
- **Événements clés** : `PolicyDecisionRecorded`, `ToolPolicyViolation`, `AuditEntryAppended`.

### 9. Observability & Evaluation (Transverse)

- **Problème** : rendre le système mesurable, débogable et améliorable sans polluer le domaine.
- **Possède** : traces OpenTelemetry, métriques, logs structurés expurgés, registre de prompts versionnés, jeux d'évaluation et résultats.
- **Ne possède pas** : l'état métier ; consomme des événements et de la télémétrie en lecture seule.

### 10. Event Delivery (Supporting transverse, M3)

- **Problème** : consommer de façon fiable les outbox M1/M2/M3 sans broker, avec livraison at-least-once, effets idempotents et reprise après incident.
- **Possède** : enveloppe normalisée `EventEnvelope.v1`, relais d'outbox, inbox centralisée (`eventing.inbox_messages`), leases/fencing, retry backoff+jitter, Dead Letter Queue, recovery, reconciliation, métriques/alertes de consommation.
- **Ne possède pas** : la logique métier des événements, les agrégats workflow/approbation/artefacts, les tables d'outbox productrices (chaque producteur expose un `OutboxSourcePort`).
- **Frontières** : `sdd_events` M2 reste un journal d'audit, l'outbox est l'unique source de livraison ; aucun accès SQL direct aux tables des modules ; les handlers consommateurs sont dans leurs modules.
- **Détails** : [`event-delivery.md`](../architecture/event-delivery.md), ADR-0020.

## Règles d'intégration

1. Un module n'accède jamais aux tables d'un autre module ; il passe par un **port applicatif publié** ou un **événement**.
2. Les contrats inter-modules utilisent des **identifiants et hashes** (`ArtifactRef = {id, version, hash}`), jamais une référence à une entité interne.
3. Les transitions de workflow ne dépendent jamais de détails d'adaptateurs (GitHub, LLM, sandbox) : uniquement des résultats normalisés par les ports.
4. `Workflow` ne connaît pas les noms de modèles LLM ni les concepts GitHub bruts : il manipule des résultats métier (`AgentResult`, `PullRequestRef`).
5. Toute décision de politique est auditable et reproductible à partir de la version de politique utilisée et des données d'entrée.
6. Les événements métier sont versionnés (`schema_version`) ; un changement incompatible crée une nouvelle version.
