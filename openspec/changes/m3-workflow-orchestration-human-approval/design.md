# Design — M3 : Workflow Orchestration & Human Approval

## Context

Voir `proposal.md` et les deltas `specs/`. État réel issu de M1/M2 (à ne pas supposer identique) :

- **M1 (`github_integration`)** : table `github_integration.outbox_events` (`id`, `aggregate_type`, `aggregate_id`, `event_type`, `schema_version`, `payload`, `occurred_at`, `published_at`, `attempts`, contrainte unique `(aggregate_type, aggregate_id, event_type)`), **sans** table d'événements séparée et **sans dispatcheur**. Un seul type d'événement : `WorkflowRequested.v1` (payload camelCase incluant `idempotencyKey`, `correlationId`, `intakeId`, `deliveryId`, `repository`, `issue`, `activation`).
- **M2 (`specification`)** : `specification.outbox_events` (mêmes colonnes) **plus** `specification.sdd_events` append-only, écrits ensemble dans la transaction de la commande. Huit événements `schema_version="1"` : `ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked` (payload snake_case, `artifact_ref` imbriqué, pas de `correlation_id` ni `scope_id` dans plusieurs payloads). Aucun dispatcheur. `ApprovalGateway` est un port M2 avec adaptateur en mémoire pour tests ; deux commandes existent pour consommer les décisions : `ApplyApprovalDecision` (acteur `SYSTEM`) et `RevokeApproval` ; `ApplyApprovalDecision` attend `artifact_version_id` UUID, alors qu'une `ArtifactRef` ne porte que le numéro de version.
- **Human Approval** n'existe pas encore comme module ; **Workflow** n'existe pas encore comme module ; aucun worker d'outbox n'est déployé.

Documents détaillés : `docs/architecture/event-delivery.md`, `docs/architecture/workflow-orchestrator.md`, `docs/architecture/human-approval.md`, ADR-0020 à ADR-0024 (ADR-0024 accepté).

## Goals / Non-Goals

**Goals:**
- Stratégie commune, PostgreSQL-only, at-least-once avec effets idempotents, pour consommer les outbox M1/M2/M3 (relais, inbox, leases/fencing, retry/backoff/jitter, DLQ, recovery, reconciliation).
- Orchestrateur déterministe durable : intake `WorkflowRequested.v1`, unicité active par Issue, machine à états M0 avec gardes, étapes/leases/timeouts, reprise/reprise après crash, relance contrôlée, outbox et audit.
- Human Approval autonome : demandes typées, décisions humaines authentifiées/autorisées, expiration/révocation, politiques versionnées par port, historique/audit, événements et intégration SDD par adaptateurs.
- Contrats d'intégration explicites et compatibles ; aucun changement fonctionnel M1/M2.
- Scénarios de panne couverts, observabilité (traces/logs/métriques/alertes) et critères de test.

**Non-Goals:**
- Agents IA, LLM, exécution de code/tests, génération de code, Pull Requests, sandbox (M4+).
- API HTTP publique/UI d'approbation, notifications e-mail/Slack (contrats applicatifs et workers uniquement en M3).
- Framework agentique, broker externe, exactly-once.
- Modification fonctionnelle ou de contrat de M1/M2 ; réécriture de `sdd_events`.

## Decisions

### D1 — Module support `Event Delivery` et schéma `eventing`
Nouveau module hexagonal de support `event_delivery` (code cible `src/specflow/event_delivery/`, schéma PostgreSQL `eventing`), sans logique métier de workflow/approbation :

- **Relais d'outbox** générique utilisant un port `OutboxSourcePort` implémenté par chaque module producteur (M1, M2, futurs M3) : l'adaptateur producteur est le seul à lire/écrire sa table `outbox_events` ; il expose `claim_pending`, `mark_published`, `record_attempt`.
- **Inbox centralisée** (`eventing.inbox_messages`) avec enveloppe normalisée, clé unique `(consumer_name, source_module, source_event_id)`, payload JSONB copié, statut, attempts, échéances et lease.
- **Souscriptions** déclaratives par consommateur (configuration versionnée dans le code/bootstrap ou table `eventing.subscriptions` versionnée) : `(consumer_name, event_type, schema_version)` ; un événement sans abonné est marqué publié.
- **Port `InboxPort`** utilisé par les consommateurs (workflow, pont SDD) : `insert_handoff`, `claim_due`, `extend_lease`, `mark_processed`, `reschedule`, `dead_letter`, `replay`. L'inbox et les agrégats consommateur sont validés dans **la même transaction PostgreSQL** (transaction coordonnée par le composition root ; chaque adaptateur n'écrit que son schéma, aucun accès SQL direct croisé).
- **Dead Letter Queue** : `eventing.dead_letters` (enveloppe, consommateur, motif normalisé, tentatives, dates, statut de rejeu) ; isolation par consommateur/événement sans bloquer le flux.

### D2 — Enveloppe normalisée et hétérogénéité M1/M2
Enveloppe interne `EventEnvelope.v1` : `envelopeVersion="1"`, `sourceModule`, `eventId` (id de la ligne d'outbox source), `eventType`, `schemaVersion`, `occurredAt`, `aggregateType`, `aggregateId`, `idempotencyKey`, `correlationId`, `causationId?`, `payload` **inchangé**.

Adaptateurs par producteur (sans modifier les payloads M1/M2) :

| Producteur | Source lue | Clé d'idempotence | Corrélation | Spécificités |
|---|---|---|---|---|
| M1 `github_integration` | `github_integration.outbox_events` | `payload.idempotencyKey` (`github:issue:{repo_id}:{issue_number}`) | `payload.correlationId` | Une seule table d'événements ; `published_at`/`attempts` existants utilisés par le relais |
| M2 `specification` | `specification.outbox_events` uniquement | `f"{sourceModule}:{eventId}"` (absence de clé dans le payload) | `scope_id` direct si présent (`ArtifactVersionCreated`, `ExternalReferenceLinked`) ; sinon `artifact_id → scope_id` via `GetArtifact` puis cache local immuable | `sdd_events` reste un journal append-only d'audit, **jamais** une source de remise ; payloads snake_case ; M1 n'a pas d'index sur `published_at` (scan borné par lots, index additif optionnel hors M3) |

- La corrélation d'un événement M2 vers un workflow est résolue par le consommateur workflow : si le payload contient `scope_id`, il est utilisé directement ; sinon `artifact_id → scope_id` est résolu via le port de lecture publié du SDD Engine (`GetArtifact`) puis mis en cache dans `workflow.artifact_scope_index` (mapping immuable). Une seule requête par `artifact_id` est ainsi nécessaire ; le lookup `scope_id → WorkflowRun` est local à `workflow`. En cas d'échec transitoire du SDD, l'événement est retenté ; un artefact introuvable est permanent (DLQ/alerte). Aucun accès direct au schéma `specification`.
- Les événements émis par M3 (`workflow`, `human_approval`) incluent `correlation_id` et `causation_id` dans leur payload/enveloppe source.
- Les versions de schéma supportées sont déclarées côté consommateur ; une version inconnue ou un payload invalide est classé permanent → DLQ, sans effet métier.

### D3 — Garantie de livraison et frontières transactionnelles
- **Garantie : at-least-once**, jamais exactly-once. Les effets métier sont rendus idempotents par : unicité d'inbox, clés métier (event id, idempotence de commande, unicité workflow/scope/approval), transitions conditionnelles par état/version, contraintes uniques PostgreSQL.
- **Transaction de remise (relais)** : lecture d'un lot d'outbox via l'adaptateur producteur (`SELECT ... FOR UPDATE SKIP LOCKED`), insertion idempotente (`ON CONFLICT DO NOTHING`) des lignes `inbox_messages` pour chaque consommateur abonné, puis `mark_published` dans **une seule transaction PostgreSQL** (adaptateurs producteur + eventing partageant la même connexion via le coordinateur ; aucun agrégat métier touché ; aucun commit autonome du producteur). Preuve de garantie : crash avant commit → rollback de tout (aucune entrée d'inbox, `published_at` inchangé) et remise rejouée ; crash après commit → inbox et `published_at` visibles ensemble ; rejeu après réponse incertaine → conflits uniques ignorés et `mark_published` idempotent. Les lignes M1/M2 déjà présentes avec `published_at IS NULL` sont reprises par le relais (backlog de démarrage).
- **Transaction de traitement (consommateur)** : verrou/lock de l'agrégat `WorkflowRun` ou `ApprovalRequest`, application de la transition/commande, écriture des événements de sortie dans l'outbox du consommateur, mise à jour `inbox_messages.status='PROCESSED'` conditionnée au lease détenu, audit, puis commit unique. Crash avant commit → rollback de tout, retraitement après reprise.
- **Aucun appel externe non idempotent** dans M3 ; les futurs appels agents (M4) devront porter une clé d'idempotence et être suivis d'une confirmation durable.

### D4 — Cycle de consommation : claim, lease, fencing, retry, DLQ, recovery, reconciliation
- **Claim** : `UPDATE/SELECT ... FOR UPDATE SKIP LOCKED` sur les messages `PENDING` échus ou `PROCESSING` avec lease expiré ; génération d'un `lease_owner` (UUID) et `lease_expires_at` ; passage `PROCESSING`. `lease_owner` et `attempts` sont persistés avant traitement.
- **Fencing** : chaque lease porte un jeton monotone `lease_epoch` incrémenté à chaque claim (et, pour les étapes, à chaque tentative de lease). Le worker exécute ses effets métier, puis la **dernière instruction SQL avant commit** est une mise à jour conditionnelle `UPDATE eventing.inbox_messages SET status='PROCESSED', processed_at=... WHERE id=:id AND status='PROCESSING' AND lease_owner=:owner AND lease_epoch=:epoch RETURNING id` (même transaction que les agrégats et l'outbox du consommateur). Si aucune ligne n'est retournée, le worker lève `LeaseLostError` : la transaction entière — effets métier, outbox et inbox — est rollbackée. Si le worker A détient encore le verrou de ligne inbox, le claim de B attend ; si A commit avant, le message est `PROCESSED` et B ne le réclame pas ; si A a perdu le lease, le claim de B a déjà incrémenté `lease_epoch` et la mise à jour de A n'affecte aucune ligne. Aucun effet métier n'est donc validé par un worker expiré.
- **Heartbeat** : renouvellement périodique du lease pendant un traitement long (allonge `lease_expires_at`, ne modifie jamais `lease_epoch`).
- **Retry** : classifications `TRANSIENT` (timeout DB, concurrence/lock, indisponibilité temporaire d'un port) vs `PERMANENT` (payload/schéma invalide, transition interdite non récupérable, absence de cible, refus d'autorisation). Backoff exponentiel `min(cap, base × 2^(attempt-1))` avec jitter aléatoire ; `next_attempt_at` persisté ; nombre maximal configuré par consommateur. Erreur permanente → DLQ immédiate ; tentatives épuisées → DLQ.
- **Recovery** : aucun état en mémoire obligatoire ; au démarrage et périodiquement, un sweeper reprend : relais des outbox non publiées, `PENDING` échus, `PROCESSING` dont le lease est expiré (retry/requeue), DLQ en attente de revue. Le crash est toujours récupéré par la combinaison outbox + inbox + lease.
- **Reconciliation** : requêtes/worker de diagnostic détectant : outbox non publiée > seuil, inbox `PENDING` échue > seuil, `PROCESSING` avec lease expiré non repris, DLQ non acquittée, workflows actifs sans étape actionnable, approbations en attente échues non expirées, incohérences d'état. Les réparations automatiques sont limitées à des opérations idempotentes (relance de remise/traitement) ; le reste produit alertes/rapports pour l'exploitation.
- **Rejeu DLQ** : commande opérateur autorisée, idempotente et auditée, qui remet le message en file avec compteur adapté (ou nouvelle tentative) sans contourner validation/politique.

### D5 — Workflow Orchestrator : module, agrégats et état
Module `workflow` (code cible `src/specflow/workflow/`, schéma PostgreSQL `workflow`), hexadécimal, domaine pur.

- **Agrégat `WorkflowRun`** : `id`, `repositoryId`, `issueNumber`, `sourceIntakeId`, `sourceDeliveryId`, `requestEventId`, `requestIdempotencyKey`, `scopeId`, `state` (les 17 états M0), `cycle`, `previousWorkflowRunId?`, `revision` (verrou optimiste), `correlationId`, `policyVersion`, `riskLevel?`, compteurs d'itérations, limites/budget, `terminalReason?`, horodatages. Invariants : transitions autorisées uniquement, états terminaux immuables, un seul actif par Issue (contrainte partielle), cycle strictement croissant, `scopeId` immuable après création.
- **Entités internes** : `WorkflowStep` (`id`, `stepName`, `state` `PENDING|LEASED|SUCCEEDED|FAILED|CANCELLED`, `attempt`, `idempotencyKey=(runId, stepName, attempt)`, `maxAttempts`, `leaseOwner?`, `leaseExpiresAt?`, `nextAttemptAt?`, `lastErrorCode?`, horodatages) ; `StepAttempt` (historique immuable des tentatives).
- **États de workflow** : les 17 états M0 conservés (`RECEIVED`, `ANALYZING`, `AWAITING_CLARIFICATION`, `SPECIFYING`, `AWAITING_SPEC_APPROVAL`, `ARCHITECTING`, `PLANNING`, `AWAITING_PLAN_APPROVAL`, `IMPLEMENTING`, `TESTING`, `REVIEWING`, `AWAITING_PR_APPROVAL`, `CREATING_PR`, `ESCALATED`, `COMPLETED`, `FAILED`, `CANCELLED`). Les transitions et préconditions restent celles de `docs/workflows/state-machine.md`, précisées par la table de déclenchement ci-dessous.
- **Déclencheurs événementiels** (consommés via inbox, idempotents) :

| Événement | Effet orchestration |
|---|---|
| `WorkflowRequested.v1` (M1) | création `WorkflowRun` `RECEIVED` + scope SDD ; `WorkflowStarted` → `ANALYZING` (étape `analyze` planifiée) selon contrat M0 |
| `ArtifactValidated` / `ArtifactApproved` (M2) | progression depuis `AWAITING_*` vers l'état suivant prévu par la machine M0 si l'artefact correspond au scope et que les gardes sont satisfaites |
| `ArtifactSuperseded` / `ArtifactBecameStale` / `ApprovalBindingInvalidated` (M2) | si un artefact requis par le workflow actif est touché : `ESCALATED` avec motif normalisé (pas de poursuite silencieuse) |
| `ApprovalGranted` (Human Approval, cible `WORKFLOW_GATE`) | reprise de la gate de workflow correspondante selon contrat |
| `ApprovalRejected` / `ApprovalExpired` / `ApprovalRevoked` (Human Approval, cibles `WORKFLOW_GATE` ou `ARTIFACT`) | transition de rejet/escalade correspondante ; pour `ARTIFACT`, résolution `scope_id → WorkflowRun` et vérification que l'artefact est requis par le workflow ; la progression positive d'un artefact reste pilotée par `ArtifactApproved` (M2) |
| `ApprovalBindingInvalidated` (M2, `EXPIRED` ou `REVOKED`) | escalade si l'artefact concerné est requis par le workflow |
| `StepAttemptRecorded` / résultat de port `StepExecutor` | le port retourne un résultat normalisé ; l'orchestrateur seul décide de la transition |

- **`StepExecutorPort`** : interface pour les étapes cognitives (M4) ou les étapes déterministes futures. En M3, aucun adaptateur agent/LLM n'est implémenté : un exécuteur de test/stub déterministe permet de valider le cycle ; sans adaptateur, l'étape reste `PENDING` (non marquée à tort réussie/échouée).
- **Concurrence** : chaque mutation verrouille la ligne `WorkflowRun` (`SELECT FOR UPDATE` ou `UPDATE ... WHERE revision = :expected`) dans la transaction de traitement ; les événements et commandes concurrents sur un même workflow sont sérialisés. Contrainte unique partielle PostgreSQL `(repository_id, issue_number) WHERE state NOT IN ('COMPLETED','FAILED','CANCELLED')` pour un seul workflow actif par Issue. Un second événement concurrent aboutit en doublon idempotent, pas en erreur non maîtrisée.
- **Relance (OQ-15 partiel)** : commande `RerunWorkflow` réservée aux humains mainteneur/opérateur (jamais un agent), autorisée uniquement depuis un état terminal et sans workflow actif ; crée un nouveau `WorkflowRun` avec `cycle = previous.cycle + 1`, `previousWorkflowRunId`, nouvelle clé d'idempotence `manual-rerun:{previousId}:{cycle}` ; l'ancien cycle reste intact. La réactivation automatique depuis GitHub après terminaison reste hors M3 (OQ-15, nécessiterait une évolution M1).
- **Cache de corrélation** : `workflow.artifact_scope_index(artifact_id PK, scope_id, resolved_at)` stocke le mapping immuable `artifact_id → scope_id` ; toute résolution passe par le port de lecture SDD et est journalisée/métriquée (cache hit/miss).
- **Annulation** : `CancelWorkflow` accepte uniquement un point sûr ; si une étape est en cours, son résultat est ignoré ou interrompu, aucune nouvelle étape/PR n'est planifiée, `WorkflowCancelled` est émis ; aucun couplage avec Code Repository en M3.
- **Timeouts / blocages** : durée maximale par étape, par tentative et par workflow ; lease expiré → retry; workflow actif sans progression au-delà d'un seuil → alerte puis escalade selon politique ; pas de boucle infinie.
- **Erreurs et reprises** : échec transitoire d'étape → retry borné backoff+jitter ; permanent ou tentatives épuisées → `FAILED` ou `ESCALATED` ; reprise après redémarrage par leases/étapes persistées et inbox ; toute transition produit événement outbox + audit dans la même transaction.

### D6 — Human Approval : bounded context, agrégats et politiques
Module `human_approval` (code cible `src/specflow/human_approval/`, schéma PostgreSQL `approval`), domaine pur.

- **Agrégat `ApprovalRequest`** : `id`, `target` (union `ARTIFACT` {`ArtifactRef` complet, `schemaVersion`, `artifactId`, `version`, `contentHash`, `scopeId`} ou `WORKFLOW_GATE` {`workflowRunId`, `gateKey`, `contextHash`, `scopeId?`}), `status` (`PENDING`, `APPROVED`, `REJECTED`, `EXPIRED`, `REVOKED`), `requestedBy` (`Actor`), `policyKey`, `policyVersion`, `gate`/metadata, `createdAt`, `expiresAt`, `validUntil?` (pour approbations), `decision?`, `revision`, `idempotencyKey`, `correlationId`, `causationId?`.
- **Entité `ApprovalDecision`** : `approver` (identité vérifiée, rôle), `outcome` (`APPROVED`/`REJECTED`), `decidedAt`, `rationale?`, `targetHash` exact ; unique par demande. **Historique** append-only (`ApprovalHistoryEntry`) pour requested/decided/expired/revoked ; aucune suppression.
- **Transitions** : `PENDING → APPROVED | REJECTED | EXPIRED | REVOKED` ; `APPROVED → EXPIRED | REVOKED` (échéance de validité/révocation) ; `REJECTED`, `EXPIRED`, `REVOKED` terminaux pour décision. Toute décision sur un état non `PENDING` est rejetée (sauf idempotence exacte).
- **Identité / autorisation** : ports `IdentityProviderPort` (vérifie jeton/session externe, retourne `ApproverPrincipal` sujet + rôles + attributs minimaux) et `ApprovalPolicyEvaluator` (règles versionnées : rôles autorisés par cible/scope, `four-eyes`, échéance, seuils). Aucun secret/mot de passe stocké. OQ-04 (fournisseur) et OQ-05 (seuils) restent ouverts : M3 fournit les ports + adaptateurs de configuration/test ; aucune règle de seuil en dur.
- **Expiration** : traitement périodique idempotent `ExpireDueApprovals` (ou commande opérateur) passe `PENDING` échues en `EXPIRED` et `APPROVED` dont `validUntil` est dépassé en `EXPIRED` ; émission `ApprovalExpired` ; une décision tardive est refusée.
- **Révocation** : commande humaine autorisée (approbateur original, mainteneur/opérateur selon politique) avec motif ; `PENDING` ou `APPROVED` → `REVOKED` ; émission `ApprovalRevoked` ; idempotente par clé ; agents interdits.
- **Événements** (outbox `approval`, `schema_version="1"`) : `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked` ; payload inclut `request_id`, `target` (type + ref ou workflow/gate/hash), `status`, `approver_ref?`, `decided_at?`, `expires_at`, `policy_version`, `correlation_id`, `causation_id?` ; aucun secret.
- **Distinction des statuts** : la demande d'approbation (`approval`), le statut de l'artefact (`specification`) et l'état du workflow (`workflow`) sont trois états séparés ; Human Approval n'écrit jamais dans les schemas `specification` ou `workflow`.

### D7 — Intégration SDD Engine ↔ Human Approval (sans couplage de domaines)
- **Adaptateur `ApprovalGateway`** (côté infrastructure/composition root, implémente le port M2) :
  - `request_approval(ApprovalRequestData)` → commande `CreateApprovalRequest` avec cible `ARTIFACT` (`ArtifactRef` complet + `artifact_type` + `scope_id` + `policy_version` + `requested_by`) et clé d'idempotence déterministe `artifact-approval:{artifact_id}:{version}:{content_hash}:{policy_version}` ; retourne l'identifiant de demande comme `approval_ref`. La demande est créée/mise en correspondance avec le workflow via `scope_id` (workflow détient la correspondance `scope_id -> workflow_run_id`).
  - `get_decision(approval_ref)` → lecture de la demande ; retourne `ApprovalDecisionData` seulement si `APPROVED`/`REJECTED`/expirée avec les champs attendus par M2 (`content_hash`, `schema_version`, `approver_id`, `decided_at`, `expires_at`, `policy_version`). Aucun appel direct aux tables du SDD.
- **Pont événementiel (`specification` bridge consumer)** : consomme `ApprovalGranted`/`ApprovalRejected`/`ApprovalExpired`/`ApprovalRevoked` ciblant `ARTIFACT` (via inbox) ; résout `artifact_version_id` par la requête publiée `GetArtifact` (numéro de version) ; appelle les commandes M2 :
  - `ApprovalGranted` → `ApplyApprovalDecision` (décision `APPROVED`, acteur `SYSTEM`) → M2 crée `ApprovalBinding`, passe l'artefact `APPROVED` et émet `ArtifactApproved`.
  - `ApprovalRejected` → `ApplyApprovalDecision` (`REJECTED`) → M2 enregistre l'historique, l'artefact reste `VALIDATED` (aucun événement `Artifact*` ; le workflow traite le rejet via `ApprovalRejected` Human Approval).
  - `ApprovalRevoked` → `RevokeApproval` (acteur `SYSTEM`) → M2 émet `ApprovalBindingInvalidated` avec statut `REVOKED`.
  - `ApprovalExpired` : si aucune liaison n'existe (demande restée `PENDING` avant décision), aucun appel M2 ; le workflow traite `ApprovalExpired` Human Approval pour la porte/artefact concerné. Si une liaison `APPROVED` existe, le pont appelle l'**extension additive M2 `ExpireApprovalBinding`** (ADR-0024, **acceptée** comme exception autorisée à la non-modification fonctionnelle de M2) → M2 passe la liaison à `EXPIRED` et émet `ApprovalBindingInvalidated` avec statut `EXPIRED`, jamais `REVOKED`. **Ne pas appeler `RevokeApproval` pour une expiration.** Les commandes M2 existantes restent inchangées et les tests de non-régression M2 sont exigés.
  - Échecs : retry/DLQ via Event Delivery ; aucune boucle : les événements M2 ne sont pas reconsumés par le pont. Prérequis M3.2 : implémentation dans M2 de la commande additive `ExpireApprovalBinding` (ADR-0024 acceptée) et de ses tests de non-régression ; M3.2 en dépend explicitement.
- **Sens inverse** : M2 `ApprovalGateway` appelle les services applicatifs Human Approval via l'adaptateur ; M2 conserve la propriété de l'état de l'artefact et de `ApprovalBinding` ; Human Approval conserve la propriété des décisions. Aucun import de domaine entre `specification` et `human_approval`.

### D8 — Contrats d'événements M3
Tous les événements M3 sont écrits dans l'outbox du module producteur dans la transaction métier, avec `event_type`, `schema_version="1"`, payload JSON sans secret, corrélation et causation.

| Module | Événements | Champs clés du payload |
|---|---|---|
| `workflow` | `WorkflowStarted`, `StepScheduled`, `StepAttemptRecorded`, `WorkflowSuspended`, `WorkflowResumed`, `WorkflowEscalated`, `WorkflowCompleted`, `WorkflowFailed`, `WorkflowCancelled` | `workflow_run_id`, `scope_id`, `state`, `previous_state?`, `step_name?`, `attempt?`, `reason_code?`, `correlation_id`, `causation_id?` |
| `human_approval` | `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked` | `request_id`, `target`, `scope_id?`, `status`, `approver_ref?`, `policy_version`, `expires_at`, `correlation_id`, `causation_id?` |

Compatibilité : évolution additive dans la même version ; toute rupture crée `schema_version="2"` ; les consommateurs déclarent leurs versions supportées ; les contrats M1/M2 ne sont pas modifiés.

### D9 — Persistance logique
- **`eventing`** : `inbox_messages` (id, consumer_name, source_module, source_event_id, event_type, schema_version, payload, payload_hash, occurred_at, received_at, status `PENDING|PROCESSING|PROCESSED|DEAD_LETTERED`, attempts, max_attempts, next_attempt_at, lease_owner, lease_epoch, lease_expires_at, last_error_code, last_error_at, processed_at ; unique `(consumer_name, source_module, source_event_id)`), `dead_letters` (id, inbox_message_id, consumer_name, source_module, source_event_id, event_type, schema_version, payload, failure_code, failure_message, attempts, failed_at, replayed_at?, replay_count), `relay_attempts` (source_module, event_id, attempts, next_attempt_at, last_error_code, updated_at), `subscriptions`/configuration versionnée. Index sur `(consumer_name, status, next_attempt_at)` et `(status, lease_expires_at)`.
- **`workflow`** : `workflow_runs` (colonnes D5 ; unique `(request_event_id)`, unique `(request_idempotency_key)`, index/unique partiel actif par `(repository_id, issue_number)`, unique actif par `scope_id` optionnel), `workflow_steps` (dont `lease_epoch`), `step_attempts`, `artifact_scope_index` (cache de corrélation `artifact_id → scope_id`), `workflow_commands` (idempotence), `workflow_events`/`transitions` append-only, `outbox_events` (mêmes colonnes que M1/M2), `audit` via `AuditSink`/événements.
- **`approval`** : `approval_requests` (champs D6, uniquement `(idempotency_key)`, index `(status, expires_at)`), `approval_decisions` (unique par request), `approval_history` append-only, `outbox_events`, `sdd_commands`/idempotence.
- Transactions : toutes les mutations + inbox + outbox + audit dans une transaction PostgreSQL ; aucun verrou global ; concurrence via verrous de ligne/optimistes et contraintes uniques. Migrations Alembic dédiées (M3), sans toucher aux tables M1/M2.
- **Rétention (OQ-06, décision préalable à la production, aucune durée fixée en M3)** : informations nécessaires pour arbitrer les durées = volumes/taux de croissance par table, fenêtre maximale de rejeu/relais et dérive d'horloge, obligations d'audit/conformité et durées légales, classification/PII, coût de stockage, archivage/restauration (RPO/RTO), SLA DLQ, propriétaire/outil/périodicité. **Contraintes minimales** : ne jamais purger `published_at IS NULL`, `PENDING` ou `PROCESSING` ; la rétention de l'inbox `PROCESSED` devra couvrir la rétention des outbox publiées et les doublons tardifs ; les décisions et historiques d'approbation suivent l'obligation d'audit ; **toute purge automatique est interdite tant que la politique de rétention n'est pas validée**. Aucun job de purge n'est activé par défaut.

### D10 — Scénarios de panne (comportement attendu)
| # | Scénario | Comportement | Frontière / garantie |
|---|---|---|---|
| 1 | Crash avant prise en charge | Outbox non publiée ou inbox non réclamée ; reprise au redémarrage | Aucun effet ; livraison ultérieure |
| 2 | Crash après récupération avant traitement | Lease `PROCESSING` non renouvelé ; expiration puis reclaim | Aucun effet métier ; retry |
| 3 | Crash pendant traitement | Transaction métier + inbox non commit ; rollback PostgreSQL ; lease expiré → retry | Aucun effet partiel ; idempotence |
| 4 | Crash après validation métier avant confirmation | Effets métier, outbox et `PROCESSED` sont dans la même transaction : soit tous visibles, soit aucun | Pas de double effet ; si commit, pas de retraitement |
| 5 | Expiration de lease pendant traitement | Un autre worker reprend ; le premier échoue au fencing de confirmation | Un seul traitement confirme ; sinon retry idempotent |
| 6 | Livraison simultanée par plusieurs workers | Inbox unique + claim `SKIP LOCKED` : un seul lease | Un seul handler actif à un instant ; doublons ignorés |
| 7 | Événement invalide / schéma incompatible | Classification permanente → DLQ sans effet métier, alerte, flux poursuivi | Isolation, pas de blocage |
| 8 | Défaillance temporaire PostgreSQL | Transactions échouées/annulées, retry backoff+jitter, aucun état partiel | Recovery après retour DB |
| 9 | Échec permanent d'un traitement | Erreur permanente ou tentatives épuisées → DLQ, alerte, rejeu opérateur possible | Pas de boucle infinie |
| 10 | Redémarrage avec traitements en cours | État uniquement en PostgreSQL ; sweep leases expirés/outbox non publiée à la reprise | Aucune dépendance mémoire ; reprise idempotente |

### D11 — Observabilité et exploitation
- Logs structurés : `event_id`, `source_module`, `event_type`, `schema_version`, `consumer`, `attempt`, `lease_owner`, `workflow_run_id`, `step_name`, `request_id`, `correlation_id`, `outcome`, `duration_ms` ; jamais de secrets ni payloads sensibles.
- Traces OpenTelemetry : spans `event.relay`, `event.inbox.claim`, `event.consume`, `workflow.transition`, `workflow.step.execute`, `approval.request`, `approval.decide`, avec liens de corrélation.
- Métriques : `outbox_unpublished_count`/`oldest_unpublished_age_seconds`, `inbox_pending_count`, `inbox_processing_oldest_age`, `inbox_retries_total`, `inbox_dead_letters_total`, `inbox_processing_duration_seconds`, `lease_expired_total`, `workflow_active_count`, `workflow_state_duration_seconds`, `workflow_escalated_total`, `workflow_step_retries_total`, `approval_pending_count`, `approval_oldest_pending_age_seconds`, `approval_expired_total`, `approval_decision_duration_seconds`.
- Alertes : outbox non publiée > seuil, DLQ > 0 ou en croissance, inbox bloquée, leases expirés anormaux, workflow actif sans progression > seuil, approbations en attente > SLA.

### D12 — Découpage en incréments et stratégie de tests
- **Un seul changement OpenSpec M3**, livré en **deux incréments** : **M3.1** Event Delivery + Workflow Orchestrator (intake, machine à états, étapes/leases/fencing/retries, commandes, outbox, observabilité). **M3.1 est entièrement testable sans Human Approval réel** : on utilise le moteur M2 réel (commandes/requêtes déjà implémentées, avec son `InMemoryApprovalGateway` de test), un `StepExecutor` stub déterministe, des événements `Approval*` synthétiques injectés dans l'inbox via l'outbox de test pour les gates `WORKFLOW_GATE`/`ARTIFACT`, et aucun code de `human_approval`. **M3.2** Human Approval + adaptateurs/ponts SDD et gates workflow (expiration, révocation, authz/policy ports, intégration de bout en bout). Justification : M3.1 fournit l'infrastructure de fiabilité nécessaire aux deux contextes et peut être validé indépendamment ; M3.2 dépend explicitement des policies/identité (OQ-04/OQ-05), de la livraison de l'extension additive M2 `ExpireApprovalBinding` (ADR-0024 acceptée) et de l'adaptation M2 ; livrer M3.1 d'abord réduit le risque et permet des tests de panne ciblés. **M3.1 MUST NOT importer ni dépendre du module `human_approval`.** M3.2 n'altère pas les responsabilités : M2 reste propriétaire des artefacts/liaisons, Human Approval des demandes/décisions, Workflow de l'état ; seuls des adaptateurs de bordure et la commande additive M2 sont ajoutés.
- **Tests attendus** (unitaires domaine, intégration PostgreSQL via Testcontainers, architecture import-linter/AST) : canonicalisation/enveloppe, inbox unique, doublons concurrents, leases/fencing, expiration de lease, retry/backoff déterministe avec jitter seedé, DLQ/rejeu, recovery après crash simulé, réconciliation, machine à états et toutes transitions/refus, atomicité transition+étape+inbox+outbox, unicité workflow actif sous concurrence, relance, étapes/timeouts/reprises, Human Approval lifecycle/décisions concurrentes/expiration/révocation/authz/politique, pont SDD idempotent (hash/version resolution), expiration/révocation SDD, scénarios de panne 1–10, observabilité/expurgation.

### D13 — Risques et compromis
- **Inbox centrale + transactions inter-schémas** : nécessite un coordinateur de transaction propre et une discipline de ports ; alternative (inbox dupliquée par consommateur) augmente le nombre de tables mais isole davantage les schémas. Compromis retenu : inbox centralisée `eventing`, accès uniquement via `InboxPort` dans la transaction du consommateur (aucun SQL croisé).
- **Relais transactionnel multi-schémas** : couplage à PostgreSQL unique ; acceptable pour le monolithe modulaire, remplaçable par un relais par producteur si nécessaire.
- **Corrélation M2 incomplète** : résolution via port SDD et `scope_id` ; coût d'une requête supplémentaire par événement ; les futurs événements M2 v2 pourront inclure corrélation (non requis en M3).
- **Double source M2 (`sdd_events`/`outbox_events`)** : risque de confusion ; règle stricte « outbox seule source de livraison ».
- **Expiration post-approbation M2** : l'utilisation de `RevokeApproval` a été identifiée comme incohérente (statut `REVOKED` faux) ; corrigée par la commande additive `ExpireApprovalBinding` (ADR-0024 acceptée, exception autorisée). M3.2 en dépend explicitement ; les tests de non-régression M2 sont obligatoires.
- **Politique/Identité non tranchées (OQ-04/OQ-05)** : adaptateurs de dev/test uniquement ; risque de blocage production si non tranchées avant M3.2.
- **Pas d'API/UI Human Approval en M3** : décisions accessibles via services/CLI/tests ; la valeur métier complète attend un front (hors périmètre).
- **Volume inbox/DLQ/outbox** : rétention et partitionnement à définir (OQ-06) ; risque de croissance.

## Open Questions

- **OQ-04** (rappel) : fournisseur d'identité des approbateurs (OIDC d'entreprise vs GitHub) — port défini, choix à trancher avant M3.2 en production.
- **OQ-05** (rappel) : seuils/politiques par défaut de risque et d'approbation (`four-eyes`, échéances) — port défini, valeurs à trancher.
- **OQ-06** (rappel, décision préalable à la production, non tranchée en M3) : rétention des événements inbox/outbox/DLQ, approbations, workflows, audits — informations nécessaires listées en D9/event-delivery.md §9 ; **aucune durée arbitraire fixée en M3** et **toute purge automatique est interdite tant que la politique de rétention n'est pas validée**.
- **OQ-15** (partiellement traité) : relance **manuelle** M3 définie pour états terminaux ; réactivation automatique depuis GitHub après terminaison (nécessite évolution M1/intake) reste ouverte.
- **OQ-21** : API HTTP/UI publique d'approbation, notifications et canaux d'alerte (hors M3 backend).
- **OQ-22** : politique de rejeu DLQ (automatique après déploiement vs manuel uniquement) et rétention des messages rejoués.
- **OQ-23** : stratégie de réconciliation automatique vs alerte seule pour les workflows bloqués.
- **OQ-24** : faut-il ajouter `correlation_id`/`causation_id` (et `scope_id` dans tous les événements M2 v2) ou conserver la résolution par port + cache local ?
- **OQ-25** : tranchée — extension additive M2 `ExpireApprovalBinding` retenue (ADR-0024 acceptée), distinction `EXPIRED`/`REVOKED`, prérequis explicite de M3.2.
