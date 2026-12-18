# Workflow Orchestrator (M3)

Bounded context `workflow` (module cible `src/specflow/workflow/`, schéma PostgreSQL `workflow`). Voir ADR-0021. Propriétaire de l'état et des transitions ; n'exécute aucun agent ni LLM en M3.

## 1. Responsabilités et frontières

- **Possède** : `WorkflowRun`, `WorkflowStep`/`StepAttempt`, table de transitions/gardes, leases d'étapes, commandes d'orchestration, événements de cycle de vie, historique d'exécution.
- **Délègue** : spécification via port applicatif SDD (`CreateScope`, `GetArtifact` en lecture), exécution d'étapes via `StepExecutorPort` (M4), approbations via événements/ports Human Approval.
- **Ne possède pas** : artefacts SDD, décisions d'approbation, code/tests/PR, politiques globales, identités humaines. Aucun accès direct aux tables `specification`, `approval`, `code_repository`, `quality_review`.

## 2. Agrégats et modèle

| Élément | Champs clés | Invariants |
|---|---|---|
| `WorkflowRun` (racine) | `id`, `repositoryId`, `issueNumber`, `sourceIntakeId`, `sourceDeliveryId`, `requestEventId`, `requestIdempotencyKey`, `scopeId`, `state`, `cycle`, `previousWorkflowRunId?`, `revision`, `correlationId`, `policyVersion`, `riskLevel?`, compteurs/limites, `terminalReason?`, timestamps | transitions autorisées uniquement ; états terminaux immuables ; un seul actif par Issue ; cycle monotone ; `scopeId` immuable |
| `WorkflowStep` (entité) | `id`, `stepName`, `state` (`PENDING|LEASED|SUCCEEDED|FAILED|CANCELLED`), `attempt`, `idempotencyKey=(runId,step,attempt)`, `maxAttempts`, `leaseOwner?`, `leaseExpiresAt?`, `nextAttemptAt?`, `lastErrorCode?`, timestamps | au plus un lease actif par étape ; tentative unique par clé ; états terminaux figés |
| `StepAttempt` (entité) | `attemptNumber`, `status`, `startedAt`, `finishedAt?`, `errorCode?`, `executorRef?` | une ligne par tentative, jamais supprimée ni renumérotée ; son statut évolue jusqu’à un état terminal (historique des tentatives distinct de `workflow_transitions`) |

`StepExecutorPort` retourne un résultat normalisé ; l'orchestrateur seul décide de la transition. Sans adaptateur (cas M3), l'étape reste `PENDING` sans faux succès.

## 3. Entrée, unicité et relance

- Consommation de `WorkflowRequested.v1` via Event Delivery (inbox) → création `WorkflowRun` `RECEIVED`, création/récupération du `SpecificationScope` via port SDD (acteur `SYSTEM` autorisé par M2 pour `CreateScope`), persistance `scopeId`, événement `WorkflowStarted` → planification `analyze` (`ANALYZING`).
- Idempotence : unique `request_event_id`, unique `request_idempotency_key` (M1 `github:issue:{repo_id}:{issue_number}`).
- **Unicité active** : index unique partiel `(repository_id, issue_number)` pour `state NOT IN ('COMPLETED','FAILED','CANCELLED')` ; une course concurrente aboutit à un doublon idempotent.
- **Relance (OQ-15 partiel)** : `RerunWorkflow` par mainteneur/opérateur humain uniquement, depuis un état terminal et sans workflow actif ; crée un nouveau cycle `cycle+1` lié (`previousWorkflowRunId`), nouvelle clé `manual-rerun:{previousId}:{cycle}` ; l'ancien cycle reste intact. La réactivation automatique GitHub après terminaison reste ouverte (nécessiterait une évolution M1).
- **Autorisation des commandes (M3.1)** : `CancelWorkflow`, `RerunWorkflow`, reprise et abandon d'escalade sont réservés aux acteurs `HUMAN` de rôle `maintainer` ou `operator`. Aucun acteur `SYSTEM` ni `AGENT` n'est autorisé sur ces commandes en M3.1 (aucune exception système n'est nécessaire dans le périmètre livré).
- **Frontière transactionnelle SDD M2 / Workflow M3.1** : `create_scope` est exécuté via le port applicatif `SpecificationEngine` (transaction M2 propre) et ne forme pas une transaction distribuée atomique avec la transaction workflow. La reprise est sûre car `scope_id` est déterministe (`uuid5` sur dépôt/Issue) et la création M2 est idempotente : un scope créé avant un rollback workflow est simplement retrouvé/réutilisé au retry, sans doublon ni perte d'événement.

## 4. Machine à états et déclencheurs

Les 17 états et transitions de référence restent ceux de [`docs/workflows/state-machine.md`](../workflows/state-machine.md). M3 précise les déclencheurs événementiels et gardes :

| Événement / commande | État courant attendu | Effet |
|---|---|---|
| `WorkflowRequested.v1` | — (création) | `RECEIVED` → `ANALYZING` ; étape `analyze` planifiée |
| `ArtifactValidated` / `ArtifactApproved` | `AWAITING_*` compatible | Transition vers l'état suivant prévu si artefact du scope correspond et gardes satisfaites |
| `ArtifactSuperseded` / `ArtifactBecameStale` / `ApprovalBindingInvalidated` | workflow actif dépendant de l'artefact | `ESCALATED` avec motif normalisé (pas de poursuite silencieuse) |
| `ApprovalGranted` (Human Approval, cible `WORKFLOW_GATE`) | gate correspondante en attente | Transition de reprise prévue |
| `ApprovalRejected` (Human Approval, cibles `WORKFLOW_GATE` ou `ARTIFACT`) | gate correspondante en attente | Transition de révision prévue (SPEC→SPECIFYING, PLAN→PLANNING, PR→IMPLEMENTING/PLANNING selon contexte) ; pour `ARTIFACT`, résolution du scope |
| `ApprovalExpired` / `ApprovalRevoked` (Human Approval, cibles `WORKFLOW_GATE` ou `ARTIFACT`) | gate correspondante en attente ou artifact requis | `ESCALATED` |
| `ApprovalBindingInvalidated` (M2, statut `EXPIRED` ou `REVOKED`) | artifact requis par un workflow actif | `ESCALATED` |
| `StepExecutor` résultat normalisé | étape `LEASED` | En M3.1, l'orchestrateur enregistre la tentative (`SUCCEEDED`/`FAILED`/retry) sans inventer de résultat métier ni de transition aval ; un succès laisse le workflow en attente de l'événement M2/suivant qui reste seul déclencheur. Transitions aval agents/PR réservées M4 |
| `CancelWorkflow` | état non terminal | `CANCELLED` au point sûr, aucune nouvelle étape |
| `RerunWorkflow` | état terminal, aucun actif | Nouveau `WorkflowRun` `RECEIVED` cycle+1 |

Garde générique : l'événement doit être corrélé au bon `WorkflowRun` (cache `artifact_id → scope_id` pour les événements M2 sans scope, `scope_id` direct sinon, `workflow_run_id` pour `WORKFLOW_GATE`), correspondre à l'état courant et être idempotent ; un événement inattendu est journalisé et ignoré.

### Matrice des états en M3.1

| Etat | M3.1 | Déclencheur / limite |
|---|---|---|
| `RECEIVED` | Transitoire dans la transaction d'intake/relance | `RECEIVED → ANALYZING` atomique (`WorkflowStarted`) ; pas de persistance durable à `RECEIVED` |
| `ANALYZING` | Oui | Intake `WorkflowRequested.v1` ; succès d'étape = attente d'événement M2 |
| `SPECIFYING` | Oui (transitoire ou via PRD) | `ArtifactValidated` ; peut être traversé dans le même handler jusqu'à la porte |
| `AWAITING_SPEC_APPROVAL` | Oui | `ArtifactValidated` fonctionnelle/technique avec gate ; reprise `ArtifactApproved` ou `ApprovalGranted` |
| `ARCHITECTING` | Oui | `ArtifactApproved`/`ApprovalGranted` ; `ArtifactValidated` architecture → `PLANNING` |
| `PLANNING` | Oui | `ArtifactValidated` architecture ou rejet plan/PR |
| `AWAITING_PLAN_APPROVAL` | Oui | `ArtifactValidated` plan avec gate ; reprise `ArtifactApproved`/`ApprovalGranted` |
| `IMPLEMENTING` | Oui | `ArtifactApproved` plan ou `ApprovalGranted` ; aucune transition aval M3.1 sans contrat d'agent |
| `ESCALATED` | Oui | Obsolescence/invalidation, expiration/révocation, échec permanent, retries/durée épuisés |
| `FAILED` | Oui | Erreur permanente d'étape, abandon d'escalade, repli durée |
| `CANCELLED` | Oui | `CancelWorkflow` par humain autorisé |
| `AWAITING_CLARIFICATION` | Déclaré, réservé | Aucun contrat d'événement de clarification en M3.1 |
| `TESTING`, `REVIEWING`, `AWAITING_PR_APPROVAL`, `CREATING_PR`, `COMPLETED` | Déclarés, réservés M4 | Requièrent les contrats agents/code/revue/PR ; aucune complétion E2E n'est simulée en M3.1 (pas de `CREATING_PR → COMPLETED` artificiel, pas de `WorkflowCompleted` fabriqué) |

### Résolution de corrélation M2 et coût

- Si le payload M2 contient `scope_id` (`ArtifactVersionCreated`, `ExternalReferenceLinked`), il est utilisé directement : **0 requête**.
- Sinon `artifact_id → scope_id` est résolu par `GetArtifact` (port de lecture publié M2) puis stocké dans `workflow.artifact_scope_index` (mapping immuable). Coût : **au plus une requête par artefact**, pas par événement ; lookup local `scope_id → WorkflowRun` via index.
- Échec transitoire du SDD → retry inbox ; artefact inconnu/inexistant → erreur permanente/DLQ + alerte (ne devrait pas arriver car l'événement et l'artefact sont commités ensemble).
- Les événements M3 émis par le workflow portent `correlation_id` et `causation_id` pour éviter toute résolution en aval.

## 5. Étapes, leases, timeouts et reprises

```mermaid
stateDiagram-v2
    [*] --> PENDING: transition planifie l'étape
    PENDING --> LEASED: claim worker (FOR UPDATE SKIP LOCKED)\nlease_owner + lease_epoch++ + lease_expires_at
    LEASED --> LEASED: heartbeat (extend lease_expires_at)
    LEASED --> SUCCEEDED: résultat normalisé\n+ fencing lease_owner & lease_epoch OK\n+ tentative enregistrée
    LEASED --> FAILED: erreur permanente / timeout\nou tentatives épuisées
    LEASED --> PENDING: erreur transitoire / lease expiré\nnext_attempt_at (backoff+jitter)
    PENDING --> CANCELLED: annulation
    LEASED --> CANCELLED: point sûr (résultat ignoré)
    SUCCEEDED --> [*]
    FAILED --> [*]
    CANCELLED --> [*]
```

- Un worker réclame une étape avec `FOR UPDATE SKIP LOCKED`, obtient un lease portant un `lease_epoch` monotone, envoie des heartbeats et confirme le résultat dans la transaction de transition par une mise à jour conditionnelle vérifiant `lease_owner` et `lease_epoch` (dernière instruction avant commit) ; si le fencing échoue, la transaction entière est annulée et le résultat n'est pas enregistré. La tentative est historisée même en échec.
- Timeouts configurables par tentative/étape/workflow ; dépassement → retry ou escalade/échec selon politique.
- Échec transitoire → retry backoff+jitter borné ; erreur permanente ou tentatives épuisées → `FAILED` ou `ESCALATED` (raison normalisée).
- Reprise après crash : les leases expirés sont récupérés, aucune dépendance à la mémoire de processus ; réconciliation détecte les workflows actifs bloqués et alerte/escalade selon politique.
- **Succès d'étape en M3.1** : un résultat `SUCCEEDED` clôt la tentative et l'étape sans fabriquer de transition aval non prévue par les événements disponibles. Le workflow reste dans son état courant en attente de l'événement M2/approbation suivant ; la réconciliation considère qu'une étape `SUCCEEDED` pour l'état courant est « en attente d'événement externe » et ne la classe pas bloquée (`missing_active_step`). Les états aval `TESTING`/`REVIEWING`/`CREATING_PR`/`COMPLETED` restent réservés M4.

## 6. Concurrence et transactions

- Chaque mutation s'exécute dans une transaction PostgreSQL : verrou de ligne `WorkflowRun` (ou `UPDATE ... WHERE revision = expected`), mutation agrégat, étape/lease, inbox (`PROCESSED`), outbox, audit.
- Un événement et une commande concurrents sur le même workflow sont sérialisés ; le second observe le nouvel état.
- Contraintes uniques et index partiels empêchent les doubles étapes actives, doubles transitions et doubles workflows actifs.
- **Ordre de verrouillage uniforme** : toute transaction qui mute un workflow acquiert d'abord la ligne `WorkflowRun` (`SELECT ... FOR UPDATE`), puis la ligne `WorkflowStep` (`lock_step`, `FOR UPDATE SKIP LOCKED` pour les revendications/récupérations). Les requêtes de sélection de candidats (`find_claimable_step`, `find_expired_step`) ne verrouillent plus l'étape avant le run ; la récupération des leases expirés verrouille le run puis l'étape, ce qui élimine le cycle d'interblocage avec la finalisation d'un résultat (`_record_result`) et les workers concurrents.
- Rollback complet en cas d'échec d'écriture : aucun événement, aucune étape, aucun état partiel.

## 7. Événements et outbox

Événements versionnés `schema_version="1"` écrits dans `workflow.outbox_events` dans la transaction de transition. Émis en M3.1 : `WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowFailed`, `WorkflowCancelled`. `WorkflowCompleted` reste dans le contrat pour M4 (le chemin `CREATING_PR → COMPLETED` n'est pas implémenté en M3.1). Payload : `workflow_run_id`, `scope_id`, `state`, `previous_state?`, `step_name?`, `attempt?`, `reason_code?`, `correlation_id`, `causation_id?`.

**Livraison des événements workflow (E10)** : aucune source `OutboxSourcePort` workflow n'est branchée dans le relais M3.1 car aucun consommateur aval n'existe dans ce périmètre. Les événements sont persistés transactionnellement dans l'outbox et leur livraison via Event Delivery est reportée au jalon qui introduira un consommateur (M3.2/M4).

## 8. Persistance logique (`workflow`)

Tables du schéma `workflow` (noms exacts de la migration `0003_m3_1_eventing_workflow`) :

| Table | Rôle | Sémantique |
|---|---|---|
| `workflow_runs` | agrégat racine + index unique partiel actif par Issue | état courant, révision, limites, cycle, scope |
| `workflow_steps` | étapes et état courant d’étape | une étape active max par workflow (index partiel), lease courant |
| `step_attempts` | historique des tentatives d’étape | une ligne par `(step_id, attempt_number)`, jamais supprimée ; statut mis à jour jusqu’à terminal |
| `workflow_transitions` | historique/audit des transitions d’état | append-only (insert uniquement), avec acteur, cause, corrélation |
| `workflow_commands` | idempotence des commandes | clé unique, type, acteur, hash de payload, résultat, date |
| `outbox_events` | outbox événementielle workflow | événements versionnés écrits dans la transaction de transition |
| `artifact_scope_index` | cache immuable de corrélation M2 | `artifact_id → scope_id`, `artifact_type` |

Il n’y a pas de table d’audit workflow distincte en M3.1 : l’audit des transitions est porté par `workflow_transitions`, l’idempotence/audit des commandes par `workflow_commands`, et l’audit du rejeu DLQ par `eventing.audit_log`. Aucune table des autres modules n’est possédée.

## 9. Découpage M3.1 / M3.2 et testabilité

- **M3.1** = Event Delivery + Workflow Orchestrator. Entièrement testable **sans Human Approval réel** : moteur M2 réel (commandes/requêtes existantes, `InMemoryApprovalGateway` de test), `StepExecutor` stub déterministe (ou absent : l'étape reste `PENDING`), événements `Approval*` synthétiques injectés dans l'inbox de test, aucun code `human_approval`. Les scénarios d'expiration/révocation sont simulés par ces événements/stubs ; le pont M2 réel est couvert en M3.2. **Implémenté** dans `src/specflow/workflow/` avec la migration `0003_m3_1_eventing_workflow` (schéma `workflow`), audit via `workflow_transitions` append-only, logs/métriques corrélés et spans OpenTelemetry techniques (`workflow.transition`, `workflow.step.execute`).
- **M3.2** = Human Approval + adaptateurs/ponts. N'altère pas les responsabilités : M2 reste propriétaire des artefacts/liaisons (seule extension additive `ExpireApprovalBinding`, ADR-0024 acceptée comme exception autorisée), Human Approval des demandes/décisions, Workflow de l'état. **M3.1 ne dépend ni n'importe le module `human_approval`** ; **M3.2 dépend explicitement de la livraison d'ADR-0024** (commande + tests de non-régression) et des ports OQ-04/OQ-05.

## 10. Observabilité et tests attendus

Logs structurés (`workflow.transition`, `workflow_step_claimed`, `workflow_step_succeeded`, `workflow_step_retry_scheduled`, `workflow_escalation`, `workflow_blocked_detected`, etc.) avec `workflow_run_id`, `step_name`, `attempt`, `correlation_id`, états source/cible, cause ; métriques d'états actifs, durée (`workflows_duration_exceeded_total`), escalades, retries, workflows bloqués, cycles de maintenance ; alertes sur workflows actifs sans progression > seuil. **Traces OpenTelemetry techniques** : spans `workflow.transition` (workflow_run_id, correlation_id, from_state, to_state, trigger, step_name/attempt) et `workflow.step.execute` (workflow_run_id, step_id, step_name, attempt, lease_epoch, correlation_id, outcome), via `opentelemetry-api` et séparés de l'observabilité IA/Langfuse (aucune dépendance Langfuse en M3.1). Historique/audit via `workflow_transitions` append-only, `workflow_commands` idempotentes et `eventing.audit_log` pour les rejeux DLQ. Tests : domaine/transitions/refus, idempotence intake/événements, concurrence/optimistic locking, unicité active, étapes/leases/timeouts, scénarios de panne 1–10, relance, outbox, architecture, spans OTel et maintenance runner.

## 11. Maintenance runner et ordonnancement

`MaintenanceRunner` (`src/specflow/workflow/bootstrap/maintenance.py`) est construit et démarré par le runtime (`build_workflow_runtime(..., auto_start_maintenance=True)` / `WorkflowRuntime.start_maintenance()`), avec arrêt propre (`stop_maintenance()`, événement d'arrêt + join). Il exécute un cycle au démarrage puis périodiquement ; chaque cycle est sérialisé par un verrou non bloquant (un chevauchement est ignoré et compté `maintenance_cycle_skipped_locked_total`). Un cycle déclenche le relais outbox, la consommation inbox (bornée), la récupération des leases inbox/étapes expirés et des durées, l'exécution d'étapes (bornée), puis la réconciliation (eventing + workflows bloqués) selon les intervalles configurés (`MaintenanceConfig`, `WorkflowSettings` / variables d'environnement `MAINTENANCE_*`). Les erreurs par opération sont journalisées et métriquées sans arrêter la boucle. Aucune purge automatique n'est déclenchée.

## 12. Extension MVP-1 — orchestration avec agents simulés

- **Acteurs et propriété d'état** : `workflow` reste le seul propriétaire des états et transitions. `agent_execution` ne dépend jamais de `workflow` ; seul l'adaptateur `SimulatedAgentStepExecutor` implémente `StepExecutorPort` et reçoit un `AgentRuntime`. Aucun orchestrateur ni framework agentique additionnel.
- **Contrat d'étape étendu** : `StepExecutionResult` porte les statuts normalisés `SUCCEEDED`, `NEEDS_CORRECTION`, `NEEDS_CLARIFICATION`, `REFUSED`, `TRANSIENT_ERROR`, `PERMANENT_ERROR`, `CANCELLED`, avec `error_code`, `feedback`, artefacts produits (`ProducedArtifactRef`) et références externes (`ProducedExternalReference`). `StepExecutionRequest` complète le contexte borné (workflow, étape, tentative, scope, repository/issue, état, feedback, compteurs d'itérations).
- **Transitions aval déterministes** (dans la transaction de fencing de l'étape, `_confirm_fence` avant commit) :
  - `IMPLEMENTING → TESTING` (`CodeChangeProduced`) sur `SUCCEEDED` du Coding avec référence `CODE_CHANGE` obligatoire ;
  - `TESTING → REVIEWING` (`TestsExecuted`) sur `SUCCEEDED` du Testing ;
  - `REVIEWING → AWAITING_PR_APPROVAL` (`ReviewCompleted`) si `pr_gate_enabled=true` (défaut) ou `REVIEWING → CREATING_PR` si désactivée, après vérification de la chaîne MVP complète (PRD validé, spécification fonctionnelle et plan approuvés, architecture/spécification technique/tâches validés et frais) ;
  - `CREATING_PR → COMPLETED` (`PullRequestCreated`) avec émission transactionnelle `WorkflowCompleted`.
  - Les étapes artefacts (`analyze`/`specify`/`architect`/`plan`) restent pilotées par les événements M2 ; la garde `ARCHITECTING → PLANNING` exige `ARCHITECTURE_DOCUMENT` + `TECHNICAL_SPECIFICATION` pour le profil `mvp` (comportement M3.1 conservé pour les autres profils).
- **Corrections bornées** : sur `NEEDS_CORRECTION` (`TESTS_FAILED`, `CHANGES_REQUESTED`, `ARTIFACT_VALIDATION_FAILED`), le compteur persistant `iteration_counts["correction"]` est incrémenté et le feedback structuré est stocké dans `workflow_runs.feedback` (migration réversible `0004_mvp_1_workflow_feedback`) puis transmis à l'étape suivante. `TESTING`/`REVIEWING` reviennent à `IMPLEMENTING` ; une étape artefact est replanifiée dans le même état avec tentative incrémentée ; à défaut de budget (défaut 3, configurable via `WorkflowConfig.max_correction_iterations`), le workflow passe `ESCALATED` avec `ITERATIONS_EXHAUSTED`. `NEEDS_CLARIFICATION` et `REFUSED` escaladent immédiatement sans décision d'agent. Le feedback est effacé après succès/grant.
- **Portes humaines simulées** : `SimulatedApprovalProcessor` (bootstrap workflow, explicitement non-production) traite les états `AWAITING_SPEC_APPROVAL`/`AWAITING_PLAN_APPROVAL` via le flux d'approbation M2 existant (`request_artifact_approval` par un mainteneur simulé, décision dans `InMemoryApprovalGateway`, application par le chemin `SYSTEM` existant) et `AWAITING_PR_APPROVAL` par événements synthétiques `human_approval` `WORKFLOW_GATE`. Les rejets émettent `ApprovalRejected` vers l'état de révision (`SPECIFYING`, `PLANNING`, `IMPLEMENTING`) avec motif et compteur ; l'épuisement escalade. Aucun module `human_approval`, aucune API/UI, aucune décision réelle persistée. Les commandes humaines restent refusées aux acteurs `AGENT`/`SYSTEM` ; seuls les humains `maintainer`/`operator` peuvent annuler/relancer/reprendre.
- **Idempotence et reprise** : clés d'idempotence M2 déterministes `(workflow_run_id, step_name, attempt)` ; un rejeu de la même exécution réutilise les versions existantes et ne crée aucun doublon ; leases/fencing/retries/outbox/inbox/DLQ/recovery M3.1 inchangés. Un lease expiré est récupéré par le mécanisme M3.1 puis l'étape est retentée avec une nouvelle tentative ; une étape interrompue avant enregistrement ne produit ni transition ni `WorkflowCompleted`.
- **Bootstrap** : `src/specflow/bootstrap/mvp.py` compose M1 (seed `WorkflowRequested` déterministe), M2 (`mvp` v1 + `InMemoryApprovalGateway`), Event Delivery et Workflow (`MvpScenarioConfig`, `build_mvp_runtime`, `run_mvp_scenario`). Aucun appel réseau externe, aucun secret, aucune API/UI publique.
- **Limites MVP-1 assumées** : approbations simulées en mémoire uniquement (persistance/identité réelle en MVP-2), agents déterministes sans LLM (MVP-3), code/tests simulés sans workspace ni sandbox (MVP-4), revue/PR simulées sans GitHub App ni création réelle (MVP-5), pas de budgets tokens/coût (questions ouvertes), aucune purge automatique (OQ-06).

## 13. Extension MVP-2 — portes humaines persistées

- **Port `ApprovalPort`** (`ApprovalGateRequest` → `ApprovalGateHandle`) : l'orchestrateur et le service d'étapes demandent la création idempotente d'une demande `human_approval` à l'entrée de `AWAITING_SPEC_APPROVAL` (artefact `FUNCTIONAL_SPECIFICATION`, étape `specify`), `AWAITING_PLAN_APPROVAL` (artefact `IMPLEMENTATION_PLAN`, étape `plan`) et `AWAITING_PR_APPROVAL` (porte `PR` sans artefact, étape `review`). Clés idempotentes : `approval-gate:<run>:<gate>:<artifact_id>:v<version>:<hash>` ou `approval-gate:<run>:PR:review:<step_id>`. En l'absence de port (M3.1/tests simulés), aucun appel n'est fait ; en mode MVP-2 persisté par défaut, le port est always câblé par le bootstrap.
- **Aucune dépendance directe** : `workflow` n'importe pas `human_approval` ; l'adaptateur est construit dans `src/specflow/bootstrap/`. En cas d'échec du port, l'événement M2 est retenté (transaction workflow annulée) ou l'échec d'étape est récupéré par leases ; la création idempotente empêche les doublons.
- **Reprise** : `ApprovalGranted` interface artefact est ignoré par le workflow (le pont SDD applique M2 puis `ArtifactApproved` reprend le workflow) ; `ApprovalRejected` sur artefact ou `WORKFLOW_GATE` applique le retour `SPECIFYING`/`PLANNING`/`IMPLEMENTING` (ou `PLANNING` pour `SCOPE`) avec feedback `reason` = commentaire humain, compteur de correction et escalade à l'épuisement ; `ApprovalGranted` sur `WORKFLOW_GATE` PR passe `AWAITING_PR_APPROVAL → CREATING_PR`.
- **Pont SDD et ordre de maintenance** : le consumer `specification.approval_bridge` (seconde `InboxWorker` dans le runtime) consomme `ApprovalGranted`/`ApprovalRejected` ; pour une cible `ARTIFACT`, il appelle `ApplyApprovalDecision` M2 avec une clé `approval-bridge:<event_id>` (idempotent) puis marque l'inbox traitée ; il ignore les cibles `WORKFLOW_GATE`. Le cycle de maintenance exécute le relais, l'inbox workflow, l'inbox du pont, l'exécution des étapes, puis la réconciliation, ce qui garantit que la décision M2 est appliquée avant une éventuelle correction.
- **Mode simulé MVP-1** : conservé uniquement via `MvpScenarioConfig(simulated_approvals_enabled=True)` pour les tests historiques ; le mode par défaut de `MvpScenarioConfig` est persisté (`simulated_approvals_enabled=False`). `SimulatedApprovalProcessor` n'est jamais câblé par défaut et l'identité `simulated-approver` est interdite dans `human_approval`.

## 14. Extension MVP-3 — contexte d'issue et agents cognitifs

- L'intake `WorkflowRequested` persiste un instantané borné de l'issue GitHub sur `workflow_runs.issue_context` (titre ≤512, corps ≤16000, labels ≤50, URL, état, dépôt, `untrusted: true`) via la migration réversible `0006_mvp_3_issue_context` ; les données sont transmises au runtime d'étape dans `StepExecutionRequest.issue_context` puis encapsulées par les agents comme données non fiables.
- Le `StepExecutorPort` MVP (`SimulatedAgentStepExecutor`) reste l'adaptateur unique vers `AgentRuntime` : en mode `MvpScenarioConfig.agent_mode="cognitive"`, le roster est hybride (Product/Specification/Architecture/Planning cognitifs via `LlmGateway`, Coding/Testing/Review/PR simulés), toujours strictement séquentiel. Les contenus d'artefacts nécessaires sont chargés via `SddPort.get_artifact_content` ; la provenance M2 reçoit `agent_version`, `prompt_version` et `model` réels, et les détails d'étape contiennent `AgentInvocationMetadata`.
- Les erreurs LLM normalisées sont propagées par `AgentRuntime` : les erreurs transitoires (timeout/network/rate limit/provider/invalid response après retries bornés) deviennent `TRANSIENT_ERROR` pour les retries/leases M3.1 ; les erreurs permanentes (authentification, contexte trop volumineux, sortie structurée non conforme, budget) deviennent `PERMANENT_ERROR`/échec normalisé. `NEEDS_CLARIFICATION` et `REFUSED` restent des statuts métier escaladés, jamais des erreurs techniques. Les portes SPEC/PLAN/PR persistées MVP-2 et l'escalade après épuisement restent inchangées.

## 15. Extension MVP-4 — workspace et exécution réelle

- Le port `WorkspaceStepPort` (adapté au bootstrap par `WorkspaceStepAdapter`) est injecté dans le `StepExecutorPort` ; aucun import direct `workflow→code_repository`.
- Sur l'étape `implement`, l'adaptateur crée/active le workspace (`ensure_workspace` + `activate_workspace`) et transmet `AgentWorkspaceContext`. Les étapes `test`/`review`/`create_pr` exigent un workspace avec `head_commit_sha` ; sinon erreur normalisée `WORKSPACE_NOT_READY`. Après succès `create_pr`, le workspace passe `COMPLETED`.
- Les transitions M3.1/MVP-1/MVP-2 sont inchangées : `IMPLEMENTING→TESTING` sur `CODE_CHANGE`, `TESTING→REVIEWING` si `PASS`, `TESTING→IMPLEMENTING` (feedback, correction count) si `FAIL`, `NEEDS_CLARIFICATION` (`TESTS_BLOCKED`) si `BLOCKED`, `TRANSIENT_ERROR` (`TESTS_ERROR`) si `ERROR`; l'épuisement passe `ESCALATED` avec `ITERATIONS_EXHAUSTED`. Les preuves/références M2 `TEST`/`EVIDENCE` sont enregistrées via `SddPort` avant la transition et reprises dans les détails d'étape. Aucun nouvel état.
- Le workspace n'est jamais supprimé automatiquement (OQ-06) ; `cleanup_workspace` est une opération explicite idempotente.

## 15. Implémentation MVP-5 — Review, approbation liée et création de PR

- Les états M3.1 existants restent inchangés : `REVIEWING → AWAITING_PR_APPROVAL` (porte PR activée) ou `CREATING_PR` (porte désactivée), `AWAITING_PR_APPROVAL → CREATING_PR` sur `ApprovalGranted`, `CREATING_PR → COMPLETED` sur `PullRequestCreated`. La transition `CREATING_PR → IMPLEMENTING` (`PRApprovalInvalidated`) est ajoutée pour invalider une approbation devenue obsolète ; aucun nouvel état, aucun orchestrateur parallèle.
- Étape `review` : l'exécuteur MVP-5 invoque séquentiellement l'agent Review réel, persiste le rapport dans `quality_review.review_reports`, puis, si `APPROVED`, invoque l'agent PR réel pour préparer la proposition (lecture seule) ; `CHANGES_REQUESTED` renvoie `IMPLEMENTING` via la boucle existante. Les détails de résultat contiennent la proposition et son hash ; `_request_pr_gate_approval` crée une demande PR liée à cette proposition avec une clé d'idempotence incluant le hash.
- Étape `create_pr` : vérifie le dernier rapport de revue `APPROVED` lié au SHA courant, le hash de proposition, la correspondance dépôt/installation/branches, la propreté du workspace et, si la porte PR est active, une décision humaine `APPROVED` liée exactement au hash courant (refus des auto-approbations). En cas de divergence (proposition ou workspace modifié après approbation) : `NEEDS_CORRECTION` `PR_APPROVAL_STALE`/`PR_APPROVAL_REQUIRED` → `IMPLEMENTING` avec feedback, sans push ni création de PR. Sinon appelle le port GitHub contrôlé (push sans force puis PR idempotente/réconciliation), complète le workspace et ne retourne `SUCCEEDED` qu'après persistance de la PR réelle ; `WorkflowCompleted` n'est émis qu'ensuite.
- Reprise : un échec transitoire GitHub (`GITHUB_TIMEOUT`, `GITHUB_NETWORK`, `429`, `5xx`) laisse l'étape en retry M3.1 ; la tentative suivante réconcilie la branche/PR distante via les clés persistées. Aucune fusion automatique.
