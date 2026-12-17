# Machine à états du workflow

> **M3** : les déclencheurs événementiels M3 (événements SDD, événements Human Approval `WORKFLOW_GATE`, étapes/leases, escalade sur obsolescence) sont précisés dans [`workflow-orchestrator.md`](../architecture/workflow-orchestrator.md).

L'orchestrateur (`workflow`) est l'unique propriétaire de l'état d'un `WorkflowRun`. La table de transitions ci-dessous est **normative** : toute transition non listée est refusée (HTTP 409 / erreur de domaine) et auditée sans modifier l'état.

## 1. États

| État | Nature | Description | Ressources actives |
|---|---|---|---|
| `RECEIVED` | Actif (initial) | Issue acceptée, workflow enregistré, en attente de planification | Aucune |
| `ANALYZING` | Actif | Product Agent produit le PRD | Oui |
| `AWAITING_CLARIFICATION` | **Suspendu** | Une clarification est demandée à un humain (auteur/opérateur) | Aucune |
| `SPECIFYING` | Actif | Specification Agent produit la spécification | Oui |
| `AWAITING_SPEC_APPROVAL` | **Suspendu** | Porte d'approbation humaine sur la spécification | Aucune |
| `ARCHITECTING` | Actif | Architecture Agent analyse impacts et approche | Oui |
| `PLANNING` | Actif | Planning Agent produit le plan d'implémentation | Oui |
| `AWAITING_PLAN_APPROVAL` | **Suspendu** | Porte d'approbation humaine sur le plan | Aucune |
| `IMPLEMENTING` | Actif | Coding Agent implémente dans l'espace isolé | Oui |
| `TESTING` | Actif | Testing Agent exécute les tests dans le bac à sable | Oui |
| `REVIEWING` | Actif | Review Agent produit son rapport | Oui |
| `AWAITING_PR_APPROVAL` | **Suspendu** | Porte d'approbation humaine avant création de PR | Aucune |
| `CREATING_PR` | Actif | PR Agent prépare et crée la Pull Request | Oui |
| `ESCALATED` | **Suspendu** | Intervention humaine requise (budget, itérations, expiration, ambiguïté majeure) | Aucune |
| `COMPLETED` | **Terminal** | Pull Request créée | Aucune |
| `FAILED` | **Terminal** | Échec définitif avec motif | Aucune |
| `CANCELLED` | **Terminal** | Annulation demandée et traitée | Aucune |

## 2. Diagramme

```mermaid
stateDiagram-v2
    [*] --> RECEIVED


    RECEIVED --> ANALYZING: WorkflowStarted
    ANALYZING --> SPECIFYING: AgentResultAccepted(PRD)
    ANALYZING --> AWAITING_CLARIFICATION: ClarificationRequested
    SPECIFYING --> AWAITING_CLARIFICATION: ClarificationRequested
    ARCHITECTING --> AWAITING_CLARIFICATION: ClarificationRequested
    PLANNING --> AWAITING_CLARIFICATION: ClarificationRequested
    AWAITING_CLARIFICATION --> ANALYZING: ClarificationProvided
    AWAITING_CLARIFICATION --> SPECIFYING: ClarificationProvided
    AWAITING_CLARIFICATION --> ARCHITECTING: ClarificationProvided
    AWAITING_CLARIFICATION --> PLANNING: ClarificationProvided

    SPECIFYING --> AWAITING_SPEC_APPROVAL: SpecValidated + gate requise
    SPECIFYING --> ARCHITECTING: SpecValidated + sans gate
    AWAITING_SPEC_APPROVAL --> ARCHITECTING: ApprovalGranted (hash conforme)
    AWAITING_SPEC_APPROVAL --> SPECIFYING: ApprovalRejected (feedback)
    AWAITING_SPEC_APPROVAL --> ESCALATED: ApprovalExpired / ApprovalRevoked

    ARCHITECTING --> PLANNING: AgentResultAccepted(ArchitectureNotes)

    PLANNING --> AWAITING_PLAN_APPROVAL: PlanValidated + gate requise
    PLANNING --> IMPLEMENTING: PlanValidated + sans gate
    AWAITING_PLAN_APPROVAL --> IMPLEMENTING: ApprovalGranted (hash conforme)
    AWAITING_PLAN_APPROVAL --> PLANNING: ApprovalRejected (feedback)
    AWAITING_PLAN_APPROVAL --> ESCALATED: ApprovalExpired / ApprovalRevoked

    IMPLEMENTING --> TESTING: CodeChangeProduced
    TESTING --> REVIEWING: TestsExecuted + tests obligatoires OK
    TESTING --> IMPLEMENTING: TestsFailed (correctible, itérations < max)
    TESTING --> ESCALATED: IterationsExhausted

    REVIEWING --> AWAITING_PR_APPROVAL: ReviewCompleted(PASS) + portes OK + gate PR requise
    REVIEWING --> CREATING_PR: ReviewCompleted(PASS) + portes OK + sans gate PR
    REVIEWING --> IMPLEMENTING: ReviewCompleted(CHANGES_REQUESTED) + itérations < max
    REVIEWING --> ESCALATED: IterationsExhausted / décision humaine requise

    AWAITING_PR_APPROVAL --> CREATING_PR: ApprovalGranted (hash conforme)
    AWAITING_PR_APPROVAL --> IMPLEMENTING: ApprovalRejected(scope=CODE)
    AWAITING_PR_APPROVAL --> PLANNING: ApprovalRejected(scope=SCOPE)
    AWAITING_PR_APPROVAL --> ESCALATED: ApprovalExpired / ApprovalRevoked

    CREATING_PR --> COMPLETED: PullRequestCreated
    CREATING_PR --> FAILED: PullRequestFailed (permanent)

    ESCALATED --> PLANNING: ReplanRequested
    ESCALATED --> IMPLEMENTING: ResumeRequested
    ESCALATED --> FAILED: AbandonRequested
    ESCALATED --> CANCELLED: CancelRequested

    note right of AWAITING_CLARIFICATION
        Retour vers l'état d'origine (suspendedFrom)
        parmi ANALYZING, SPECIFYING, ARCHITECTING, PLANNING
    end note

    note right of ESCALATED
        Tout état non terminal peut aussi
        échouer (FAILED) ou être annulé (CANCELLED)
    end note
```

> La réconciliation des branches « gate requise / sans gate » est effectuée par le `PolicyEvaluator` au moment de la validation de l'artefact. Toute transition issue d'un état actif vers un état suspendu ou terminal libère les leases.

## 3. Table des transitions (normative)

| # | De | Vers | Événement déclencheur | Garde / conditions | Effets |
|---|---|---|---|---|---|
| T01 | `RECEIVED` | `ANALYZING` | `WorkflowStarted` | Workflow accepté par la politique initiale | Crée l'étape `analyze` |
| T02 | `ANALYZING` | `SPECIFYING` | `AgentResultAccepted` (PRD valide) | Sortie conforme, PRD publié | Publie PRD v1 lié à l'Issue ; planifie `specify` |
| T03 | `ANALYZING` | `AWAITING_CLARIFICATION` | `ClarificationRequested` | Agent renvoie `NEEDS_CLARIFICATION` | Enregistre questions ; suspend |
| T04 | `SPECIFYING` | `AWAITING_SPEC_APPROVAL` | `SpecValidated` | Politique exige porte `SPEC` | Ouvre `ApprovalRequest` liée au hash de la spécification |
| T05 | `SPECIFYING` | `ARCHITECTING` | `SpecValidated` | Politique n'exige pas de porte | Marque spécification validée ; planifie `architect` |
| T06 | `SPECIFYING` | `AWAITING_CLARIFICATION` | `ClarificationRequested` | Ambiguïté bloquante | Suspend avec questions |
| T07 | `ARCHITECTING` | `PLANNING` | `AgentResultAccepted` | Notes d'architecture valides | Enregistre notes liées à la spec ; planifie `plan` |
| T08 | `PLANNING` | `AWAITING_PLAN_APPROVAL` | `PlanValidated` | Politique exige porte `PLAN` | Ouvre `ApprovalRequest` liée au hash du plan |
| T09 | `PLANNING` | `IMPLEMENTING` | `PlanValidated` | Politique n'exige pas de porte | Prépare workspace ; planifie `implement` |
| T10 | `PLANNING` | `AWAITING_CLARIFICATION` | `ClarificationRequested` | Ambiguïté bloquante | Suspend avec questions |
| T11 | `AWAITING_CLARIFICATION` | `ANALYZING` \| `SPECIFYING` \| `ARCHITECTING` \| `PLANNING` | `ClarificationProvided` | Réponse fournie et `target = suspendedFrom` | Réinjecte la réponse dans le contexte de l'étape d'origine |
| T12 | `AWAITING_SPEC_APPROVAL` | `ARCHITECTING` | `ApprovalGranted` | Décision humaine pour le hash exact, non expirée | Consomme l'approbation ; planifie `architect` |
| T13 | `AWAITING_SPEC_APPROVAL` | `SPECIFYING` | `ApprovalRejected` | Motif fourni | Transmet feedback ; nouvelle version attendue |
| T14 | `AWAITING_PLAN_APPROVAL` | `IMPLEMENTING` | `ApprovalGranted` | Hash conforme, non expirée | Consomme l'approbation ; prépare workspace |
| T15 | `AWAITING_PLAN_APPROVAL` | `PLANNING` | `ApprovalRejected` | Motif fourni | Transmet feedback ; replanifie |
| T16 | `IMPLEMENTING` | `TESTING` | `CodeChangeProduced` | Commit enregistré sur branche dédiée | Enregistre `CodeChange` ; planifie `test` |
| T17 | `TESTING` | `REVIEWING` | `TestsExecuted` | Preuve valide ; tests obligatoires réussis | Enregistre `EvidenceBundle` ; planifie `review` |
| T18 | `TESTING` | `IMPLEMENTING` | `TestsFailed` | Échec correctible et `iterationCounts[coding] < max` | Incrémente compteur ; transmet échecs au Coding Agent |
| T19 | `TESTING` | `ESCALATED` | `IterationsExhausted` | Échecs persistants au-delà du max | Suspend pour décision humaine |
| T20 | `REVIEWING` | `AWAITING_PR_APPROVAL` | `ReviewCompleted(PASS)` + portes OK | Politique exige porte `PR` | Ouvre demande liée au manifeste de changement (diff + evidence) |
| T21 | `REVIEWING` | `CREATING_PR` | `ReviewCompleted(PASS)` + portes OK | Politique sans porte `PR` | Planifie `pr` |
| T22 | `REVIEWING` | `IMPLEMENTING` | `ReviewCompleted(CHANGES_REQUESTED)` | Constats bloquants, `iterationCounts[review] < max` | Transmet constats ; revient au Coding Agent |
| T23 | `REVIEWING` | `ESCALATED` | `IterationsExhausted` / `PolicyEscalation` | Max atteint ou règle de politique | Suspend pour décision humaine |
| T24 | `AWAITING_PR_APPROVAL` | `CREATING_PR` | `ApprovalGranted` | Hash du manifeste conforme, non expirée | Consomme l'approbation ; planifie `pr` |
| T25 | `AWAITING_PR_APPROVAL` | `IMPLEMENTING` | `ApprovalRejected(scope=CODE)` | Motif orienté code | Transmet feedback ; nouvelle implémentation |
| T26 | `AWAITING_PR_APPROVAL` | `PLANNING` | `ApprovalRejected(scope=SCOPE)` | Motif orienté périmètre | Replanification avec feedback |
| T27 | `CREATING_PR` | `COMPLETED` | `PullRequestCreated` | PR confirmée (existante ou créée) | Enregistre `PullRequestRecord` ; émet `WorkflowCompleted` |
| T28 | `CREATING_PR` | `FAILED` | `PullRequestFailed` | Erreur permanente ou tentatives épuisées | Enregistre motif |
| T29 | `ESCALATED` | `PLANNING` | `ReplanRequested` | Humain autorisé, éventuellement budget ajusté | Reprend avec feedback |
| T30 | `ESCALATED` | `IMPLEMENTING` | `ResumeRequested` | Humain autorisé, budget/waiver éventuel | Reprend l'implémentation |
| T31 | `ESCALATED` | `FAILED` | `AbandonRequested` | Humain autorisé | Motif d'abandon |
| T32 | `AWAITING_SPEC_APPROVAL` / `AWAITING_PLAN_APPROVAL` / `AWAITING_PR_APPROVAL` | `ESCALATED` | `ApprovalExpired` / `ApprovalRevoked` | Décision absente ou révoquée | Émet événement d'escalade |
| T33 | Tout état non terminal | `CANCELLED` | `CancelRequested` | Point sûr atteint (aucun effet externe en cours) | Enregistre effets produits à nettoyer ; émet `WorkflowCancelled` |
| T34 | Tout état actif | `FAILED` | `StepFailed` | Erreur permanente ou tentatives épuisées | Enregistre motif et diagnostics |
| T35 | Tout état actif | `ESCALATED` | `BudgetExceeded` / `PolicyEscalation` | Budget épuisé ou règle d'escalade | Suspend, alerte budget |
| T36 | `ESCALATED` | `CANCELLED` | `CancelRequested` | — | Termine en annulation |
| T37 | `AWAITING_CLARIFICATION` | `CANCELLED` / `FAILED` | `CancelRequested` / `ClarificationExpired` | Échéance de clarification dépassée | Termine ou escalade selon politique |

**Transitions interdites (exemples)** : `RECEIVED → IMPLEMENTING`, `ANALYZING → CREATING_PR`, `TESTING → COMPLETED`, `COMPLETED → *`, `FAILED → *`, `CANCELLED → *`, et toute transition d'un état suspendu sans événement de décision ou de reprise autorisé.

## 4. Événements de workflow

Événements émis par les transitions (nommés, versionnés, persistés avec la transition dans l'outbox) :

| Événement | Émis lors de | Consommateurs typiques |
|---|---|---|
| `WorkflowStarted` | `RECEIVED → ANALYZING` | Observabilité, audit |
| `StepEntered` | Entrée dans une étape active | Observabilité |
| `ClarificationRequested` / `ClarificationProvided` | Suspension / reprise clarification | Notifications, audit |
| `SpecValidated` | Validation de la spécification | Approbation ou Architecture |
| `ApprovalRequested` | Ouverture d'une porte | Contexte Human Approval |
| `ApprovalGranted` / `ApprovalRejected` / `ApprovalExpired` / `ApprovalRevoked` | Décision ou expiration | Workflow, audit |
| `CodeChangeProduced` | Commit produit | Qualité, audit |
| `TestsExecuted` / `TestsFailed` | Fin d'exécution des tests | Workflow, qualité |
| `ReviewCompleted` | Fin de revue | Workflow, qualité |
| `QualityGateEvaluated` / `QualityGateFailed` | Évaluation des portes | Workflow, gouvernance |
| `PullRequestCreated` | PR confirmée | Workflow, audit |
| `BudgetExceeded` | Dépassement de budget | Workflow, alertes |
| `WorkflowSuspended` / `WorkflowResumed` | Entrée/sortie d'état suspendu | Observabilité |
| `WorkflowEscalated` | Entrée dans `ESCALATED` | Notifications, opérateur |
| `WorkflowCompleted` / `WorkflowFailed` / `WorkflowCancelled` | État terminal | Observabilité, notifications |

## 5. Règles de garde transverses

1. Toute transition est évaluée par le `PolicyEvaluator` lorsque la politique l'exige (risque, porte, budget) ; la décision est persistée avec la transition.
2. L'entrée dans un état suspendu (`AWAITING_*`, `ESCALATED`) libère tout bail actif et ne planifie aucune étape tant qu'une commande de reprise/décision n'est pas traitée.
3. Les gardes numériques (compteurs d'itérations, budgets, tentatives) sont vérifiées avant la transition et mises à jour dans la même transaction.
4. Une transition est conditionnée à la version d'agrégat chargée (verrou optimiste) ; un conflit de version provoque un rejet ou une nouvelle tentative de traitement idempotente selon le type de commande.
5. Un artefact modifié après approbation invalide l'approbation : la commande `ApprovalGranted` pour un hash devenu obsolète est rejetée.
