# Modèle de domaine

Modèle tactique par bounded context : agrégats (racines), entités internes, value objects, événements métier et invariants. Les identifiants sont des UUID/ULID opaques ; les dates viennent d'une horloge injectée (`Clock`).

## 1. Workflow — Workflow Orchestrator (M3)

Détails : [`workflow-orchestrator.md`](../architecture/workflow-orchestrator.md), ADR-0021.

### Agrégat racine : `WorkflowRun`

| Élément | Type | Description |
|---|---|---|
| `id` | `WorkflowRunId` | Identifiant du workflow. |
| `repositoryId`, `issueNumber` | `RepositoryId`, `IssueNumber` | Issue source (issue de `WorkflowRequested.v1`). |
| `sourceIntakeId`, `sourceDeliveryId`, `requestEventId` | `IntakeId`, `DeliveryId`, `EventId` | Traçabilité d'ingestion et clé d'idempotence d'événement. |
| `requestIdempotencyKey` | `IdempotencyKey` | Clé stable héritée de M1 (`github:issue:{repo_id}:{issue_number}`). |
| `scopeId` | `ScopeId` | Scope SDD lié via le port applicatif SDD, immuable après création. |
| `state` | `WorkflowState` | État courant (17 états M0). |
| `cycle`, `previousWorkflowRunId?` | `int`, `WorkflowRunId?` | Numéro de cycle et lien vers le cycle précédent (relance). |
| `revision` | `int` | Version de concurrence optimiste. |
| `correlationId` | `CorrelationId` | Corrélation de bout en bout. |
| `policyVersion`, `riskLevel?` | | Politique et risque de référence. |
| `iterationCounts`, `limits` | `Map`, `WorkflowLimits` | Compteurs et limites (étapes, tentatives, itérations, durée). |
| `terminalReason?` | `TerminalReason?` | Motif si `FAILED`/`CANCELLED`/`ESCALATED`. |
| `createdAt`, `updatedAt`, `suspendedAt?`, `terminalAt?` | `Instant` | Horodatages. |

**Entités internes** :
- `WorkflowStep` : `id`, `stepName`, `state` (`PENDING`, `LEASED`, `SUCCEEDED`, `FAILED`, `CANCELLED`), `attempt`, `idempotencyKey=(workflowRunId, stepName, attempt)`, `maxAttempts`, `leaseOwner?`, `leaseEpoch?`, `leaseExpiresAt?`, `nextAttemptAt?`, `lastErrorCode?`, `startedAt?`, `finishedAt?`.
- `StepAttempt` : `attemptNumber`, `status`, `startedAt`, `finishedAt?`, `errorType?`, `executorRef?` (historique immuable).

**Value objects** : `WorkflowState`, `StepState`, `StepName`, `WorkflowLimits`, `CycleNumber`, `IssueRef`, `Budget`, `TerminalReason`, `ArtifactRef`, `ScopeId`, `EventId`.

**Événements métier** : `WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowCompleted`, `WorkflowFailed`, `WorkflowCancelled`.

**Invariants** :
- **INV-WF-1** : seules les transitions déclarées dans la machine à états M0 sont autorisées ; gardes explicites (état, événement, artefact/approbation, compteurs, limites).
- **INV-WF-2** : un état terminal (`COMPLETED`, `FAILED`, `CANCELLED`) n'accepte aucune transition ; la relance crée un nouveau `WorkflowRun` de cycle supérieur lié.
- **INV-WF-3** : `revision` est strictement croissante ; toute mise à jour concurrente conflictuelle est rejetée/sérialisée.
- **INV-WF-4** : un workflow `AWAITING_*` ou `ESCALATED` n'a aucune étape avec lease actif.
- **INV-WF-5** : au plus un `WorkflowRun` actif par `(repositoryId, issueNumber)` (contrainte partielle PostgreSQL) ; un `scopeId` n'est lié qu'à un cycle actif.
- **INV-WF-6** : une étape ne dépasse pas `maxAttempts` ; au plus un lease actif par étape, identifié par un `leaseEpoch` monotone vérifié au commit ; la clé `(workflowRunId, stepName, attempt)` est unique.
- **INV-WF-7** : toute transition produit exactement un événement versionné dans l'outbox et une entrée d'audit, dans la même transaction.
- **INV-WF-8** : un agent ou un LLM ne peut jamais muter l'état ; les événements SDD/approbation n'agissent que par la table de déclencheurs et les gardes.
- **INV-WF-9** : aucune étape ne peut être marquée `SUCCEEDED` sans résultat normalisé d'un `StepExecutorPort` et sans vérification du lease.

### Commande et idempotence

`WorkflowCommand` : `idempotencyKey` unique, `commandType`, `actor`, `payloadHash`, `result`, `createdAt`. Commandes : `CancelWorkflow`, `RerunWorkflow`, reprise/abandon d'escalade ; `RerunWorkflow` réservée aux humains mainteneur/opérateur.

## 2. Agent Execution

### Agrégat racine : `AgentInvocation`

| Élément | Type | Description |
|---|---|---|
| `id` | `InvocationId` | Identifiant d'invocation. |
| `workflowRunId`, `stepName`, `attempt` | | Rattachement au workflow et à l'étape. |
| `agentId`, `agentVersion` | `AgentId`, `AgentVersion` | Agent et version de contrat. |
| `promptVersion` | `PromptVersionRef` | Version exacte du prompt utilisé. |
| `modelRef` | `ModelRef` | Fournisseur + modèle. |
| `inputHashes` | `List<ContentHash>` | Hashes des entrées fournies. |
| `status` | `InvocationStatus` | `PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED`, `TIMED_OUT`, `REJECTED`. |
| `outputRef` | `ArtifactCandidateRef?` | Sortie structurée validée par schéma. |
| `toolCalls` | `List<ToolCall>` | Entités internes des appels d'outils. |
| `usage` | `Usage` | Tokens entrée/sortie, coût, latence. |
| `failure` | `InvocationFailure?` | Type, message, transitoire ou non. |

**Entité interne** : `ToolCall` (`toolName`, `argumentsHash`, `policyDecision`, `status`, `resultSummary`, `durationMs`).

**Value objects** : `AgentId`, `AgentVersion`, `PromptVersionRef`, `ModelRef`, `Usage` (`inputTokens`, `outputTokens`, `cost`, `latencyMs`), `InvocationFailure`, `StructuredOutputSchemaRef`.

**Événements métier** : `AgentInvocationRequested`, `AgentInvocationStarted`, `ToolCallDenied`, `ToolCallExecuted`, `AgentInvocationCompleted`, `AgentInvocationFailed`.

**Invariants** :
- **INV-AE-1** : une invocation en statut terminal n'évolue plus.
- **INV-AE-2** : une sortie n'est marquée `SUCCEEDED` qu'après validation complète du schéma.
- **INV-AE-3** : chaque `ToolCall` porte une décision de politique ; aucun outil hors liste blanche n'est exécuté.
- **INV-AE-4** : `usage` est renseigné pour toute invocation ayant atteint le fournisseur.
- **INV-AE-5** : une invocation est liée à exactement une étape et une tentative.

## 3. Specification — Production SDD Engine (M2)

Conception détaillée : [`sdd-engine.md`](../architecture/sdd-engine.md) et [`sdd-artifacts.md`](../specifications/sdd-artifacts.md) (ADR-0015 à ADR-0019).

### Agrégat racine : `SpecificationScope`

`scopeId`, `projectKey`, `changeKey`, `profileVersionRef`, `status` (`ACTIVE`/`CLOSED`), `traceRevision`. Invariants : `(projectKey, changeKey)` unique ; profil publié référencé ; `traceRevision` strictement croissante.

### Agrégat racine : `Artifact`

| Élément | Type | Description |
|---|---|---|
| `id` | `ArtifactId` | Identité stable à travers les versions. |
| `scopeId` | `ScopeId` | Scope de spécification propriétaire. |
| `type` | `ArtifactType` | `PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`. |
| `versions` | `List<ArtifactVersion>` | Versions immuables numérotées. |
| `currentApprovedVersionId?` | `ArtifactVersionId?` | Dernière version approuvée (courante). |
| `revision` | `int` | Version de concurrence optimiste de l'agrégat. |

**Entité interne** : `ArtifactVersion` (`ArtifactVersionId`, `versionNumber`, `schemaVersion`, `contentHash`, `contentRef`, `provenance`, `status`, `freshness`, `supersedesVersionId?`, `approvalBinding?`, `latestValidationReportId?`, `createdAt`, `validatedAt?`, `approvedAt?`, `supersededAt?`, `staleSince?`, `staleReason?`). Une version publiée est **immuable**.

**Entité interne** : `ApprovalBinding` (`approvalRef`, `mode` `HUMAN`/`POLICY_AUTO`, `approverId?`, `decision`, `contentHash`, `schemaVersion`, `decidedAt`, `expiresAt?`, `status` `VALID`/`EXPIRED`/`REVOKED`/`INVALIDATED`, `reason?`).

**Value objects** : `ScopeId`, `ArtifactId`, `ArtifactVersionId`, `ArtifactRef` (`artifactId`, `version`, `contentHash`, `schemaVersion`), `ArtifactType`, `SchemaVersion`, `ContentHash`, `CanonicalContent`, `Provenance`, `ElementKey`, `TraceNodeRef`, `ExternalRef`, `Actor`, `Freshness`.

**Événements métier** : `ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked`.

**Invariants** :
- **INV-SP-1** : une version publiée n'est jamais modifiée ; toute révision crée une nouvelle version avec un `contentHash` distinct et un lien `supersedes` acyclique.
- **INV-SP-2** : un même contenu canonique pour un même artefact ne crée pas de nouvelle version (réutilisation).
- **INV-SP-3** : seules les transitions `DRAFT→VALIDATED→APPROVED→SUPERSEDED` (selon le mode d'approbation) sont autorisées ; `SUPERSEDED` est terminal ; une version `APPROVED` ne redevient jamais `DRAFT`.
- **INV-SP-4** : une version ne passe à `VALIDATED` que si les validations déterministes requises (structure, dépendances/profil, métier) réussissent et que la revue exigée est complétée ; le `ValidationReport` référence l'`ArtifactRef` exact.
- **INV-SP-5** : une approbation n'est valide que pour le `contentHash` et le `schemaVersion` qu'elle référence ; un agent ne peut jamais créer de liaison d'approbation.
- **INV-SP-6** : une nouvelle version `APPROVED` fait passer l'ancienne version `APPROVED` à `SUPERSEDED` et marque `STALE` les dépendants directs, atomiquement, sans réécrire leur contenu ; la chaîne `supersedes` est acyclique.
- **INV-SP-7** : une liaison d'approbation expirée/révoquée invalide l'utilisabilité de la version (`approval_valid=false`) sans modifier son statut historique.
- **INV-SP-8** : toute version hors `PRD` référence au moins un amont conforme au profil (ou est explicitement autorisée par le profil) ; aucun lien inter-scope n'est accepté.
- **INV-SP-9** : les contenus sont des données non fiables ; aucun contenu ne peut modifier règles, schémas, politiques ou permissions.

### Agrégat racine : `ValidationReport` (immuable)

`id`, `targetRef` (`ArtifactRef`), `schemaVersion`, `ruleSetVersion`, `profileVersion`, `outcome` (`PASSED`/`FAILED`/`NEEDS_REVIEW`), `deterministicFindings`, `semanticAdvisory?` (provenance modèle/prompt/hash), `engineVersion`, `inputHashes`, `createdAt`. Invariants : immuable ; produit uniquement par le moteur ; un constat sémantique consultatif ne peut jamais produire seul `PASSED`.

### Agrégats racines : `ExternalReference` et `TraceLink`

- `ExternalReference` : `id`, `scopeId`, `kind` (`CODE_CHANGE`/`TEST`/`EVIDENCE`), `externalId`, `externalVersion`, `contentHash`, `sourceContext`, `createdAt`. Unique par `(scopeId, kind, externalId, externalVersion)` ; aucune copie de contenu métier.
- `TraceLink` : `id`, `scopeId`, `from`, `to`, `relation` (`SPECIFIES`, `IMPLEMENTS`, `ADDRESSES`, `DECOMPOSED_INTO`, `IMPLEMENTED_BY`, `VERIFIED_BY`, `EVIDENCED_BY`, `DERIVES_FROM`, `SUPERSEDES`), `status` (`ACTIVE`/`RETRACTED`), `createdBy`, `idempotencyKey`, `retractedAt?`, `retractionReason?`. Append-only, pas de suppression physique, même scope, pas de cycle, rétractation motivée auditée.

### Configurations versionnées

`ArtifactTypeDefinition`, `ArtifactProfile`, `ValidationRuleSet` : immuables après publication ; publication réservée aux mainteneurs/opérateurs ; jamais modifiables par un agent ou un contenu.

### Services domaine

`Canonicalizer` (`SPEC-CANON-JSON v1`), `ContentHashCalculator`, `LifecyclePolicy`, `ValidationEngine` (structure, dépendances, métier), `SemanticAnalysisPort` (consultatif), `TraceabilityService` (extraction, couverture, cycles), `ObsolescencePolicy`, `ProducerAuthorizationPolicy`.

## 4. Human Approval (M3)

Détails : [`human-approval.md`](../architecture/human-approval.md), ADR-0022.

### Agrégat racine : `ApprovalRequest`

| Élément | Type | Description |
|---|---|---|
| `id` | `ApprovalRequestId` | Identifiant de la demande. |
| `target` | `ApprovalTarget` | `ARTIFACT` (`ArtifactRef` exact + `schemaVersion` + `scopeId`) ou `WORKFLOW_GATE` (`workflowRunId`, `gateKey`, `contextHash`, `scopeId?`). |
| `status` | `ApprovalStatus` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`. |
| `requestedBy` | `Actor` | Demandeur (agent/orchestrateur humain). |
| `policyKey`, `policyVersion` | | Politique versionnée appliquée à la demande. |
| `createdAt`, `expiresAt`, `validUntil?` | `Instant` | Échéance de décision et durée de validité éventuelle. |
| `decision?` | `ApprovalDecision?` | Décision finale unique. |
| `revision` | `int` | Concurrence optimiste. |
| `idempotencyKey`, `correlationId`, `causationId?` | | Idempotence et corrélation. |

**Entités internes** : `ApprovalDecision` (`approver: ApproverPrincipal`, `outcome` `APPROVED`/`REJECTED`, `decidedAt`, `rationale?`, `targetHash`), `ApprovalHistoryEntry` (append-only : requested, decided, expired, revoked).

**Value objects** : `ApprovalTarget`, `ArtifactApprovalTarget`, `WorkflowGateTarget`, `ApprovalStatus`, `ApprovalDecisionOutcome`, `ApproverPrincipal`, `PolicyRef`, `ApprovalRequestId`.

**Événements métier** : `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked`.

**Invariants** :
- **INV-HA-1** : une demande ne reçoit qu'une seule décision finale ; toute décision sur un état non `PENDING` est rejetée (sauf idempotence exacte).
- **INV-HA-2** : un agent ne peut jamais être approbateur ; seul un humain identifié par le port d'identité et autorisé par la politique peut décider ou révoquer.
- **INV-HA-3** : une décision est valide uniquement pour la cible exacte (hash/version/schema ou contexte de gate) référencée par la demande.
- **INV-HA-4** : une demande expirée ou révoquée ne peut plus être approuvée ; l'expiration d'une approbation la rend non valide en aval.
- **INV-HA-5** : l'auto-approbation est interdite lorsque la politique exige `four-eyes`.
- **INV-HA-6** : une demande d'approbation d'artefact est consommée de façon idempotente via le pont SDD ; Human Approval ne modifie jamais un artefact ni un workflow.
- **INV-HA-7** : aucun secret, mot de passe ou jeton d'authentification n'est stocké.

### Ports et intégration

`IdentityProviderPort`, `ApprovalPolicyEvaluator`, `ApprovalApplicationService` ; adaptateur `ApprovalGateway` (côté infrastructure) et pont événementiel `specification.approval_bridge` ; aucune dépendance de domaine avec `specification` ou `workflow`.

## 5. Code Repository

### Agrégats racines

**`RepositoryWorkspace`** : `id`, `workflowRunId`, `repositoryRef`, `baseCommitSha`, `branchName`, `headCommitSha?`, `status` (`PREPARED`, `COMMITTED`, `CLEANED`), `externalWorkspaceRef`. Invariants : **INV-CR-1** un espace de travail par workflow ; **INV-CR-2** la branche cible n'est jamais une branche protégée ; **INV-CR-3** un espace nettoyé n'accepte plus de commit.

**`PullRequestRecord`** : `id`, `workflowRunId`, `repositoryRef`, `branchName`, `headCommitSha`, `githubPrNumber?`, `status` (`REQUESTED`, `CREATED`, `RECONCILED`, `CLOSED`), `url?`. Invariants : **INV-CR-4** au plus une PR active par `(workflowRunId, repositoryRef)` ; **INV-CR-5** une PR n'est créée que sur preuve de portes satisfaites ; **INV-CR-6** aucune opération de fusion n'est modélisée.

**Value objects** : `RepositoryRef` (`owner`, `name`), `CommitSha`, `BranchName`, `PullRequestRef`, `RepositoryAccessScope`.

**Événements métier** : `WorkspacePrepared`, `CommitRecorded`, `WorkspaceCleaned`, `PullRequestRequested`, `PullRequestCreated`, `PullRequestReconciled`.

## 6. Quality & Review

### Agrégat racine : `EvidenceBundle`

`id`, `workflowRunId`, `commitSha`, `testRuns` (commandes, codes de sortie, résultats par test, logs), `coverage?`, `environment` (image, version, hash), `executedAt`, `integrityHash`. Événements : `TestsExecuted`, `EvidenceRecorded`. Invariants : **INV-QR-1** une preuve est toujours rattachée à un commit exact ; **INV-QR-2** seules les exécutions tracées par le runner isolé sont acceptées ; **INV-QR-3** le bundle est immuable après enregistrement.

### Agrégat racine : `ReviewReport`

`id`, `workflowRunId`, `commitSha`, `findings` (liste de `Finding`: `id`, `file`, `line`, `severity`, `category`, `message`, `blocking`), `conclusion` (`PASS`, `CHANGES_REQUESTED`), `reviewerInvocationId`, `specRef`. Événements : `ReviewCompleted`, `QualityGateEvaluated`, `QualityGateFailed`, `QualityGateWaived`. Invariants : **INV-QR-4** toute `Finding` bloquante impose `CHANGES_REQUESTED` ; **INV-QR-5** la revue provient d'une invocation différente de celle qui a produit le code ; **INV-QR-6** une porte franchie par dérogation référence un `ApprovalId` humain valide.

**Value objects** : `Severity`, `FindingCategory`, `QualityGateResult` (`gateId`, `outcome`, `details`, `waiver?`), `CoverageReport`.

## 7. GitHub Integration (support, M1)

### Agrégat racine : `WebhookDelivery`

| Élément | Type | Description |
|---|---|---|
| `deliveryId` | `DeliveryId` | Identifiant `X-GitHub-Delivery`, clé unique d'idempotence. |
| `eventType`, `action` | `str`, `str?` | Type d'événement GitHub et action éventuelle. |
| `repositoryId?`, `installationId?` | `int?` | Contexte GitHub si le payload est exploitable. |
| `payloadHash` | `PayloadHash` | SHA-256 du corps brut, pour audit sans conservation du contenu. |
| `outcome` | `DeliveryOutcome` | `ACCEPTED_FOR_WORKFLOW`, `IGNORED`, `DUPLICATE`, `REJECTED_POLICY`, `REJECTED_AUTH`. |
| `reasonCode?` | `str?` | Motif normalisé (ex. `activation_label_absent`, `repository_not_allowed`). |
| `intakeId?` | `IntakeId?` | Intake associé le cas échéant. |
| `receivedAt`, `processedAt` | `Instant` | Horodatage de réception et de traitement. |

**Invariants** : **INV-GI-1** enregistrée seulement après vérification de signature réussie ; **INV-GI-2** `deliveryId` unique, résultat terminal ; **INV-GI-3** le payload brut et les secrets ne sont jamais stockés.

### Agrégat racine : `IssueIntake`

`id` (`IntakeId`), `repository` (`RepositoryRef`), `installationId`, `issue` (`IssueSnapshot`), `activation` (`ActivationDecision`), `idempotencyKey` (`github:issue:{repositoryId}:{issueNumber}`), `sourceDeliveryId`, `status` (`ACCEPTED_FOR_WORKFLOW`), `createdAt`. Événements : `IssueIntakeRecorded`, `WorkflowRequested`.

**Entité de configuration** : `RegisteredRepository` (`repositoryId`, `installationId`, `fullName`, `defaultBranch`, `activationLabel`, `active`, `policyVersion`).

**Value objects** : `RepositoryId`, `InstallationId`, `IssueNumber`, `DeliveryId`, `LabelName`, `RepositoryRef`, `IssueSnapshot` (`issueId`, `number`, `title`, `body`, `authorLogin`, `labels`, `state`, `htmlUrl`, `timestamps`, `contentHash`), `ActivationPolicy`, `ActivationDecision`, `PayloadHash` (`sha256:...`).

**Invariants** :
- **INV-GI-4** : un intake n'existe que pour une Issue ouverte d'un dépôt actif avec installation/application conformes et label d'activation présent sur une action déclenchante (`opened`, `labeled`, `reopened`).
- **INV-GI-5** : au plus un intake par `(repositoryId, issueNumber)`.
- **INV-GI-6** : les textes de l'Issue (titre, corps, labels) sont des données non fiables, jamais interprétées ni exécutées.
- **INV-GI-7** : livraison, intake et événement `WorkflowRequested` sont écrits atomiquement ; un `WorkflowRequested` référence exactement un intake.

## 8. Governance (support)

- `Policy` (racine versionnée) : règles d'outils par agent, seuils de risque, portes d'approbation, portes qualité, classification des données, destinations réseau. Invariants : **INV-GOV-1** une politique publiée est immuable et versionnée ; **INV-GOV-2** toute `PolicyDecision` référence la version de politique utilisée et les entrées évaluées.
- `AuditEntry` (append-only) : `sequence`, `occurredAt`, `actor` (humain ou agent + invocation), `action`, `subject`, `outcome`, `previousHash`, `entryHash`. Invariants : **INV-GOV-3** chaîne de hachage vérifiable ; **INV-GOV-4** aucune mise à jour ni suppression.

## 9. Event Delivery (support, M3)

Détails : [`event-delivery.md`](../architecture/event-delivery.md), ADR-0020.

### Agrégat racine : `InboxMessage`

`id`, `consumerName`, `sourceModule`, `sourceEventId`, `eventType`, `schemaVersion`, `payload`, `payloadHash`, `occurredAt`, `receivedAt`, `status` (`PENDING`, `PROCESSING`, `PROCESSED`, `DEAD_LETTERED`), `attempts`, `maxAttempts`, `nextAttemptAt`, `leaseOwner?`, `leaseEpoch?`, `leaseExpiresAt?`, `lastErrorCode?`, `processedAt?`.

**Value objects** : `EventEnvelope` (`envelopeVersion`, `sourceModule`, `eventId`, `eventType`, `schemaVersion`, `occurredAt`, `aggregateType`, `aggregateId`, `idempotencyKey`, `correlationId`, `causationId?`, `payload`), `LeaseOwner`, `RetryPolicy`, `FailureClass` (`TRANSIENT`/`PERMANENT`).

**Événements/faits** : `EventReceived`, `EventLeaseClaimed`, `EventProcessed`, `EventRetryScheduled`, `EventDeadLettered`, `EventReplayed`.

**Invariants** :
- **INV-ED-1** : unicité `(consumerName, sourceModule, sourceEventId)` ; un doublon de handoff est ignoré sans effet.
- **INV-ED-2** : un message n'est marqué `PROCESSED` que dans la transaction des effets métier et si le worker détient encore le lease.
- **INV-ED-3** : au plus un lease actif par message, identifié par `leaseEpoch` monotone vérifié à la confirmation ; un lease expiré est repris de façon idempotente.
- **INV-ED-4** : un événement invalide ou incompatible n'a aucun effet métier et finit en `DEAD_LETTERED`.
- **INV-ED-5** : le relais ne lit que les outbox productrices (`sdd_events` n'est jamais une source de livraison) et ne modifie pas les payloads.
- **INV-ED-6** : toute décision de rejeu DLQ est autorisée et auditée.

## Vue transversale

```mermaid
classDiagram
    class WorkflowRun {
      +WorkflowRunId id
      +WorkflowState state
      +int version
      +transition(command)
    }
    class Artifact {
      +ArtifactId id
      +ArtifactType type
      +ArtifactVersion currentVersion
      +publish(content, provenance)
    }
    class AgentInvocation {
      +InvocationId id
      +AgentId agentId
      +InvocationStatus status
    }
    class ApprovalRequest {
      +ApprovalId id
      +ArtifactRef artifactRef
      +ApprovalStatus status
    }
    class RepositoryWorkspace
    class PullRequestRecord
    class EvidenceBundle
    class ReviewReport
    class Policy

    WorkflowRun ..> Artifact : référence ArtifactRef
    WorkflowRun ..> AgentInvocation : demande via port
    WorkflowRun ..> ApprovalRequest : attend décision
    WorkflowRun ..> RepositoryWorkspace : via port
    RepositoryWorkspace --> PullRequestRecord : produit
    WorkflowRun ..> EvidenceBundle : exige
    WorkflowRun ..> ReviewReport : exige
    ApprovalRequest ..> Artifact : porte sur version+hash
    ReviewReport ..> Artifact : évalue Specification
    EvidenceBundle ..> Artifact : vérifie exigences
    WorkflowRun ..> Policy : évalue via port
```

Les relations en pointillés représentent des références par identifiant/hash à travers des ports ou événements, jamais des références d'objet partagé entre agrégats.
