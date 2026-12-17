# Bounded Contexts

SpecFlow est modélisé en **Domain-Driven Design**. Le domaine est découpé en sept bounded contexts métier/support et deux contextes transverses. Chaque bounded context correspond à un module du monolithe et à une capacité OpenSpec.

## Vue d'ensemble

| Bounded context | Classification | Capacité OpenSpec | Responsabilité principale |
|---|---|---|---|
| **Workflow** | Core domain | `workflow-orchestration` | Cycle de vie déterministe d'un workflow Issue → PR, machine à états, reprise |
| **Specification** | Core domain | `specification-management` | Production SDD Engine : catalogue et artefacts canoniques, cycle de vie, validation multi-niveaux, traçabilité, liaisons d'approbation |
| **Agent Execution** | Supporting | `agent-execution` | Invocation contrôlée des agents, outils, sorties structurées, traçabilité |
| **Human Approval** | Supporting | `human-approval` | Demandes d'approbation, décisions humaines, expiration, révocation |
| **Code Repository** | Supporting | `code-repository` | Intégration GitHub, espaces de travail isolés, branches, PR |
| **Quality & Review** | Supporting | `quality-review` | Preuves de tests, revue, portes qualité, traçabilité des exigences |
| **GitHub Integration** | Supporting (entrant) | `github-integration` | Réception sécurisée des webhooks GitHub, activation des Issues, normalisation, préparation `WorkflowRequested` |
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
    GI -.->|"WorkflowRequested.v1 (outbox, M2)"| WF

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

### 1. Workflow (Core)

- **Problème** : garantir qu'un changement progresse de manière fiable et prévisible, avec suspension/reprise, sans qu'un agent ne décide de son propre enchaînement.
- **Possède** : l'état courant d'un `WorkflowRun`, les transitions, les tentatives, les budgets, la politique de retry, les événements de cycle de vie, l'orchestration des étapes.
- **Ne possède pas** : le contenu des artefacts, les décisions d'approbation, les résultats de tests, les données GitHub, les permissions internes.
- **Frontières** : c'est le seul composant qui décide « quoi et quand » ; il délègue « comment » aux autres contextes via des ports.
- **Événements clés** : `WorkflowStarted`, `StepEntered`, `AgentResultAccepted`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowCompleted`, `WorkflowFailed`, `WorkflowCancelled`.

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

### 4. Human Approval (Supporting)

- **Problème** : recueillir des décisions humaines contestables et vérifiables, liées à une version exacte d'artefact.
- **Possède** : `ApprovalRequest`, décisions (`ApprovalDecision`), échéances, révocations, règles d'autorisation des approbateurs.
- **Ne possède pas** : la définition des règles de risque (Governance), l'état du workflow (Workflow), la décision de conformité d'un artefact (Specification Management).
- **Événements clés** : `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked`.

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

## Règles d'intégration

1. Un module n'accède jamais aux tables d'un autre module ; il passe par un **port applicatif publié** ou un **événement**.
2. Les contrats inter-modules utilisent des **identifiants et hashes** (`ArtifactRef = {id, version, hash}`), jamais une référence à une entité interne.
3. Les transitions de workflow ne dépendent jamais de détails d'adaptateurs (GitHub, LLM, sandbox) : uniquement des résultats normalisés par les ports.
4. `Workflow` ne connaît pas les noms de modèles LLM ni les concepts GitHub bruts : il manipule des résultats métier (`AgentResult`, `PullRequestRef`).
5. Toute décision de politique est auditable et reproductible à partir de la version de politique utilisée et des données d'entrée.
6. Les événements métier sont versionnés (`schema_version`) ; un changement incompatible crée une nouvelle version.
