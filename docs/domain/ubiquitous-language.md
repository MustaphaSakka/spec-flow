# Langage ubiquitaire

Vocabulaire canonique partagé par le produit, la documentation, le code et les spécifications. Les termes sont en français dans la documentation ; les identifiants techniques (en anglais) sont indiqués entre parenthèses et constituent les noms canoniques du modèle.

## Workflow et orchestration

| Terme | Identifiant | Définition |
|---|---|---|
| Workflow | `WorkflowRun` | Exécution complète d'un changement pour une Issue dans un dépôt, de la réception à l'état terminal. |
| État de workflow | `WorkflowState` | Valeur de la machine à états (`RECEIVED`, `ANALYZING`, …, `COMPLETED`, `FAILED`, `CANCELLED`). |
| Étape | `WorkflowStep` | Unité logique du workflow correspondant à une activité (ex. `analyze`, `specify`, `implement`). |
| Transition | `Transition` | Passage validé d'un état à un autre par l'orchestrateur, produisant un événement et une décision de politique. |
| Porte | `Gate` | Point du workflow où une condition (qualité, approbation, politique) doit être satisfaite avant de poursuivre. |
| Orchestrateur | `Orchestrator` | Composant du contexte Workflow, seul propriétaire de l'état et des transitions. |
| Suspension | `Suspension` | État durable dans lequel le workflow attend une décision humaine sans consommer de ressource d'exécution. |
| Reprise | `Resume` | Commande explicite qui sort un workflow suspendu vers l'état suivant autorisé. |
| Escalade | `Escalation` | Suspension vers intervention humaine après épuisement de tentatives, d'itérations ou de budget. |
| Événement de workflow | `WorkflowEvent` | Fait métier nommé, immuable, horodaté, produit par une transition. |
| Clé d'idempotence | `IdempotencyKey` | Valeur unique permettant de dédupliquer une commande ou une étape. |
| Budget | `Budget` | Limite de tokens, de coût ou de durée associée à un workflow. |
| Tentative | `Attempt` | Essai numéroté d'une étape, d'une invocation ou d'un appel externe. |

## Agents et exécution

| Terme | Identifiant | Définition |
|---|---|---|
| Agent | `AgentId` | Rôle spécialisé (Product, Specification, Architecture, Planning, Coding, Testing, Review, PR). |
| Version d'agent | `AgentVersion` | Version du contrat et de l'implémentation d'un agent. |
| Invocation | `AgentInvocation` | Exécution unique et tracée d'un agent sur un contexte donné. |
| Contexte | `AgentContext` | Ensemble explicite et borné des entrées fournies à une invocation (artefacts, métadonnées, consignes). |
| Sortie structurée | `StructuredOutput` | Résultat d'agent conforme à un schéma versionné. |
| Appel d'outil | `ToolCall` | Demande d'exécution d'un outil par un agent, autorisée ou refusée par la politique. |
| Politique d'outils | `ToolPolicy` | Liste blanche d'outils et de portées pour un agent dans une invocation. |
| Bac à sable | `Sandbox` | Environnement isolé, éphémère et borné pour exécuter du code, des commandes ou des tests. |
| Fournisseur LLM | `LlmProvider` | Fournisseur externe de modèles ; abstrait par le port `LlmGateway`. |
| Version de prompt | `PromptVersion` | Version immuable d'un modèle de prompt référencée par chaque invocation. |
| Refus | `Refusal` | Refus explicite de l'agent ou du fournisseur de produire une sortie ; traité comme échec structuré. |

## Spécification et SDD

| Terme | Identifiant | Définition |
|---|---|---|
| Artefact | `Artifact` | Objet documentaire SDD identifié, versionné et immuable (PRD, Specification, Plan, Evidence, etc.). |
| Version d'artefact | `ArtifactVersion` | Contenu immuable d'un artefact, identifié par un numéro de version et un hash. |
| Hash de contenu | `ContentHash` | Empreinte SHA-256 du contenu canonique d'une version d'artefact. |
| Référence d'artefact | `ArtifactRef` | Triple `{artifactId, version, contentHash}` utilisé dans tous les contrats. |
| PRD | `PRD` | Document produit par le Product Agent : problème, objectifs, périmètre, cas d'usage, contraintes. |
| Spécification | `Specification` | Exigences numérotées et critères d'acceptation validables issus du PRD. |
| Plan d'implémentation | `ImplementationPlan` | Découpage en tâches, fichiers concernés, stratégie de test et risques dérivés de la spécification. |
| Changement de code | `CodeChange` | Ensemble de commits/diff sur une branche, lié à un plan et à une spécification. |
| Preuve | `Evidence` | Résultat vérifiable d'une exécution réelle (tests, couverture, environnement) rattaché à un commit. |
| Rapport de revue | `ReviewReport` | Constats structurés et conclusion de la revue d'un diff. |
| Lignée | `Lineage` | Ensemble des liens orientés entre versions d'artefacts (`derives_from`, `supersedes`, `implements`, `verifies`). |
| Provenance | `Provenance` | Métadonnées d'origine d'un artefact : agent ou humain, versions, modèle, exécution, date. |
| Statut de version | `ArtifactStatus` | `DRAFT`, `VALIDATED`, `APPROVED`, `SUPERSEDED` (les états `PENDING_APPROVAL`/`REJECTED` relèvent de la demande d'approbation dans Human Approval, pas du cycle de vie de l'artefact). |
| Traçabilité | `Traceability` | Capacité à relier exigence → tâche → code → test → preuve → PR dans les deux sens. |

## Production SDD Engine (M2)

| Terme | Identifiant | Définition |
|---|---|---|
| Scope de spécification | `SpecificationScope` | Frontière logique d'un projet/changement regroupant les artefacts, le profil et le graphe de traçabilité. |
| Type d'artefact | `ArtifactType` | Type canonique du moteur : `PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`. |
| Définition de type | `ArtifactTypeDefinition` | Version immuable décrivant schéma, producteurs autorisés, dépendances, approbation et règles d'extraction d'un type. |
| Profil d'artefacts | `ArtifactProfile` | Version immuable déclarant types requis/optionnels, liens requis, couverture et surcharges d'approbation d'un scope. |
| Contenu canonique | `CanonicalContent` | Document JSON sérialisé selon `SPEC-CANON-JSON v1`, base du hash et de la validation. |
| Hash de contenu | `ContentHash` | Empreinte `sha256:<hex>` du contenu canonique ; toute altération est détectée. |
| Référence d'artefact (M2) | `ArtifactRef` | `{artifactId, version, contentHash, schemaVersion}` identifiant exactement une version. |
| Version de schéma | `SchemaVersion` | Version immuable du JSON Schema d'un type ; portée par chaque version d'artefact. |
| Statut de version | `ArtifactStatus` | Cycle de vie canonique `DRAFT`, `VALIDATED`, `APPROVED`, `SUPERSEDED`. |
| Fraîcheur | `Freshness` | État dérivé `FRESH`/`STALE` indiquant qu'une dépendance directe a été remplacée. |
| Liaison d'approbation | `ApprovalBinding` | Référence immuable attachant une décision (humaine ou politique) au hash exact d'une version. |
| Rapport de validation | `ValidationReport` | Preuve immuable d'une validation : cible, versions schéma/règles/profil, constats, résultat `PASSED`/`FAILED`/`NEEDS_REVIEW`. |
| Jeu de règles | `ValidationRuleSet` | Ensemble versionné et immuable de règles métier déterministes. |
| Constat | `ValidationFinding` | Écart localisé produit par une validation, avec code, sévérité et caractère bloquant. |
| Analyse sémantique | `SemanticAnalysis` | Analyse consultative (éventuellement LLM) d'ambiguïtés/contradictions, jamais décisionnaire seule. |
| Élément traçable | `TraceElement` | Élément interne identifiable et stable : `Requirement` (`REQ-*`), `AcceptanceCriterion` (`AC-*`), `ArchitectureDecision` (`DECISION-*`). |
| Clé d'élément | `ElementKey` | Identifiant stable et unique d'un élément traçable dans son artefact. |
| Nœud de trace | `TraceNodeRef` | Référence d'un nœud du graphe : version d'artefact, élément ou référence externe. |
| Lien de trace | `TraceLink` | Arête typée et append-only entre deux nœuds (`SPECIFIES`, `IMPLEMENTS`, `ADDRESSES`, `DECOMPOSED_INTO`, `IMPLEMENTED_BY`, `VERIFIED_BY`, `EVIDENCED_BY`, `DERIVES_FROM`, `SUPERSEDES`). |
| Référence externe | `ExternalReference` | Référence à un `CodeChange`, `Test` ou `Evidence` détenu par un autre contexte, sans copie de contenu. |
| Matrice de couverture | `TraceabilityMatrix` | Rapport déterministe des exigences couvertes/non couvertes et des tâches orphelines. |
| Tâche d'infrastructure | `ChoreTask` | Tâche sans exigence liée, autorisée si `kind=chore` avec justification acceptée. |
| Acteur | `Actor` | Identité d'un appelant : `AgentActor` (rôle, version, invocation, prompt, modèle), `HumanActor` ou `SystemActor`. |
| Clé d'idempotence (M2) | `IdempotencyKey` | Clé unique d'une commande du moteur, garantissant un seul effet et le rejeu du résultat. |
| Version attendue | `ExpectedVersion` | Version de l'artefact sur laquelle une commande s'appuie, pour la concurrence optimiste. |

## Approbation humaine

| Terme | Identifiant | Définition |
|---|---|---|
| Demande d'approbation | `ApprovalRequest` | Demande adressée à un humain de statuer sur une version d'artefact selon une règle de politique. |
| Décision d'approbation | `ApprovalDecision` | Verdict humain (`APPROVED`/`REJECTED`), auteur, horodatage, motif, lié au hash de l'artefact. |
| Approbateur | `Approver` | Humain authentifié et autorisé pour le dépôt et le workflow. |
| Expiration | `Expiry` | Échéance au-delà de laquelle une demande ou une approbation n'est plus valide. |
| Révocation | `Revocation` | Annulation d'une approbation non encore consommée. |
| Dérogation | `Waiver` | Décision humaine explicite et motivée de passer outre une porte qualité non satisfaite. |

## Dépôt, qualité, gouvernance

| Terme | Identifiant | Définition |
|---|---|---|
| Connexion de dépôt | `RepositoryConnection` | Installation GitHub et configuration d'un dépôt traité par SpecFlow. |
| Espace de travail | `RepositoryWorkspace` | Copie de travail isolée et éphémère, associée à une branche et à un commit de base. |
| Enregistrement de PR | `PullRequestRecord` | Référence interne à une Pull Request GitHub créée par SpecFlow. |
| Changement de référence | `BaseCommit` / `HeadCommit` | Commit de départ configuré et dernier commit candidat du workflow. |
| Porte qualité | `QualityGate` | Critère configurable (tests, couverture, revue, traçabilité) bloquant la progression s'il échoue. |
| Constat | `Finding` | Observation de revue localisée (fichier, ligne), catégorisée, avec sévérité et justification. |
| Sévérité | `Severity` | Criticité d'un constat (`BLOCKER`, `MAJOR`, `MINOR`, `INFO`). |
| Classification de risque | `RiskLevel` | Niveau de risque évalué (`LOW`, `MEDIUM`, `HIGH`, `CRITICAL`) orientant les approbations. |
| Politique | `Policy` | Ensemble versionné de règles (outils, risque, portes, approbations, données). |
| Décision de politique | `PolicyDecision` | Résultat auditable d'une évaluation : autoriser, refuser ou exiger une approbation, avec règle et motif. |
| Journal d'audit | `AuditLog` | Journal append-only chaîné par hash des commandes, transitions, décisions et appels d'outils. |
| Fournisseur approuvé | `ApprovedProvider` | Fournisseur LLM ou destination réseau autorisé pour une classification de données donnée. |

## Ingestion GitHub (M1)

| Terme | Identifiant | Définition |
|---|---|---|
| Livraison de webhook | `WebhookDelivery` | Enregistrement d'une réception webhook GitHub authentifiée et de son résultat terminal (acceptée, ignorée, doublon, refusée). |
| Identifiant de livraison | `DeliveryId` | Valeur de `X-GitHub-Delivery`, clé d'idempotence d'une livraison. |
| Intake d'Issue | `IssueIntake` | Décision d'acceptation d'une Issue activée, accompagnée du snapshot normalisé et prête pour `WorkflowRequested`. |
| Snapshot d'Issue | `IssueSnapshot` | Vue bornée et immuable d'une Issue (titre, corps, auteur, labels, état, URL, dates) ; le contenu textuel est non fiable. |
| Dépôt enregistré | `RegisteredRepository` | Configuration autorisée d'un dépôt : installation, branche par défaut, label d'activation, état actif, version de politique. |
| Label d'activation | `ActivationLabel` | Label GitHub dédié (défaut `specflow`, configurable par dépôt) dont la présence déclenche l'activation d'une Issue. |
| Politique d'activation | `ActivationPolicy` | Ensemble des règles d'éligibilité : actions déclenchantes, état de l'Issue, label, dépôt/installation. |
| Décision d'activation | `ActivationDecision` | Résultat motivé de l'évaluation d'activation (`activated`, raison, label, version de politique). |
| Demande de workflow | `WorkflowRequested` | Événement versionné `WorkflowRequested.v1` écrit dans l'outbox pour préparer le `WorkflowRun` futur ; jamais créé dans M1. |
| Signataire webhook | `WebhookSignature` | En-tête `X-Hub-Signature-256` (`sha256=<hex>`) vérifié par HMAC SHA-256 sur le corps brut. |
| Secret de webhook | `WebhookSecret` | Secret partagé avec GitHub pour signer les livraisons ; courant et précédent pendant une rotation. |

## Orchestration, Human Approval et Event Delivery (M3)

| Terme | Identifiant | Définition |
|---|---|---|
| WorkflowRun | `WorkflowRun` | Agrégat d'exécution d'un changement : issue source, scope SDD, état, cycle, révision, limites. |
| Cycle de workflow | `CycleNumber` | Numéro de cycle d'un WorkflowRun pour une même Issue ; incrémenté par une relance explicite. |
| Étape | `WorkflowStep` | Unité d'exécution d'un workflow (`PENDING`, `LEASED`, `SUCCEEDED`, `FAILED`, `CANCELLED`), avec tentatives et leases. |
| Tentative d'étape | `StepAttempt` | Exécution numérotée d'une étape, historisée, identifiée par `(runId, stepName, attempt)`. |
| Lease d'étape | `StepLease` | Bail temporaire attribué à un worker pour exécuter une étape (propriétaire, échéance, heartbeat, fencing). |
| Relance | `RerunWorkflow` | Commande humaine autorisée créant un nouveau cycle lié pour un workflow terminal. |
| Annulation | `CancelWorkflow` | Commande idempotente arrêtant un workflow à un point sûr sans planifier de suite. |
| Escalade | `Escalation` | Suspension nécessitant une intervention humaine (obsolescence, approbation invalidée, limites, blocage). |
| Exécuteur d'étape | `StepExecutorPort` | Port déléguant l'exécution d'une étape (M4 agents) sans transfert de propriété de l'état. |
| Événement de workflow | `WorkflowEvent` | Événement versionné d'orchestration (`WorkflowStarted`, `StepScheduled`, `WorkflowEscalated`, etc.). |
| Demande d'approbation | `ApprovalRequest` | Demande typée ciblant un artefact exact ou une porte de workflow, avec politique, échéance et statut propre. |
| Cible d'approbation | `ApprovalTarget` | `ARTIFACT` (`ArtifactRef` exact) ou `WORKFLOW_GATE` (`workflowRunId`, porte, hash de contexte). |
| Décision d'approbation | `ApprovalDecision` | Verdict humain unique (`APPROVED`/`REJECTED`) avec approbateur vérifié, horodatage, motif et hash cible. |
| Statut de demande | `ApprovalStatus` | `PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED` (distinct du statut d'artefact et de l'état du workflow). |
| Expiration d'approbation | `ApprovalExpired` | Passage automatique d'une demande/approbation échue et événement associé. |
| Révocation | `ApprovalRevoked` | Annulation humaine motivée d'une approbation ou demande en attente. |
| Identité d'approbateur | `ApproverPrincipal` | Identité vérifiée par un port externe (sujet, rôles) sans stockage de secrets. |
| Politique d'approbation | `ApprovalPolicy` | Règles versionnées (rôles, `four-eyes`, échéances, seuils) évaluées via port ou instantané. |
| Pont SDD | `ApprovalBridge` | Consommateur idempotent des événements `Approval*` vers les commandes M2 existantes. |
| Enveloppe d'événement | `EventEnvelope` | Contrat interne normalisé (`envelopeVersion`, source, eventId, type, schemaVersion, agrégat, idempotencyKey, corrélation, payload). |
| Relais d'outbox | `OutboxRelay` | Composant qui remet les événements d'outbox vers les inbox des consommateurs abonnés. |
| Inbox | `InboxMessage` | Message reçu par un consommateur, dédupliqué par `(consumerName, sourceModule, sourceEventId)`. |
| Lease de consommation | `LeaseOwner` | Propriétaire temporaire d'un message d'inbox ; vérifié au commit (fencing). |
| Backoff et jitter | `RetryPolicy` | Politique de nouvelle tentative bornée avec délai exponentiel et aléa. |
| Dead Letter Queue | `DeadLetter` | Isolation des événements invalides ou définitivement en échec, avec motif et rejeu audité. |
| Recovery | `Recovery` | Reprise après redémarrage des outbox non publiées, messages en attente et leases expirés. |
| Réconciliation | `Reconciliation` | Détection des incohérences (retards, leases, DLQ, workflows bloqués, approbations échues). |
| Corrélation / causation | `CorrelationId`, `CausationId` | Identifiants reliant un événement à une chaîne causale et à un workflow/de une décision. |
