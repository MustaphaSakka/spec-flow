# Architecture — Vue d'ensemble

Architecture cible de SpecFlow en **monolithe modulaire hexagonal**. Voir [`ADR-0001`](../adr/0001-modular-monolith-hexagonal.md), [`ADR-0002`](../adr/0002-orchestrateur-deterministe.md) et [`ADR-0003`](../adr/0003-postgresql-outbox.md).

## 1. Principes

1. **Le domaine au centre** : entités, agrégats, value objects et règles métier en Python pur, sans dépendance à FastAPI, PostgreSQL, GitHub, Pydantic côté modèle métier (les schémas de transport sont des adaptateurs) ni à un SDK LLM.
2. **Dépendances vers l'intérieur** : l'application orchestre le domaine via des ports ; l'infrastructure implémente les ports (dépendance inversée).
3. **Un module par bounded context** : frontières explicites, tables séparées, contrats publiés, aucun accès croisé aux internes.
4. **Déterminisme de l'orchestration** : seul le module `workflow` décide des étapes ; les agents sont des exécutants bornés.
5. **Sécurité et observabilité transverses** : appliquées par des adaptateurs et le runtime, pas par la bonne volonté des prompts.
6. **Simplicité opérationnelle** : un déployable (processus API + worker), une base PostgreSQL, un stockage objet, pas de broker en v0.

## 2. Modules et responsabilités

```mermaid
flowchart TB
    subgraph Inbound["Adaptateurs entrants (primary)"]
        HTTP["FastAPI : webhooks GitHub, commandes, futures API"]
        CLI["CLI opérateur / approbation"]
        SCHED["Worker / scheduler (outbox, leases)"]
    end

    subgraph App["Couche application — modules hexagonaux"]
        WF["workflow — Workflow Orchestrator (M3)\nmachine à états, étapes/leases,\nintake, ports sortants"]
        AE["agent_execution\nruntime d'agents, politiques d'outils"]
        SPEC["specification — Production SDD Engine (M2)\ncatalogue, versions, validation, traçabilité"]
        HA["human_approval (M3)\ndemandes, décisions, expiration, révocation"]
        CR["code_repository\nespaces de travail, branches, PR"]
        GI["github_integration (M1)\nwebhooks signés, activation,\nintake, outbox WorkflowRequested"]
        QR["quality_review\nevidence, revue, portes qualité"]
        GOV["governance\npolitiques, risque, audit"]
        OBS["observability_evaluation\ntélémétrie, prompts, évaluations"]
    end

    subgraph Outbound["Adaptateurs sortants (secondary)"]
        DB[("PostgreSQL\nschémas par module")]
        OBJ[("Stockage d'objets\nartefacts adressés par hash")]
        GH["GitHub API\n(GitHub App)"]
        LLM["Fournisseurs LLM\nadaptateur LlmGateway"]
        SBX["Runtime de bac à sable\n(exécution code/tests)"]
        SEC["Gestionnaire de secrets"]
        TELEM["OpenTelemetry / Langfuse"]
    end

    HTTP --> WF
    HTTP --> HA
    HTTP --> GI
    CLI --> WF
    CLI --> HA
    SCHED --> WF
    SCHED --> AE

    GI -.->|"WorkflowRequested.v1 (outbox)"| WF
    WF --> AE
    WF --> SPEC
    WF --> HA
    WF --> CR
    WF --> QR
    WF --> GOV
    AE --> GOV
    AE --> SPEC
    QR --> GOV
    QR --> SPEC
    CR --> GOV
    HA --> GOV
    HA --> SPEC

    WF --> DB
    AE --> DB
    SPEC --> DB
    SPEC --> OBJ
    HA --> DB
    CR --> DB
    CR --> GH
    QR --> DB
    QR --> SBX
    GOV --> DB
    AE --> LLM
    AE --> SEC
    WF --> TELEM
    AE --> TELEM
    OBS --> TELEM
```

## 3. Structure cible du code (indicative, non créée en M0)

```
src/specflow/
  shared/                 # shared kernel minimal : IDs, Clock, enums, erreurs communes
  event_delivery/           # M3 : relais outbox, inbox, leases, retry, DLQ, recovery, reconciliation
    domain/ application/ adapters/
  workflow/                 # M3 : WorkflowRun, WorkflowStep, transitions, leases, StepExecutorPort
    domain/ application/ adapters/
    application/          # command handlers, ports sortants (AgentInvoker, ArtifactStore, ...)
    adapters/             # repositories PostgreSQL, handlers d'événements
  agent_execution/
    domain/ application/ adapters/   # runtime, tool policies, LlmGateway impl
  specification/                   # M2 : Production SDD Engine (spécification-management)
    domain/ application/ adapters/   # artefacts canoniques, validation, traçabilité, content store
  human_approval/
    domain/ application/ adapters/
  code_repository/
    domain/ application/ adapters/   # adaptateur GitHub, workspaces
  github_integration/              # M1 : webhooks signés, activation, intake, outbox WorkflowRequested
    domain/ application/ adapters/
  quality_review/
    domain/ application/ adapters/   # runner de tests, revue
  governance/
    domain/ application/ adapters/   # politiques, audit
  observability/
    adapters/                        # instrumentation OTel, Langfuse, métriques
  bootstrap/                         # composition root, config, migrations, worker, API
  prompts/                           # prompts versionnés (registre)
tests/
  unit/ integration/ architecture/   # tests d'architecture sur les règles d'import
```

Règles de dépendance vérifiées par des tests d'architecture :
- `domain` n'importe ni `application`, ni `adapters`, ni framework.
- `application` importe son `domain` et `shared`, et définit des ports (Protocols) ; il n'importe aucun adaptateur.
- Les modules n'importent d'un autre module que son paquet `contracts` / ports publiés (`workflow` peut dépendre des ports de `specification`, jamais de `specification.domain` directement).
- Seul `bootstrap` connaît toutes les implémentations (composition root).
- PostgreSQL : un schéma par module ; aucune requête inter-schémas hors vues contractuelles publiées.

> **M2 — Production SDD Engine** : le module `specification` est détaillé dans [`sdd-engine.md`](sdd-engine.md) et le catalogue d'artefacts dans [`sdd-artifacts.md`](../specifications/sdd-artifacts.md).
>
> **M3 — Orchestration & Human Approval** : voir [`event-delivery.md`](event-delivery.md), [`workflow-orchestrator.md`](workflow-orchestrator.md) et [`human-approval.md`](human-approval.md).

## 4. Ports et adaptateurs

### Ports entrants (driving)
| Port | Adaptateur prévu | Rôle |
|---|---|---|
| `IssueIntake` | Webhook GitHub / CLI / future API | Créer ou alimenter un `WorkflowRun` |
| `WorkflowCommands` | FastAPI, CLI | Annuler, reprendre, escalader, soumettre décision |
| `ApprovalCommands` | FastAPI, CLI | Approuver, rejeter, révoquer |
| `WorkflowScheduler` | Worker (poll outbox + leases) | Réclamer et exécuter les étapes planifiées |

### Ports sortants (driven) définis par l'application
| Port | Responsabilité | Adaptateur v0 |
|---|---|---|
| `WorkflowRepository` | Persistance `WorkflowRun`, commandes, outbox | PostgreSQL |
| `AgentInvoker` | Invoquer un agent avec contexte explicite | Runtime d'agents |
| `ArtifactStore` | Publier/lire/versionner des artefacts | PostgreSQL + stockage objet |
| `ApprovalGateway` | Ouvrir une demande, lire une décision | Contexte Human Approval |
| `RepositoryGateway` | Préparer workspace, commit, créer PR | Adaptateur GitHub |
| `QualityGateway` | Exécuter tests, obtenir revue, évaluer portes | Contexte Quality & Review |
| `PolicyEvaluator` | Évaluer risque, outils, portes | Gouvernance |
| `AuditSink` | Écrire des entrées d'audit chaînées | Gouvernance |
| `Telemetry` | Spans, métriques, logs corrélés | OpenTelemetry (+ Langfuse) |
| `SecretProvider` | Lire un secret juste à temps | Gestionnaire de secrets |
| `SandboxRunner` | Exécuter commandes/tests isolés | Runtime de bac à sable |
| `LlmGateway` | Appels LLM structurés, tokens/coût | Adaptateurs fournisseurs |
| `PromptRegistry` | Résoudre un prompt versionné | Registre de prompts |

### Adaptateurs techniques
- **PostgreSQL** : source de vérité, un schéma par module, migrations versionnées, outbox transactionnel.
- **Stockage d'objets** : contenu des artefacts adressé par hash (`sha256`), interface abstraite (système de fichiers en développement, S3-compatible en production).
- **GitHub API** : GitHub App, jetons d'installation courts, opérations en moindre privilège, idempotence et réconciliation.
- **Fournisseurs LLM** : `LlmGateway` avec sorties structurées, timeouts, retries bornés, comptage tokens/coût.
- **Bac à sable** : conteneur éphémère non-root, réseau restreint, limites CPU/mémoire/disque/durée.
- **Télémétrie** : OpenTelemetry (traces/métriques/logs), export OTLP ; Langfuse optionnel via adaptateur.

## 5. Frontière orchestrateur ↔ agents

| Aspect | Orchestrateur (`workflow`) | Agents (`agent_execution` + `*_agent`) |
|---|---|---|
| Décision d'enchaînement | Oui, exclusivement | Non |
| État du workflow | Possède et persiste | Ne voit jamais l'état global |
| Contexte d'entrée | Construit et fige les références d'artefacts | Reçoit un contexte borné, en lecture |
| Appels d'outils | Autorise via politique, ne les exécute pas | Demande via le runtime qui applique la politique |
| Sorties | Valide le résultat normalisé, décide d'accepter | Produit une sortie structurée conforme au schéma |
| Accès base / GitHub / artefacts | Via ports/repositories | Aucun accès direct |
| Approbation / fusion | Déclenche les portes ; consomme les décisions | Interdites |
| Erreurs | Classifie et planifie reprise/échec | Retourne une erreur structurée |

Le contrat détaillé des huit agents est dans [`agents.md`](agents.md).

## 6. Flux nominal (vue dynamique)

> M1 : l'ingestion `github_integration` (webhook signé, activation par label, intake, outbox `WorkflowRequested.v1`) est décrite en détail dans [`github-integration.md`](github-integration.md). Le flux ci-dessous couvre la cible complète ; la création du `WorkflowRun` à partir de l'outbox sera implémentée en M2.

```mermaid
sequenceDiagram
    autonumber
    actor Author as Auteur d'Issue
    participant GH as GitHub
    participant API as Ingress SpecFlow
    participant WF as Orchestrateur
    participant PST as PostgreSQL (outbox)
    participant AE as Agent Runtime
    participant LLM as Fournisseur LLM
    participant SPEC as Artefacts SDD
    participant HA as Human Approval
    actor Reviewer as Approbateur humain
    participant CR as Code Repository
    participant QR as Quality & Review
    participant SBX as Bac à sable

    Author->>GH: Ouvre une Issue
    GH->>API: Webhook issue
    API->>WF: Commande CreateWorkflow (clé idempotence)
    WF->>PST: Persiste WorkflowRun RECEIVED + événement + outbox (transaction)
    Worker->>WF: Réclame étape analyze
    WF->>AE: Invoke Product Agent (contexte Issue)
    AE->>LLM: Appel structuré (prompt versionné)
    LLM-->>AE: PRD candidat
    AE->>AE: Valide schéma + politique d'outils
    AE-->>WF: Resultat structuré + trace + coût
    WF->>SPEC: Publie PRD v1 + lien Issue
    WF->>PST: Transition ANALYZING → SPECIFYING ...
    WF->>AE: Invoke Specification Agent
    AE-->>WF: Spécification v1
    WF->>SPEC: Publie Spécification v1
    WF->>HA: Ouvre ApprovalRequest (si politique l'exige)
    WF->>PST: État AWAITING_SPEC_APPROVAL (suspendu)
    Reviewer->>API: Approve (hash de la spec)
    API->>HA: Enregistre décision liée au hash
    HA-->>WF: ApprovalGranted
    WF->>AE: Architecture Agent → Planning Agent
    AE-->>WF: Plan d'implémentation
    WF->>AE: Coding Agent (workspace isolé fourni par CR)
    AE->>CR: Demande workspace + lecture/écriture bornée
    AE->>SBX: Vérifications locales autorisées
    AE-->>WF: Changement de code (branche, commit)
    WF->>AE: Testing Agent (exécution des tests)
    AE->>SBX: Exécute suite de tests
    SBX-->>AE: Résultats réels
    WF->>QR: Enregistre EvidenceBundle lié au commit
    QR-->>WF: Preuve enregistrée
    WF->>AE: Review Agent (diff + spec + evidence)
    AE-->>WF: ReviewReport
    WF->>WF: Évalue portes qualité + politique de risque
    opt Approbation PR requise
        WF->>HA: ApprovalRequest (spec, plan, diff, evidence)
        Reviewer->>HA: Approve / Reject
    end
    WF->>AE: PR Agent (dossier complet)
    AE->>CR: Créer Pull Request (idempotent)
    CR->>GH: POST Pull Request
    GH-->>CR: PR #N
    CR-->>WF: PullRequestRef
    WF->>PST: Transition → COMPLETED
    Reviewer->>GH: Revue et fusion (hors SpecFlow)
```

## 7. Déploiement cible (indicatif)

```mermaid
flowchart LR
    GH[GitHub] -->|webhooks HTTPS| API["Conteneur SpecFlow : API (FastAPI)"]
    API --> PG[(PostgreSQL)]
    WK["Conteneur SpecFlow : Worker orchestrateur + runtime"] --> PG
    WK --> OBJ[(Stockage objet S3-compatible)]
    WK --> GH
    WK --> LLM[Fournisseurs LLM]
    WK --> SBX["Executor bac à sable (conteneurs éphémères)"]
    WK --> SEC[Gestionnaire de secrets]
    WK --> OBS[Collecteur OTLP / Langfuse]
    API --> OBS
```

API et worker partagent le même artefact applicatif (monolithe modulaire) et peuvent être répliqués ; les leases et `SKIP LOCKED` assurent la concurrence sans coordinateur externe. Les composants sont détaillés dans [`c4-container.md`](c4-container.md).

## 8. Décisions liées

- [`ADR-0001`](../adr/0001-modular-monolith-hexagonal.md) — Monolithe modulaire hexagonal.
- [`ADR-0002`](../adr/0002-orchestrateur-deterministe.md) — Orchestrateur déterministe.
- [`ADR-0003`](../adr/0003-postgresql-outbox.md) — PostgreSQL, outbox, pas de broker en v0.
- [`ADR-0004`](../adr/0004-runtime-agents-leger.md) — Runtime d'agents léger sans framework imposé.
- [`ADR-0007`](../adr/0007-sandbox-isolation.md) — Isolation d'exécution.
- [`ADR-0008`](../adr/0008-github-app.md) — GitHub App en moindre privilège.
- [`ADR-0009`](../adr/0009-observabilite-otel-langfuse.md) — Observabilité.
