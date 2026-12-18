# Human Approval (M3)

Bounded context `human_approval` (module cible `src/specflow/human_approval/`, schéma PostgreSQL `approval`). Voir ADR-0022. Indépendant du SDD Engine et de l'orchestrateur.

## 1. Responsabilités et frontières

- **Possède** : `ApprovalRequest`, `ApprovalDecision`, historique append-only, politiques/échéances (référencées), expiration, révocation, autorisations d'approbateurs.
- **Ne possède pas** : le statut des artefacts SDD (`specification`), l'état des workflows (`workflow`), l'authentification effective des humains (port d'identité externe), les seuils/risques globaux (Governance, port de politique).
- **N'écrit jamais** dans les schémas `specification` ou `workflow` : il produit des décisions/événements ; les propriétaires agissent via leurs ports/commandes.

## 2. Modèle de domaine

| Élément | Champs clés | Invariants |
|---|---|---|
| `ApprovalRequest` (racine) | `id`, `target` (`ARTIFACT` : `ArtifactRef` complet + `schemaVersion` + `scopeId` ; ou `WORKFLOW_GATE` : `workflowRunId`, `gateKey`, `contextHash`, `scopeId?`), `status`, `requestedBy`, `policyKey`, `policyVersion`, `createdAt`, `expiresAt`, `validUntil?`, `decision?`, `revision`, `idempotencyKey`, `correlationId`, `causationId?` | cible exacte obligatoire ; politique publiée référencée ; décision unique ; états terminaux figés pour décision |
| `ApprovalDecision` (entité) | `approver` (identité vérifiée, rôle), `outcome` (`APPROVED`/`REJECTED`), `decidedAt`, `rationale?`, `targetHash` exact | un seul décideur par demande ; approbateur humain autorisé ; hash exact de la cible |
| `ApprovalHistoryEntry` | `sequence`, `occurredAt`, `actor`, `action`, `statusFrom/To`, `details` | append-only, aucune suppression |

Cycle : `PENDING → APPROVED | REJECTED | EXPIRED | REVOKED` ; `APPROVED → EXPIRED | REVOKED` ; `REJECTED | EXPIRED | REVOKED` terminaux pour décision.

## 3. Politiques, identité et sécurité

- `ApprovalPolicyEvaluator` (port) : rôles autorisés par cible/scope, `four-eyes` (approbateur ≠ demandeur/auteur de proposition), échéances, seuils/portes ; la version exacte de politique est capturée dans la demande, rendant les décisions reproductibles. Aucun seuil codé en dur ; OQ-05 reste ouverte.
- `IdentityProviderPort` (port) : vérifie jeton/session externe et retourne un `ApproverPrincipal` (sujet, rôles, attributs minimaux). OQ-04 (fournisseur) reste ouverte ; seuls des adaptateurs de configuration/test sont fournis en M3.
- Aucun mot de passe, jeton ou secret stocké ; identité minimale conservée ; fail-closed si identité ou politique indisponible ; agents jamais approbateurs ; toute tentative refusée est auditée.

## 4. Expiration et révocation

- `ExpireDueApprovals` (planifié/opérateur, idempotent) : `PENDING` échues → `EXPIRED` ; `APPROVED` dont `validUntil` est dépassé → `EXPIRED` ; émission `ApprovalExpired` une seule fois.
- `RevokeApproval` (humain autorisé : approbateur original, mainteneur/opérateur selon politique) : `PENDING`/`APPROVED` → `REVOKED`, motif obligatoire, historique conservé, `ApprovalRevoked` émis ; agents refusés ; idempotence par clé.
- Décision après expiration → refusée ; décision concurrente → une seule gagne (`UPDATE ... WHERE status='PENDING'`).

## 5. Événements et contrats

Outbox `approval` (mêmes colonnes que M1/M2), `schema_version="1"` : `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked`. Payload : `request_id`, `target` (type + `artifact_ref` exact ou `workflow_run_id`/`gate_key`/`context_hash`), `scope_id?`, `status`, `approver_ref?`, `decided_at?`, `expires_at`, `policy_version`, `correlation_id`, `causation_id?`. Aucun secret. Compatibilité additive dans la même version ; rupture → nouvelle version.

## 6. Intégration avec le SDD Engine (sans couplage)

```mermaid
sequenceDiagram
    autonumber
    participant SDD as SDD Engine (specification)
    participant GW as Adaptateur ApprovalGateway
    participant HA as Human Approval
    participant INBOX as eventing inbox (consumer specification.approval_bridge)
    participant BR as Pont SDD

    SDD->>GW: request_approval(ApprovalRequestData)
    GW->>HA: CreateApprovalRequest (target ARTIFACT, idempotence clé)
    HA-->>GW: approval_ref
    GW-->>SDD: approval_ref (get_decision → None tant que PENDING)
    Note over HA: décision humaine / expiration / révocation
    HA->>HA: transaction : demande + décision/expiration + outbox Approval*
    HA-->>INBOX: événement Approval* (via relais M3)
    INBOX->>BR: consume idempotent
    BR->>SDD: GetArtifact(artifact_id) → version_id
    BR->>SDD: ApplyApprovalDecision / RevokeApproval / ExpireApprovalBinding (SYSTEM)
    SDD-->>INBOX: (outbox SDD) ArtifactApproved / ApprovalBindingInvalidated
```

- **Adaptateur `ApprovalGateway`** (infrastructure/composition root) : `request_approval` crée une demande `ARTIFACT` idempotente (`artifact-approval:{artifact_id}:{version}:{content_hash}:{policy_version}`) ; `get_decision` retourne la décision si elle existe. Contrats M2 inchangés.
- **Prérequis M3.2** : livraison de `ExpireApprovalBinding` dans M2 (ADR-0024) avec ses tests de non-régression ; aucune autre modification fonctionnelle de M2 n'est autorisée.
- **Pont SDD** (`specification.approval_bridge` consumer) : consomme les événements `Approval*` ciblant `ARTIFACT` ; résout `artifact_version_id` via la requête publiée `GetArtifact` (M2 n'expose que le numéro de version dans `ArtifactRef`) puis met le mapping en cache local si utile ; appelle `ApplyApprovalDecision`, `RevokeApproval` ou `ExpireApprovalBinding` (acteur `SYSTEM`) ; retries/DLQ via Event Delivery ; aucune boucle (les événements M2 ne sont pas reconsumés par le pont).
- **Mapping expiration/révocation** :
  - `ApprovalGranted` → `ApplyApprovalDecision(APPROVED)` → M2 `ArtifactApproved`.
  - `ApprovalRejected` → `ApplyApprovalDecision(REJECTED)` → M2 enregistre le rejet, artefact reste `VALIDATED` (le workflow réagit à `ApprovalRejected` pour la révision).
  - `ApprovalRevoked` → `RevokeApproval` → M2 `ApprovalBindingInvalidated` statut `REVOKED`.
  - `ApprovalExpired` avant décision : aucune liaison M2 (demande restée `PENDING`) — aucun appel SDD ; le workflow réagit à `ApprovalExpired` (cible `ARTIFACT`/`WORKFLOW_GATE`).
  - `ApprovalExpired` après approbation : appel à l'**extension additive M2 `ExpireApprovalBinding`** (ADR-0024, **acceptée** comme exception additive autorisée à la non-modification de M2) → M2 passe la liaison à `EXPIRED` et émet `ApprovalBindingInvalidated` statut `EXPIRED`, jamais `REVOKED`. **Ne pas appeler `RevokeApproval` pour une expiration.**

## 7. Gates de workflow et distinction des statuts

- Cibles `WORKFLOW_GATE` : créées par l'orchestrateur (ou son port) pour les approbations qui ne sont pas des approbations d'artefact (reprise d'escalade, dérogation, gate de PR future) ; événements `Approval*` avec `workflow_run_id` consommés par le workflow. Pour les cibles `ARTIFACT`, le workflow consomme `ArtifactApproved` (M2) pour la progression positive et `ApprovalRejected`/`ApprovalExpired`/`ApprovalRevoked` (Human Approval) pour les décisions négatives/invalidations, corrélées via le scope.
- Trois statuts distincts : statut d'artefact (`DRAFT/VALIDATED/APPROVED/SUPERSEDED`, fraîcheur, validité d'approbation) — propriété SDD ; statut de demande (`PENDING/APPROVED/REJECTED/EXPIRED/REVOKED`) — propriété Human Approval ; état du workflow (17 états) — propriété Orchestrateur. Aucun contexte n'écrit le statut d'un autre.

## 8. Persistance logique (`approval`)

`approval_requests`, `approval_decisions` (unique par demande), `approval_history` append-only, `approval_commands` (idempotence), `outbox_events` (mêmes colonnes), audit. Index `(status, expires_at)`, unique `idempotency_key`. Transactions atomiques demande/décision/outbox/audit.

## 9. Requêtes, observabilité et tests attendus

- Requêtes : `GetApprovalRequest`, `GetApprovalStatus`, `ListPendingApprovals`, `ListDueExpirations` ; opérations d'exploitation : `ExpireDueApprovals`, rejeu DLQ.
- Observabilité : logs structurés (`request_id`, `target_type`, `scope_id`, `workflow_run_id`, `policy_version`, `correlation_id`), traces (`approval.request`, `approval.decide`, `approval.expire`, `approval.revoke`), métriques `approval_pending_count`, `approval_oldest_pending_age_seconds`, `approval_expired_total`, `approval_decision_duration_seconds` ; alertes pending > SLA et expiration.
- Tests attendus : cycle/transitions/refus, décisions concurrentes/unicité, expiration/révocation, autorisations/`four-eyes`/fail-closed/agents refusés, idempotence, événements/schémas, résolution version_id, pont SDD idempotent et DLQ (y compris expiration -> `EXPIRED`, jamais `REVOKED`), gates workflow, absence de secret, audit/intégrité, architecture/import-linter.
- Rétention : voir les décisions minimales OQ-06 dans `event-delivery.md` §10 (demandes/décisions/historique alignés sur l'audit ; aucune purge avant arbitrage).

## 10. Implémentation MVP-2 — approbations persistées minimales

MVP-2 livre le sous-ensemble minimal du bounded context décrit ci-dessus (voir ADR-0026), sans expiration/révocation ni `ExpireApprovalBinding`.

- **Module** : `src/specflow/human_approval/` (domaine pur, application, adaptateurs persistance PostgreSQL/identité locale/CLI, bootstrap). Le module n'importe ni `workflow`, ni `specification`, ni `event_delivery` : l'intégration passe par des ports et l'outbox/inbox, les adaptateurs de composition vivent dans `src/specflow/bootstrap/`.
- **Schéma `approval`** (migration réversible `0005_mvp_2_human_approval`) :
  - `approval_requests` : `id`, `workflow_run_id`, `workflow_step_id`, `workflow_step_name`, `gate_type` (`SPEC`/`PLAN`/`PR`), `status` (`PENDING`/`APPROVED`/`REJECTED`), clé d'idempotence unique, corrélation, demandeur, politique, et pour `SPEC`/`PLAN` la référence exacte d'artefact (`scope_id`, `artifact_id`, `artifact_type`, version, `artifact_version_id`, `content_hash`, `schema_version`) ; contraintes `CHECK` sur les formes cible/statut.
  - `approval_decisions` : une décision unique par demande (`UNIQUE(request_id)`), opérateur, rôles snapshot, décision `APPROVED`/`REJECTED`, commentaire, date ; `simulated-approver` interdit par contrainte ; trigger PostgreSQL refusant toute mise à jour/suppression.
  - `approval_history` : historique append-only (création, décision), trigger refusant toute mutation/suppression.
  - `approval_commands` : idempotence des commandes (même clé + même payload → même résultat ; payload différent → conflit).
  - `outbox_events` : `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected` (schéma version 1, payload compatible workflow M3.1 + contexte M2).
- **Identité locale** : `LocalIdentityProvider` charge un fichier JSON `{"operators": {"alice": {"roles": ["maintainer"], "permissions": ["approval.read", "approval.decide"]}}}` (ou liste avec `operator_id`). Rôles requis `maintainer`/`operator` ; permissions `approval.read` et `approval.decide` (ou `approval.decide.spec|plan|pr`). Fail-closed si fichier invalide/absent, identité inconnue, rôle/permission insuffisant ; `simulated-approver` refusé. **Limite explicite** : autorisation locale, pas d'authentification forte (pas d'OIDC/OAuth/GitHub OAuth) ; la protection du fichier est la racine de confiance en développement/test.
- **Décision** : verrouillage `SELECT ... FOR UPDATE` de la demande, vérification du statut `PENDING`, vérification d'artefact courant/`VALIDATED`/frais/hash conforme via `ArtifactStatusPort` (requête M2 publiée) pour `SPEC`/`PLAN`, écriture atomique décision + statut + historique + outbox + commande. Décision concurrente : une seule gagne, l'autre reçoit `ApprovalRequestAlreadyDecidedError`. Artefact obsolète : `StaleArtifactError` sans effet de bord.
- **Intégration workflow** : `workflow` crée les demandes à l'entrée de `AWAITING_SPEC_APPROVAL`/`AWAITING_PLAN_APPROVAL`/`AWAITING_PR_APPROVAL` via `ApprovalPort` (clé idempotente déterministe), sans dépendre de `human_approval`. `ApprovalGranted` ciblant un artefact est consommé par le pont de composition `specification.approval_bridge` qui appelle M2 `ApplyApprovalDecision` (`SYSTEM`) via `HumanApprovalGatewayAdapter` ; M2 émet `ArtifactApproved` et le workflow reprend. `ApprovalRejected` ciblant un artefact ou `WORKFLOW_GATE` est consommé par le workflow (retour `SPECIFYING`/`PLANNING`/`IMPLEMENTING` avec feedback/commentaire). `SYSTEM` ne peut que consommer une décision déjà enregistrée par un opérateur humain configuré.
- **CLI opérateur** : `specflow-approvals` (ou `python -m specflow.bootstrap.human_approval_cli`) avec `--database-url`, `--operators-file`, `--operator-id`, `--content-store-path` (ou variables `DATABASE_URL`, `SPECFLOW_OPERATORS_FILE`, `SPECFLOW_OPERATOR_ID`, `SPECFLOW_CONTENT_STORE_PATH`) et commandes `pending`, `show <id>`, `artifact <id>`, `approve <id> [--comment] [--idempotency-key]`, `reject <id> ...`, `history [--request-id]`. Sortie JSON ; erreurs JSON sur stderr avec code de sortie non nul. La CLI appelle uniquement `HumanApprovalService` (aucun accès direct aux tables), et échoue si la configuration d'identité manque.
- **Observabilité/audit** : logs structurés `approval_request_created`, `approval_decision_recorded`, `approval_decision_unauthorized` ; historique en base ; outbox transactionnelle ; aucun secret/journalisation de contenu sensible. Aucune purge automatique.
- **Hors périmètre MVP-2 (différé)** : statuts `EXPIRED`/`REVOKED`, `ExpireDueApprovals`, `RevokeApproval`, extension M2 `ExpireApprovalBinding` (ADR-0024), `four-eyes`/seuils OQ-05, OIDC/OAuth/GitHub OAuth, API/UI publique. Le mode simulé MVP-1 (`SimulatedApprovalProcessor`) reste disponible uniquement en opt-in explicite de test et n'est jamais le chemin par défaut MVP-2.


## 11. MVP-5 — approbation PR liée à la proposition exacte

- La demande PR peut désormais porter une `PullRequestProposal` immuable : dépôt `owner/repo`, `installation_id`, branche source `specflow/<run-id>`, branche de base, `commit_sha`, titre, corps, numéro d'issue, références d'artefacts/tâches/tests/preuves, décisions d'architecture. Le hash canonique sha256 (`proposal_hash`) couvre tous ces champs et est vérifié côté service.
- Persistance additive (migration `0008_mvp_5_review_pr_github`) : colonnes miroir `proposal_repository_full_name`, `proposal_source_branch`, `proposal_base_branch`, `proposal_commit_sha`, `proposal_title`, `proposal_body`, `proposal` JSONB, `proposal_hash` ; contrainte `ck_approval_requests_target_shape` exige soit toutes nulles (compatibilité demandes PR MVP-2), soit toutes présentes et hash/format valides ; les demandes SPEC/PLAN interdisent toute proposition.
- Toute modification de la proposition produit un hash différent : l'orchestrateur crée une nouvelle demande avec une clé d'idempotence incluant le hash. Une approbation existante reste liée à l'ancien hash et ne peut pas couvrir la nouvelle proposition. Le service refuse l'auto-approbation (`operator_id == requested_by`) et n'accepte que `APPROVED/REJECTED` par opérateur humain autorisé.
- `HumanApprovalService.list_pr_approvals(workflow_run_id)` expose l'état des demandes PR (statut, proposition, hash, décideur) à la composition root ; l'exécution `create_pr` vérifie l'approbation `APPROVED` correspondant exactement au hash courant et au commit/branches/dépôt avant tout push ou création de PR. Si le workspace ou la proposition a changé après approbation, l'approbation est invalidée (`PR_APPROVAL_STALE`) et une nouvelle revue/approbation est requise. Un rejet poursuit la boucle de correction existante (`IMPLEMENTING`).
