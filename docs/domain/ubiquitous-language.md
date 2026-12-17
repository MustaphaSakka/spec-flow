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
| Statut d'artefact | `ArtifactStatus` | `DRAFT`, `VALIDATED`, `PENDING_APPROVAL`, `APPROVED`, `REJECTED`, `SUPERSEDED`. |
| Traçabilité | `Traceability` | Capacité à relier exigence → tâche → code → test → preuve → PR dans les deux sens. |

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
