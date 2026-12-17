# C4 — Niveau 3 : Composants

Décomposition interne du conteneur applicatif (API + worker partageant les modules) et points d'adaptation. Les composants correspondent aux modules hexagonaux ; les flèches pleines indiquent des dépendances de port à port (inversion de dépendance), jamais d'accès direct au domaine d'un autre module.

```mermaid
flowchart TB
    classDef comp fill:#438dd5,stroke:#2e6295,color:#ffffff
    classDef port fill:#85bbf0,stroke:#5a8ab5,color:#000000
    classDef ext fill:#666666,stroke:#404040,color:#ffffff

    subgraph API["API (primary adapters)"]
        WH["GitHubWebhookAdapter\nvérifie signature, normalise"]:::port
        CMD["CommandApiAdapter\ncommandes humaines/opérateur"]:::port
        AUTH["AuthAdapter\nIdP, rôles"]:::port
    end

    subgraph WF["Module workflow"]
        WFA["Application :\nCreateWorkflow, ScheduleStep,\nHandleAgentResult, RequestApproval,\nResume, Cancel, Escalate"]:::comp
        WFD["Domaine :\nWorkflowRun, WorkflowState,\nTransitionTable, Budget"]:::comp
        WFP["Ports sortants :\nAgentInvoker, ArtifactStore,\nApprovalGateway, RepositoryGateway,\nQualityGateway, PolicyEvaluator,\nAuditSink, Telemetry"]:::port
        WFR["WorkflowRepository\n+ OutboxRepository"]:::comp
    end

    subgraph AE["Module agent_execution"]
        AEA["AgentRuntime\ncompose contexte, invoque, valide"]:::comp
        AEP["ToolPolicyEnforcer\nliste blanche, portée"]:::comp
        AED["AgentInvocation\ncontrats, sorties"]:::comp
        AES["SandboxRunnerPort"]:::port
        LLMP["LlmGatewayPort"]:::port
        PRP["PromptRegistryPort"]:::port
    end

    subgraph SPEC["Module specification"]
        SPA["ArtifactService\npublier, versionner, valider, relier"]:::comp
        SPD["Artifact, ArtifactVersion,\nLineage, Provenance"]:::comp
        SPO["ContentStorePort"]:::port
    end

    subgraph HA["Module human_approval"]
        HAA["ApprovalService\nouvrir, décider, expirer, révoquer"]:::comp
        HAD["ApprovalRequest,\nApprovalDecision"]:::comp
    end

    subgraph CR["Module code_repository"]
        CRA["WorkspaceService\nprepare, commit, cleanup"]:::comp
        PRS["PullRequestService\ncreate (idempotent), reconcile"]:::comp
        CRG["GitHubGatewayPort"]:::port
    end

    subgraph QR["Module quality_review"]
        QRA["QualityService\nrun tests, review, evaluate gates"]:::comp
        QRD["EvidenceBundle,\nReviewReport, QualityGate"]:::comp
    end

    subgraph GOV["Module governance"]
        GVP["PolicyEvaluator\nrisque, outils, portes, données"]:::comp
        GVA["AuditService\njournal chaîné"]:::comp
    end

    subgraph ADAPT["Adaptateurs sortants (secondary)"]
        PGR["Repositories PostgreSQL"]:::port
        OBJA["ObjectStoreAdapter"]:::port
        GHA["GitHubApiAdapter\nGitHub App"]:::port
        LLMA["LlmProviderAdapters"]:::port
        SBXA["ContainerSandboxAdapter"]:::port
        SECA["SecretManagerAdapter"]:::port
        TELA["OtelAdapter + LangfuseAdapter"]:::port
        PRMP["File/DB PromptRegistry"]:::port
    end

    WH --> WFA
    CMD --> WFA
    CMD --> HAA
    AUTH --> HAA

    WFA --> WFD
    WFA --> WFP
    WFA --> WFR
    WFR --> PGR

    WFP -.->|"port"| AEA
    WFP -.->|"port"| SPA
    WFP -.->|"port"| HAA
    WFP -.->|"port"| CRA
    WFP -.->|"port"| QRA
    WFP -.->|"port"| GVP
    WFP -.->|"port"| GVA
    WFP -.->|"port"| TELA

    AEA --> AED
    AEA --> AEP
    AEA --> AES
    AEA --> LLMP
    AEA --> PRP
    AEP --> GVP
    AES --> SBXA
    LLMP --> LLMA
    PRP --> PRMP
    AEA --> TELA

    SPA --> SPD
    SPA --> SPO
    SPO --> OBJA
    SPA --> PGR

    HAA --> HAD
    HAA --> PGR
    HAA --> GVP

    CRA --> CRG
    PRS --> CRG
    CRG --> GHA
    CRA --> PGR
    PRS --> PGR
    PRS --> GVP

    QRA --> QRD
    QRA --> SBXA
    QRA --> TELA
    QRA --> GVP
    QRA --> SPA
    QRA --> PGR

    GVP --> PGR
    GVA --> PGR
```

> **M2 — Production SDD Engine** : la décomposition détaillée du module `specification` (agrégats, validation multi-niveaux, graphe de traçabilité, stockage adressé par hash) est dans [`sdd-engine.md`](sdd-engine.md).

> **M3 — Orchestration & Human Approval** : ajout des modules `workflow` (Workflow Orchestrator), `human_approval` et du support `event_delivery` ; voir [`event-delivery.md`](event-delivery.md), [`workflow-orchestrator.md`](workflow-orchestrator.md), [`human-approval.md`](human-approval.md).

## Composants clés

### Module `workflow`
| Composant | Rôle |
|---|---|
| `CreateWorkflow` / `CommandHandlers` | Reçoivent une commande idempotente, chargent l'agrégat, appliquent une transition, persistent état + événement + outbox |
| `TransitionTable` | Table unique déclarative des transitions autorisées, des événements et des événements déclencheurs |
| `StepScheduler` | Réclame les étapes dues via leases, gère retries/backoff et expiration des leases |
| `ApprovalWaiter` | Crée les demandes d'approbation et suspend le workflow jusqu'à décision valide |
| `BudgetGuard` | Vérifie et met à jour la consommation tokens/coût/durée |
| `OutboxPublisher` | Publie les événements internes vers les consommateurs (in-process / table) |

### Module `agent_execution`
| Composant | Rôle |
|---|---|
| `AgentRuntime` | Compose le contexte borné, résout le prompt versionné, appelle le LLM, valide la sortie, enregistre l'invocation |
| `ToolPolicyEnforcer` | Interroge `PolicyEvaluator` pour chaque appel d'outil, refuse et audite hors liste blanche |
| `ToolInvoker` | Exécute les outils autorisés (lecture artefact, lecture workspace, exécution sandbox) via ports |
| `OutputValidator` | Valide la sortie structurée selon le schéma du contrat d'agent avant de la remettre à l'orchestrateur |
| `InvocationRecorder` | Persiste invocation, appels d'outils, usage, latence et trace |

### Modules spécialisés
- `specification` : `ArtifactService`, `ValidatorRegistry`, `LineageService`, `ContentStorePort`.
- `human_approval` : `ApprovalService` (ouverture avec hash, décision liée au hash, expiration/révocation), `ApproverAuthorization`.
- `code_repository` : `WorkspaceService`, `PullRequestService` (idempotent + réconciliation), `GitHubGatewayPort`.
- `quality_review` : `TestOrchestrator`, `ReviewOrchestrator`, `GateEvaluator`, `TraceabilityChecker`.
- `governance` : `PolicyEvaluator`, `PolicyRegistry`, `RiskClassifier`, `AuditService`.
- `observability` : `OtelAdapter`, `LangfuseAdapter` (optionnel), `MetricsRecorder`, `EvaluationRunner`.

## Règles d'import et de contrat

1. `workflow.application` définit ses propres ports sortants (`Protocols`) ; les modules fournisseurs implémentent des interfaces de service conformes ou des adaptateurs dans `bootstrap`.
2. Aucun module n'importe le paquet `domain` d'un autre module : les échanges utilisent des DTO contractuels (`ArtifactRef`, `AgentResult`, `ApprovalOutcome`, `PullRequestRef`, `PolicyDecision`).
3. Les transitions de workflow ne dépendent que de valeurs retournées par les ports (résultats normalisés), jamais d'exceptions ou de structures propres à GitHub/LLM.
4. Les adaptateurs d'infrastructure sont fournis par `bootstrap` via injection explicite (composition root).
5. Les échanges asynchrones entre modules passent par les événements d'outbox avec déduplication côté consommateur.
